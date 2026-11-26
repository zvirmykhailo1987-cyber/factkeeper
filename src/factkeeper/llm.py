# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The one place that can talk to a model: text in, schema-valid JSON out, every answer kept, spend capped before the call (see ``ledger``).

Two providers behind one interface: Anthropic (official SDK) and Gemini (REST). Neither has been called live from this
repository: both are tested with fakes. Keys are read from the environment by the process that runs this and from
nowhere else. Answers live in a cassette keyed by the whole prompt, so a run can be replayed offline.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

from factkeeper.ledger import BadAmount, Ledger, OverBudget, Unusable, amount
from factkeeper.paths import HOME

DEFAULT_MODEL = os.environ.get("FACTKEEPER_MODEL", "claude-haiku-5-5")
# USD per million tokens (input, output), first-party API list prices, Nov 2026
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}
# These models think before they answer unless told not to, and the thinking is written inside max_tokens: on 26.11.2026 a
# reading of 10 statements took 4209 output tokens with thinking, 1407 without, so nearly every answer was cut at its limit.
# Each model is told in its own words (Sonnet refuses "disabled"; Haiku refuses "between_tools"); a model not named here gets
# "disabled", and a model that refuses it fails loudly with a 400 instead of quietly writing cut answers.
NO_THINKING = {"claude-opus-5-5": "between_tools", "claude-sonnet-5-5": "between_tools", "claude-haiku-5-5": "disabled"}
# A prompt longer than this is billed, the whole request, at another price (Haiku: 0.50 / 2.50; read 26.11.2026). Requests that
# could be that long are not sent; should a provider still count more, the bill takes the dearer price, or five times the price
# where none is known. Neither inference_geo nor fast mode is ever asked for: both would cost more.
MAX_PROMPT = 100_000
LONG_PRICES = {"claude-haiku-5-5": (0.50, 2.50)}
_DROP = {"default", "maxLength", "minLength", "title", "examples", "minimum", "maximum"}


class LLMUnavailable(RuntimeError):
    """No key, no network, a refusal or a malformed answer: the question stays with a person.

    ``usage``: (input, output) tokens the provider reported for a call that gave nothing usable; None when unknown."""

    def __init__(self, message: str = "", usage: tuple[int, int] | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class NotSent(LLMUnavailable):
    """Nothing left this machine, so nothing can have been billed."""


class Truncated(LLMUnavailable):
    """The answer did not fit: ask for less at a time."""


class BudgetExceeded(NotSent):
    """The next call could cost more than what is left, so it is not made."""


@dataclass(frozen=True)
class Answer:
    data: dict[str, Any]
    model: str
    input_tokens: int | None  # None: the provider did not say
    output_tokens: int | None


class Provider(Protocol):
    name: str
    model: str
    price: tuple[float, float]

    def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> Answer: ...


def strict_schema(schema: Any) -> Any:
    if isinstance(schema, list):
        return [strict_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: strict_schema(val) for k, val in schema.items() if k not in _DROP}
    if out.get("type") == "object" and "properties" in out:
        out["additionalProperties"] = False
        out["required"] = list(out["properties"])
    return out


def _parse(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise Truncated("malformed answer: not valid JSON") from exc  # most often an answer that stops in the middle
    if not isinstance(data, dict):
        raise LLMUnavailable("malformed answer: not an object")
    return data


def _tokens(usage: Any, *names: str) -> int | None:
    """The sum of the named counters, or None when one that is there makes no sense or none is there."""
    got = [usage.get(n) if isinstance(usage, dict) else getattr(usage, n, None) for n in names]
    there = [x for x in got if x is not None]
    if not there or got[0] is None or any(isinstance(x, bool) or not isinstance(x, int) or x < 0 for x in there):
        return None
    return sum(int(x) for x in there)


def _usage(tin: int | None, tout: int | None) -> tuple[int, int] | None:
    return (tin, tout) if tin and tout is not None else None  # a request of no tokens does not exist


def price_of(model: str) -> tuple[float, float]:
    """(input, output) in dollars per million tokens. A model without a known price cannot be capped, so it is refused."""
    if model in PRICES:
        return PRICES[model]
    try:
        return price(os.environ["FACTKEEPER_PRICE_IN"], os.environ["FACTKEEPER_PRICE_OUT"])
    except KeyError as exc:
        raise NotSent(
            f"no price is known for {model[:40]!r}: set FACTKEEPER_PRICE_IN and FACTKEEPER_PRICE_OUT (USD per million tokens), the spend cap needs them"
        ) from exc


def price(tin: object, tout: object) -> tuple[float, float]:
    try:
        return amount(tin, "the price of input", 0.001), amount(tout, "the price of output", 0.001)
    except BadAmount as exc:
        raise NotSent(f"{exc} per million tokens: the spend cap needs real prices") from exc


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str | None = None, client: Any = None) -> None:
        self.model = model or DEFAULT_MODEL
        self.price = price_of(self.model)
        self._client = client

    def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> Answer:
        import anthropic

        if self._client is None:
            if not os.environ.get("ANTHROPIC_API_KEY") and not os.environ.get("ANTHROPIC_AUTH_TOKEN"):
                raise NotSent("no API key configured")
            self._client = anthropic.Anthropic(max_retries=0, timeout=60)  # a retry would be a second call under one reservation
        try:
            msg = self._client.messages.create(
                model=self.model, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": text}],
                thinking={"type": NO_THINKING.get(self.model, "disabled")},
                output_config={"format": {"type": "json_schema", "schema": strict_schema(schema)}},
            )  # fmt: skip
        except anthropic.APIError as exc:
            # the text of an error can repeat the request or a header: only its kind is kept
            raise LLMUnavailable(f"{type(exc).__name__} {getattr(exc, 'status_code', '')}".strip()) from None
        use = getattr(msg, "usage", None)
        plain = _tokens(use, "input_tokens", "cache_read_input_tokens")  # a cache read is priced as plain input: never less
        written = _tokens(use, "cache_creation_input_tokens")  # written for an hour costs twice the input price
        used = _usage(None if plain is None else plain + 2 * (written or 0), _tokens(use, "output_tokens"))
        if msg.stop_reason == "refusal":
            raise LLMUnavailable("the model refused", used)
        if msg.stop_reason == "max_tokens":
            raise Truncated(f"answer cut at {max_tokens} tokens", used)
        try:
            data = _parse("".join(b.text for b in msg.content if b.type == "text"))
        except LLMUnavailable as exc:
            exc.usage = used
            raise
        return Answer(data, str(msg.model), *(used or (None, None)))


class GeminiProvider:
    """Google's generateContent REST call. Model and prices come from the environment: a spend cap needs real prices."""

    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, model: str | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self.model = model or os.environ.get("FACTKEEPER_GEMINI_MODEL", "")
        try:
            self.price = price(os.environ["FACTKEEPER_GEMINI_PRICE_IN"], os.environ["FACTKEEPER_GEMINI_PRICE_OUT"])
        except KeyError as exc:
            raise NotSent(
                "set FACTKEEPER_GEMINI_PRICE_IN and FACTKEEPER_GEMINI_PRICE_OUT (USD per million tokens): the spend cap needs them"
            ) from exc
        if not self.model or not all(c.isalnum() or c in ".-_" for c in self.model):
            raise NotSent("set FACTKEEPER_GEMINI_MODEL to a model name")
        self._transport = transport

    def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> Answer:
        key = os.environ.get("GEMINI_API_KEY", "")
        if not key:
            raise NotSent("no API key configured")
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": _gemini_schema(schema),
                "maxOutputTokens": max_tokens,
                "temperature": 0,
            },
        }
        used: tuple[int, int] | None = None
        try:
            with httpx.Client(transport=self._transport, timeout=60, follow_redirects=False) as c:
                r = c.post(self.URL.format(model=self.model), json=body, headers={"x-goog-api-key": key})
            r.raise_for_status()
            d = r.json()
            use = d.get("usageMetadata")
            # what the model thinks before it answers is billed as output and counted apart
            used = _usage(_tokens(use, "promptTokenCount"), _tokens(use, "candidatesTokenCount", "thoughtsTokenCount"))
            cand = d["candidates"][0]
            if cand.get("finishReason") not in (None, "STOP"):
                cut = cand.get("finishReason") == "MAX_TOKENS"
                raise (Truncated if cut else LLMUnavailable)(f"the answer stopped: {str(cand.get('finishReason'))[:40]}", used)
            data = _parse("".join(p.get("text", "") for p in cand["content"]["parts"]))
        except LLMUnavailable as exc:
            exc.usage = exc.usage or used
            raise
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            raise LLMUnavailable(type(exc).__name__, used) from None  # the message could hold the request, so it is not repeated
        return Answer(data, self.model, *(used or (None, None)))


def _gemini_schema(schema: Any) -> Any:
    """Gemini takes a subset of JSON schema: no additionalProperties, types in upper case."""
    if isinstance(schema, list):
        return [_gemini_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: _gemini_schema(val) for k, val in schema.items() if k not in _DROP | {"additionalProperties"}}
    if isinstance(out.get("type"), str):
        out["type"] = out["type"].upper()
    return out


OVERHEAD = 2_000  # tokens a provider may add around a request


# Our own floor of what a request costs: one token for every three bytes sent or received. Real tokenisers give about
# one token for three to four bytes of English text; a text of digits, signs or another script can give more tokens
# than this, so the floor only guards against a provider that reports too little; it is not a count.
BYTES_PER_TOKEN = 3


class Client:
    """A provider with a cassette and a spend cap that holds whatever becomes of the answers."""

    def __init__(
        self,
        provider: Provider,
        cassette: Path | None = None,
        max_usd: float = 0.5,
        replay_only: bool = False,
        ledger: Ledger | None = None,
    ) -> None:
        self.provider, self.cassette = provider, cassette
        self.ledger = ledger if ledger is not None else Ledger(None, max_usd)
        self.replay_only = replay_only or os.environ.get("FACTKEEPER_REPLAY_ONLY") == "1"
        self.calls = 0

    @property
    def spent(self) -> float:
        return self.ledger.spent

    def cost(self, tokens_in: int, tokens_out: int) -> float:
        """By the price of the tier the prompt falls into (cache reads and writes are part of the prompt)."""
        pin, pout = self.provider.price
        if tokens_in > MAX_PROMPT:
            pin, pout = LONG_PRICES.get(self.provider.model, (pin * 5, pout * 5))
        return (tokens_in * pin + tokens_out * pout) / 1_000_000

    @staticmethod
    def prompt(system: str, text: str, schema: dict[str, Any]) -> int:
        """The most tokens the prompt can be: a token is at least one byte, and the schema is part of it."""
        sent = sum(len(x.encode("utf-8", "surrogatepass")) for x in (system, text))
        return sent + 2 * len(json.dumps(schema).encode()) + OVERHEAD

    def worst(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> float:
        """The prompt at its longest, priced in its tier, and the whole output limit."""
        return self.cost(self.prompt(system, text, schema), max_tokens)

    def path(self, purpose: str, version: str, system: str, text: str, schema: dict[str, Any]) -> Path | None:
        """Where the answer to this request is kept: the name is a hash of the whole request and of the model asked."""
        prompt = json.dumps(
            [purpose, version, self.provider.name, self.provider.model, system, text, schema], ensure_ascii=False, sort_keys=True
        )
        return self.cassette / purpose / f"{hashlib.sha256(prompt.encode()).hexdigest()[:24]}.json" if self.cassette else None

    def cached(
        self, purpose: str, version: str, system: str, text: str, schema: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        path = self.path(purpose, version, system, text, schema)
        if path is None or not path.exists():
            return None
        try:
            hit = json.loads(path.read_text(encoding="utf-8"))
            answer, meta = hit["answer"], hit["meta"]
        except (OSError, ValueError, KeyError, TypeError):
            return None  # a damaged file counts as no answer
        return (answer, {**meta, "cached": True}) if isinstance(answer, dict) and isinstance(meta, dict) else None

    def ask(
        self,
        purpose: str,
        version: str,
        system: str,
        text: str,
        schema: dict[str, Any],
        max_tokens: int = 900,
        files: Iterable[str] = (),
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """(answer, meta). Raises LLMUnavailable; never answers from a guess."""
        path = self.path(purpose, version, system, text, schema)
        if (kept := self.cached(purpose, version, system, text, schema)) is not None:
            return kept
        if (cut := self.cut_before(path)) and cut >= max_tokens:
            # it was cut at this limit or a larger one: a replay must take the same turn (ask for less) as the paid run did
            raise Truncated(f"answer cut at {max_tokens} tokens")  # word for word as when it was paid for
        if self.replay_only:
            raise NotSent("answer not in the cassette and model calls are off")
        self.provider.price = price(*self.provider.price)
        if (size := self.prompt(system, text, schema)) > MAX_PROMPT:
            raise NotSent(f"the request is too long: up to {size:,} tokens, at most {MAX_PROMPT:,} are sent at one price")
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 0 < max_tokens <= 64_000:
            raise NotSent("the limit of the answer makes no sense")
        try:
            rid = self.ledger.reserve(self.provider.model, self.worst(system, text, schema, max_tokens))
        except OverBudget as exc:
            raise BudgetExceeded(str(exc)) from exc
        except (Unusable, BadAmount) as exc:
            raise NotSent(str(exc)) from exc
        t0 = time.perf_counter()
        self.calls += 1
        # From here on the worst case is on record. Only a known cost replaces it; a crash, a kill or a power cut does not.
        try:
            a = self.provider.complete(system, text, schema, max_tokens)
        except NotSent:
            self.calls -= 1
            self.ledger.release(rid)
            raise
        except LLMUnavailable as exc:
            tin, tout = exc.usage or (None, None)
            out = max_tokens if isinstance(exc, Truncated) else 0  # cut at the limit: the whole limit was written
            self._settle(rid, *self.floor(system, text, schema, tin, tout, out) if exc.usage else (None, None))
            if isinstance(exc, Truncated):
                self._keep(path, {"purpose": purpose, "version": version, "files": sorted(files), "cut": max_tokens})
            raise
        except Exception as exc:
            self._settle(rid, None, None)
            raise LLMUnavailable(f"the provider failed: {type(exc).__name__}") from exc
        came = len(json.dumps(a.data, ensure_ascii=False).encode("utf-8", "surrogatepass"))
        usd = self._settle(rid, *self.floor(system, text, schema, a.input_tokens, a.output_tokens, -(-came // BYTES_PER_TOKEN)))
        meta = {
            "provider": self.provider.name,
            "model": a.model,
            "input_tokens": a.input_tokens,
            "output_tokens": a.output_tokens,
            "usd": round(usd, 6),
            "ms": int((time.perf_counter() - t0) * 1000),
            "cached": False,
        }
        if not self._keep(path, {"purpose": purpose, "version": version, "files": sorted(files), "answer": a.data, "meta": meta}):
            meta["cassette"] = "not written"
        return a.data, meta

    @staticmethod
    def _keep(path: Path | None, kept: dict[str, Any]) -> bool:
        """Keeping an answer is a convenience; a read-only disk must not lose a paid answer. False when it was not kept."""
        if not path:
            return True
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            return False
        return True

    @staticmethod
    def cut_before(path: Path | None) -> int:
        """The limit at which this very request was cut before, or 0. A damaged file counts as nothing recorded."""
        if path is None or not path.exists():
            return 0
        try:
            cut = json.loads(path.read_text(encoding="utf-8")).get("cut")
        except (OSError, ValueError, AttributeError):
            return 0
        return cut if isinstance(cut, int) and not isinstance(cut, bool) and cut > 0 else 0

    @staticmethod
    def floor(
        system: str, text: str, schema: dict[str, Any], tokens_in: int | None, tokens_out: int | None, out: int
    ) -> tuple[int | None, int | None]:
        """What is billed: what the provider says, but never less than our own count of what was sent and what came back
        (one token for every BYTES_PER_TOKEN bytes). A provider that says it used one token is not believed."""
        if (
            not (isinstance(tokens_in, int) and isinstance(tokens_out, int))
            or isinstance(tokens_in, bool)
            or isinstance(tokens_out, bool)
        ):
            return tokens_in, tokens_out
        sent = sum(len(x.encode("utf-8", "surrogatepass")) for x in (system, text, json.dumps(schema)))
        return max(tokens_in, -(-sent // BYTES_PER_TOKEN)), max(tokens_out, out)

    def _settle(self, rid: int, tokens_in: int | None, tokens_out: int | None) -> float:
        known = all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in (tokens_in, tokens_out)) and bool(
            tokens_in
        )
        try:
            return self.ledger.settle(rid, self.cost(min(tokens_in or 0, 10**9), min(tokens_out or 0, 10**9)) if known else None)
        except (Unusable, BadAmount):
            return 0.0  # the reservation stands, so the worst case stays counted


def purge(cassette: Path, secret: set[str]) -> int:
    """Throw away answers to requests that held text of these files, and answers that do not say what they held."""
    n = 0
    for p in cassette.rglob("*.json"):
        try:
            files = json.loads(p.read_text(encoding="utf-8"))["files"]
            keep = isinstance(files, list) and not secret & set(files)
        except (OSError, ValueError, KeyError, TypeError):
            keep = False
        if not keep:
            p.unlink(missing_ok=True)
            n += 1
    return n


class Recorded:
    """Stands for a model that is not asked: only answers already in the cassette are used."""

    def __init__(self, name: str, model: str) -> None:
        self.name, self.model, self.price = name, model, PRICES.get(model, (4.0, 20.0))

    def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> Answer:
        raise NotSent("model calls are off")


KEYS = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY")


def load_local_env(path: Path | None = None) -> list[str]:
    """Take the model keys from this project's own git-ignored .env.local, if one is there. Returns the names found, never a value."""
    path = path or HOME / ".env.local"
    found = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            name, value = name.strip(), value.strip().strip("\"'")
            if sep and value and name in KEYS and name not in os.environ:
                os.environ[name] = value
                found.append(name)
    return found


def provider_from_env(model: str | None = None) -> Provider:
    return GeminiProvider(model) if os.environ.get("FACTKEEPER_PROVIDER") == "gemini" else AnthropicProvider(model)


STRONG_MODEL = os.environ.get(
    "FACTKEEPER_STRONG_MODEL", "claude-sonnet-5-5"
)  # asked only what the first could not settle; "" for none
