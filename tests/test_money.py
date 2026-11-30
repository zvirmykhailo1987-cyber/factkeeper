# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""A cap is a cap: whatever becomes of an answer, whoever else is spending, whenever a process dies.

Every provider here is a fake that keeps its own bill, the way a real one would.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic
import httpx
import pytest
from conftest import BASE, CRM, PAGE, ROOT, TOML
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from factkeeper import cli, llm, model_evals, reading, workspace
from factkeeper.ledger import BadAmount, Ledger, OverBudget, Unusable, amount

Make = Callable[..., Path]


class Billing:
    """Answers, refuses, is cut, breaks or dies, and bills for every one of them."""

    name, model = "fake", "fake-model"

    def __init__(self, fate: Callable[[int], str] | str, price: tuple[float, float] = (4.0, 20.0), tokens: Any = None) -> None:
        self.fate = (lambda n: fate) if isinstance(fate, str) else fate
        self.price, self.tokens, self.calls, self.bill = price, tokens, 0, 0.0

    def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> llm.Answer:
        self.calls += 1
        fate = self.fate(self.calls)
        if fate == "no key":
            raise llm.NotSent("no API key configured")
        size = len((system + text + json.dumps(schema)).encode())
        tin, tout = self.tokens(size, max_tokens) if self.tokens else (max(1, size // 4), max_tokens)
        self.bill += (tin * self.price[0] + tout * self.price[1]) / 1e6
        if fate == "cut":
            raise llm.Truncated("answer cut", (tin, tout))
        if fate == "cut, no usage":
            raise llm.Truncated("answer cut")
        if fate == "refused":
            raise llm.LLMUnavailable("the model refused", (tin, tout))
        if fate == "down":
            raise llm.LLMUnavailable("APITimeoutError")
        if fate == "bug":
            raise ValueError("boom")
        if fate == "killed":
            raise KeyboardInterrupt
        body = json.loads(text) if text.startswith("{") else {}
        data = {
            "answers": [
                {"id": u["id"], "words": "", "kind": "other", "verdict": "not_a_fact", "value": "", "quotes": [], "why": ""}
                for u in body.get("statements", [])
            ],
            "conflicts": [],
        }
        if fate == "unknown usage":
            return llm.Answer(data, self.model, None, None)
        if fate == "mad usage":
            return llm.Answer(data, self.model, -5, True)
        if fate == "nothing holds":
            data = {"answers": [{"id": "zzz"}], "conflicts": []}
        return llm.Answer(data, self.model, tin, tout)


FATES = (
    "ok",
    "cut",
    "cut, no usage",
    "refused",
    "down",
    "bug",
    "killed",
    "unknown usage",
    "mad usage",
    "nothing holds",
    "no key",
)


@pytest.fixture(scope="module")
def some() -> Any:
    """A workspace with many requests, read once."""
    with tempfile.TemporaryDirectory() as tmp:
        for p, t in {**BASE, **{f"pages/x/n{i}.md": f"# N{i}\n\nOtter Cup Film: {i + 2} films.\n" for i in range(24)}}.items():
            q = Path(tmp) / p
            q.parent.mkdir(parents=True, exist_ok=True)
            q.write_text(t, encoding="utf-8")
        yield workspace.analyse(Path(tmp))


def many_pages(n: int = 8) -> dict[str, str]:
    return {f"pages/deals/p{i}.md": PAGE.replace("€48,000", f"€{48_000 + i},000") for i in range(n)}


# ── the proof ──


@settings(max_examples=40, deadline=None, suppress_health_check=list(HealthCheck))
@given(
    cap=st.floats(0, 0.4, allow_nan=False),
    prices=st.tuples(st.floats(0.01, 60), st.floats(0.01, 200)),
    steps=st.lists(st.tuples(st.sampled_from(FATES), st.integers(0, 1), st.integers(1, 3000), st.floats(0, 1)), max_size=12),
)
def test_no_sequence_of_calls_spends_more_than_the_cap(
    cap: float, prices: tuple[float, float], steps: list[tuple[str, int, int, float]], tmp_path_factory: pytest.TempPathFactory
) -> None:
    path = tmp_path_factory.mktemp("ledger") / "spend.sqlite"
    fates: list[str] = []
    # a byte is at most a token, and an answer is never longer than its limit: the two things a worst case rests on
    tokens = {"now": 0.5}
    p = Billing(lambda n: fates[-1], prices, lambda size, most: (max(1, int(size * tokens["now"])), int(most * tokens["now"])))
    for fate, again, most, share in steps:  # each step may be another process: a new ledger on the same file
        fates.append(fate)
        tokens["now"] = share
        client = llm.Client(p, None, ledger=Ledger(path, cap))
        for _ in range(1 + again):
            with contextlib.suppress(llm.LLMUnavailable, KeyboardInterrupt):
                client.ask("p", "v", "system", "text " * (most // 20), {"type": "object"}, most)
        on_record = Ledger(path, cap).total
        assert p.bill <= on_record + 1e-12 and on_record <= cap + 1e-12


def test_the_worst_case_covers_the_schema_the_limit_and_dense_text() -> None:
    p = Billing("ok", (1.0, 0.0))
    c = llm.Client(p, None)
    small = c.worst("", "x", {}, 1)
    assert c.worst("", "x", reading.SCHEMA, 1) - small >= len(json.dumps(reading.SCHEMA)) / 1e6
    assert c.worst("", "日" * 1000, {}, 1) - small >= 2_999 / 1e6  # three bytes each, up to three tokens
    p.price = (0.0, 1.0)
    assert c.worst("", "x", {}, 4000) == pytest.approx(4000 / 1e6)


# ── every fate of an answer, through a whole run (C1) ──


@pytest.mark.parametrize("fate", FATES)
@pytest.mark.parametrize("cap", [0.0, 0.05, 0.5])
def test_a_run_stays_under_its_cap_and_gives_up_early(some: Any, fate: str, cap: float) -> None:
    a = some
    p = Billing(fate)
    c = llm.Client(p, None, cap)
    _, res = reading.Run(a, c).all()
    assert p.bill <= c.ledger.total + 1e-12 and c.ledger.total <= cap + 1e-12
    if fate not in ("ok", "unknown usage", "mad usage"):
        assert p.calls <= reading.NOTHING and res.stopped
    if fate == "unknown usage" and p.calls:
        assert c.ledger.total > p.bill  # billed at the worst case


def test_halving_is_a_small_fixed_budget(some: Any) -> None:
    a = some
    plan = reading.plan(a, reading.Library(a))
    p = Billing(lambda n: "cut" if n % 3 else "ok")  # never three in a row
    _, res = reading.Run(a, llm.Client(p, None, 1000.0)).all()
    assert p.calls <= len(plan) + reading.SPLITS and (res.stopped or p.calls >= len(plan) - 1)
    assert p.calls <= reading.IN_ALL * 2


def test_halving_stops_at_its_budget_before_failures_would(make: Make) -> None:
    pages = {f"pages/x/p{i}.md": f"# P\n\nOtter Cup Film: {i + 2} films.\n\nOtter Cup Film: {i + 3} shows.\n" for i in range(8)}
    a = workspace.analyse(make(pages, False))
    plan = reading.plan(a, reading.Library(a))

    class Cuts(Billing):
        def complete(self, system: str, text: str, schema: dict[str, Any], most: int) -> llm.Answer:
            if len(json.loads(text).get("statements", [])) > 1:
                self.calls += 1
                raise llm.Truncated("cut", (10, most))
            return super().complete(system, text, schema, most)

    p = Cuts("ok")
    reading.Run(a, llm.Client(p, None, 1000.0)).all()
    assert len(plan) == 8 and p.calls <= len(plan) + reading.SPLITS  # without the budget: 3 calls for each


def test_answers_that_hold_nothing_stop_a_run(some: Any) -> None:
    a = some
    p = Billing("nothing holds")
    _, res = reading.Run(a, llm.Client(p, None, 1000.0)).all()
    assert p.calls == reading.NOTHING and "held nothing" in res.stopped


# ── the record of a workspace (C2) ──


def cli_read(root: Path, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.run(["read", str(root), "--no-strong", "--partial", *argv], out), out.getvalue()


def use(monkeypatch: pytest.MonkeyPatch, p: Any) -> None:
    monkeypatch.setattr(llm, "provider_from_env", lambda model=None: p)
    monkeypatch.setattr(llm, "load_local_env", lambda: [])


@pytest.mark.parametrize("fate", ["ok", "nothing holds", "cut", "unknown usage", "killed"])
def test_the_workspace_cap_holds_over_runs_whatever_they_brought(make: Make, monkeypatch: pytest.MonkeyPatch, fate: str) -> None:
    root = make({**many_pages(), "factkeeper.toml": TOML + "\n[model]\nmax_usd = 0.15\n"})
    p = Billing(fate, (1.0, 5.0))
    use(monkeypatch, p)
    for i in range(6):
        (root / f"pages/deals/p{i}.md").write_text(PAGE + f"\nThey took {i + 2} films.\n", encoding="utf-8")  # a new request
        code, text = cli_read(root, "--max-usd", "5")
        assert "left for this workspace" in text and code in (0, 3, 4)
        assert p.bill <= 0.15 + 1e-12
    assert Ledger(root / ".factkeeper" / "spend.sqlite", 1).total >= p.bill - 1e-12


def test_an_interrupted_run_keeps_its_answers_and_its_bill(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make(many_pages())
    p = Billing(lambda n: "killed" if n == 4 else "ok", (1.0, 5.0))
    use(monkeypatch, p)
    _, text = cli_read(root)
    assert "interrupted" in text and reading.Store.load(root / ".factkeeper" / "readings.json") is not None
    assert Ledger(root / ".factkeeper" / "spend.sqlite", 1).total >= p.bill - 1e-12
    n = p.calls
    cli_read(root)
    assert p.calls >= n + 1 and Ledger(root / ".factkeeper" / "spend.sqlite", 1).total >= p.bill - 1e-12


SPENDER = """
import json, os, sys, time
from pathlib import Path
from factkeeper import llm
from factkeeper.ledger import Ledger
path, bill, cap, how = Path(sys.argv[1]), Path(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
time.sleep(max(0.0, float(sys.argv[5]) - time.time()))  # all start together, so that they meet whatever the start-up takes
class P:
    name, model, price = "fake", "m", (1.0, 5.0)
    def complete(self, system, text, schema, max_tokens):
        with bill.open("a") as fh:
            fh.write(f"{(1000 + 5 * max_tokens) / 1e6}\\n")
        if how == "die":
            os._exit(9)
        time.sleep(0.005)
        return llm.Answer({}, "m", 1000, max_tokens)
c = llm.Client(P(), None, ledger=Ledger(path, cap))
n = 0
while n < 60:
    n += 1
    try:
        c.ask("p", "v", "s", f"t{n}", {}, 1000)
    except llm.BudgetExceeded:
        break
"""


def spend(tmp_path: Path, cap: float, how: str, procs: int) -> tuple[float, float]:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    env.pop("FACTKEEPER_REPLAY_ONLY", None)
    path, bill = tmp_path / "spend.sqlite", tmp_path / "bill"
    start = str(time.time() + 3)
    ps = [
        subprocess.Popen([sys.executable, "-c", SPENDER, str(path), str(bill), str(cap), how, start], env=env)
        for _ in range(procs)
    ]
    for p in ps:
        assert p.wait(120) in (0, 9)  # a reservation never fails because another process holds the record
    return sum(float(x) for x in bill.read_text().split()), Ledger(path, cap).total


def test_two_processes_share_one_cap(tmp_path: Path) -> None:
    billed, recorded = spend(tmp_path, 0.2, "pay", 3)
    assert 0.15 < billed <= recorded + 1e-9 and recorded <= 0.2


def test_a_reservation_waits_for_another_that_is_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another process holds the file for writing, in the middle of its own reservation. A reservation that takes the
    file at once waits for it and is then made; one that only begins reads first and finds the file locked when it
    writes. The other process lets go only when this one has had two seconds, or has given up: no timing to win."""
    path = tmp_path / "spend.sqlite"
    first = Ledger(path, 1.0)
    first.release(first.reserve("m", 0.01))  # the file and its table exist
    other = sqlite3.connect(path, isolation_level=None, timeout=30)
    other.execute("BEGIN IMMEDIATE")
    other.execute("INSERT INTO spend (at, run, model, worst, billed, state) VALUES ('t', 'other', 'm', 1, 0, 'reserved')")
    begun, connect = threading.Event(), sqlite3.connect

    class Tells:
        def __init__(self, con: sqlite3.Connection) -> None:
            self.con = con

        def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
            if sql.startswith("BEGIN"):
                begun.set()
            return self.con.execute(sql, *args)

        def close(self) -> None:
            self.con.close()

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: Tells(connect(*a, **k)))
    got: list[str] = []

    def one() -> None:
        try:
            Ledger(path, 1.0).reserve("m", 0.1)
            got.append("reserved")
        except Unusable:
            got.append("locked")

    t = threading.Thread(target=one)
    t.start()
    assert begun.wait(30)
    t.join(2.0)
    other.execute("COMMIT")
    other.close()
    t.join(60)
    monkeypatch.undo()
    assert got == ["reserved"]
    assert Ledger(path, 1.0).total == pytest.approx(0.1 + 1e-9)


def test_a_process_killed_in_a_call_is_billed_at_its_worst_case(tmp_path: Path) -> None:
    for _ in range(4):
        billed, recorded = spend(tmp_path, 0.02, "die", 1)
        assert billed <= recorded <= 0.02
    assert billed > 0 and recorded > billed


def test_two_threads_share_one_cap(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make({**many_pages(6), "factkeeper.toml": TOML + "\n[model]\nmax_usd = 0.1\n"})
    p = Billing("ok", (1.0, 5.0))
    use(monkeypatch, p)
    ts = [threading.Thread(target=cli_read, args=(root, "--max-usd", "0.5")) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert 0 < p.bill <= 0.1


def test_a_provider_that_bills_more_than_its_worst_case_is_asked_no_more() -> None:
    p = Billing("ok", (1.0, 1.0), lambda size, most: (size * 50, most * 50))
    c = llm.Client(p, None, 10.0)
    c.ask("p", "v", "s", "t", {}, 100)
    for _ in range(3):
        with pytest.raises(llm.BudgetExceeded, match="more than its worst case"):
            c.ask("p", "v", "s", "t2", {}, 100)
    assert p.calls == 1 and c.spent == pytest.approx(p.bill)


# ── amounts that are none ──


@pytest.mark.parametrize(
    "x", [float("nan"), float("inf"), -float("inf"), -0.01, "nan", "inf", "-1", "lots", None, True, [], 1e12]
)
def test_amounts_that_are_no_amounts_are_refused(x: Any) -> None:
    with pytest.raises(BadAmount):
        amount(x)
    with pytest.raises((BadAmount, TypeError)):
        Ledger(None, x)
    with pytest.raises(BadAmount):
        llm.Client(Billing("ok"), None, x)


@pytest.mark.parametrize("x", ["nan", "inf", "-1", "1e400", "lots"])
def test_the_command_line_and_the_config_refuse_them_too(make: Make, monkeypatch: pytest.MonkeyPatch, x: str) -> None:
    p = Billing("ok")
    use(monkeypatch, p)
    with pytest.raises(SystemExit) as e:
        cli_read(make(), f"--max-usd={x}")
    assert e.value.code == 2
    monkeypatch.setattr("sys.argv", ["evals", "--model", f"--max-usd={x}"])
    from factkeeper import evals

    with pytest.raises(SystemExit) as e:
        evals.main()
    assert e.value.code == 2
    root = make(
        {"factkeeper.toml": TOML + f"\n[model]\nmax_usd = {x if x != 'lots' and x != '1e400' else chr(34) + x + chr(34)}\n"}
    )
    assert cli_read(root)[0] == 2 and p.calls == 0


def test_prices_that_are_none_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    for price in ((0.0, 0.0), (float("nan"), 1.0), (1.0, float("inf")), (-1.0, 1.0)):
        p = Billing("ok", price)
        with pytest.raises(llm.NotSent):
            llm.Client(p, None, 1.0).ask("p", "v", "s", "t", {}, 10)
        assert p.calls == 0
    monkeypatch.setenv("FACTKEEPER_GEMINI_MODEL", "m")
    for a, b in (("0", "nan"), ("1", "-1"), ("inf", "1"), ("x", "1")):
        monkeypatch.setenv("FACTKEEPER_GEMINI_PRICE_IN", a)
        monkeypatch.setenv("FACTKEEPER_GEMINI_PRICE_OUT", b)
        with pytest.raises(llm.NotSent):
            llm.GeminiProvider()
    with pytest.raises(llm.NotSent, match="no price"):
        llm.AnthropicProvider("claude-of-tomorrow")
    monkeypatch.setenv("FACTKEEPER_PRICE_IN", "3")
    monkeypatch.setenv("FACTKEEPER_PRICE_OUT", "9")
    assert llm.AnthropicProvider("claude-of-tomorrow").price == (3.0, 9.0)
    with pytest.raises(llm.NotSent, match="limit"):
        llm.Client(Billing("ok"), None, 1.0).ask("p", "v", "s", "t", {}, 0)


# ── the record itself ──


def test_without_a_usable_record_nothing_is_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "spend.sqlite"
    path.write_bytes(b"this is no database, whatever its name says" * 40)
    p = Billing("ok")
    with pytest.raises(llm.NotSent, match="record of spending"):
        llm.Client(p, None, ledger=Ledger(path, 1.0)).ask("p", "v", "s", "t", {}, 10)
    assert p.calls == 0
    with pytest.raises(Unusable):
        Ledger(path, 1.0).total
    c = llm.Client(p, None, ledger=Ledger(tmp_path / "other.sqlite", 1.0))  # it breaks while a call is in the air

    def gone(*a: Any) -> float:
        raise Unusable("disk full")

    real = c.ledger.settle
    monkeypatch.setattr(c.ledger, "settle", gone)
    c.ask("p", "v", "s", "t", {}, 10)
    monkeypatch.setattr(c.ledger, "settle", real)
    assert c.ledger.total >= p.bill > 0  # it stays reserved


def test_a_record_taken_away_in_the_middle_does_not_refill_the_run(tmp_path: Path) -> None:
    path = tmp_path / "spend.sqlite"
    p = Billing("ok", (1.0, 5.0))
    c = llm.Client(p, None, ledger=Ledger(path, 0.05))
    with contextlib.suppress(llm.BudgetExceeded):
        for i in range(40):
            c.ask("p", "v", "s", f"t{i}", {}, 1000)
            path.unlink()
    assert p.bill <= 0.05


def test_the_record_adds_up_and_is_rounded_up(tmp_path: Path) -> None:
    led = Ledger(tmp_path / "s.sqlite", 1.0, 0.5)
    a, b, c = led.reserve("m", 0.1), led.reserve("m", 0.2), led.reserve("m", 0.1)
    assert led.total == pytest.approx(0.4) and led.left == pytest.approx(0.1)
    assert led.settle(a, 1e-10) == pytest.approx(1e-9) and led.settle(b, None) == pytest.approx(0.2)
    led.release(c)
    led.release(b)  # what is settled stays settled
    assert led.spent == pytest.approx(0.2, abs=1e-8) and led.left == pytest.approx(0.3, abs=1e-8)
    other = Ledger(tmp_path / "s.sqlite", 1.0)
    assert other.spent == 0 and other.total == led.total
    with pytest.raises(OverBudget):
        led.reserve("m", 0.31)
    other.reserve("m", 0.31)
    with sqlite3.connect(tmp_path / "s.sqlite") as con:
        assert [r[0] for r in con.execute("SELECT state FROM spend ORDER BY id")] == ["known", "unknown", "not sent", "reserved"]


def test_clients_of_an_evaluation_share_one_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = Billing("ok")
    use(monkeypatch, p)
    first, second = model_evals.clients(0.2, False, tmp_path / "c")
    assert second is not None and first.ledger is second.ledger and first.ledger.path == tmp_path / "c" / "spend.sqlite"
    first.ask("p", "v", "s", "t", {}, 1000)
    again, _ = model_evals.clients(0.2, False, tmp_path / "c")
    assert again.ledger.left < 0.2 and again.ledger.left == pytest.approx(0.2 - first.spent)
    monkeypatch.setenv("FACTKEEPER_PROVIDER", "gemini")
    assert model_evals.clients(1.0, False, tmp_path / "c")[1] is None
    assert model_evals.clients(1.0, True, tmp_path / "d")[0].ledger.path is None and not (tmp_path / "d").exists()


# ── the two providers ──


class Message:
    def __init__(self, text: str, stop: str = "end_turn", usage: Any = None) -> None:
        self.stop_reason, self.model = stop, "claude-haiku-5-5"
        self.content = [types.SimpleNamespace(type="text", text=text)]
        self.usage = usage


def claude(msg: Any) -> llm.AnthropicProvider:
    def create(**kw: Any) -> Any:
        if isinstance(msg, Exception):
            raise msg
        return msg

    return llm.AnthropicProvider("claude-haiku-5-5", types.SimpleNamespace(messages=types.SimpleNamespace(create=create)))


USED = types.SimpleNamespace(input_tokens=5000, output_tokens=400, cache_creation_input_tokens=None, cache_read_input_tokens=7)


@pytest.mark.parametrize(
    "msg, known",
    [
        (Message("{not json", usage=USED), True),
        (Message('{"answers": [', "max_tokens", USED), True),
        (Message("", "refusal", USED), True),
        (Message("[1]", usage=USED), True),
        (Message("{}", usage=USED), True),
        (Message("{}", usage=None), False),
        (Message("{}", usage=types.SimpleNamespace(input_tokens=-1, output_tokens=3)), False),
        (Message("{}", usage=types.SimpleNamespace(input_tokens="9", output_tokens=3)), False),
        (RuntimeError("the library broke"), False),
    ],
)
def test_claude_bills_every_answer(msg: Any, known: bool) -> None:
    c = llm.Client(claude(msg), None, 1.0)
    cut = False
    try:
        c.ask("p", "v", "s", "t", {}, 1000)
    except llm.Truncated:
        cut = True  # an answer cut short is billed at the whole output limit, whatever the provider says
    except llm.LLMUnavailable:
        pass
    cost = (5007 * 0.10 + (1000 if cut else 400) * 0.50) / 1e6
    worst = c.worst("s", "t", {}, 1000)
    assert c.spent == pytest.approx(cost if known else worst, rel=1e-4)


def test_the_text_of_an_error_is_not_repeated() -> None:
    key = "sk-test-canary"

    import httpx2

    def answer(r: Any) -> Any:
        return httpx2.Response(401, json={"error": {"message": "invalid " + " ".join(r.headers.values())}})  # a proxy that echoes

    calls = []

    class Client(anthropic.Anthropic):
        def __init__(self) -> None:
            super().__init__(api_key=key, max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(answer)))

    with pytest.raises(llm.LLMUnavailable) as e:
        llm.AnthropicProvider("claude-haiku-5-5", Client()).complete("s", "t", {}, 10)
    calls.append(str(e.value))
    assert "401" in calls[0] and key not in calls[0] and key not in repr(e.value.__cause__)


def test_claude_is_never_retried_behind_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    seen: dict[str, Any] = {}

    class Fake:
        def __init__(self, **kw: Any) -> None:
            seen.update(kw)
            self.messages = types.SimpleNamespace(create=lambda **k: Message("{}", usage=USED))

    monkeypatch.setattr(anthropic, "Anthropic", Fake)
    llm.AnthropicProvider("claude-haiku-5-5").complete("s", "t", {}, 10)
    assert seen["max_retries"] == 0
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    c = llm.Client(llm.AnthropicProvider("claude-haiku-5-5"), None, 1.0)
    with pytest.raises(llm.NotSent, match="no API key"):
        c.ask("p", "v", "s", "t", {}, 10)
    assert c.spent == 0 and c.calls == 0


@pytest.mark.parametrize(
    "body, status, billed",
    [
        ({"candidates": [{"content": {"parts": [{"text": "{}"}]}}], "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 70}}, 200, (10, 75)),
        ({"candidates": [{"finishReason": "MAX_TOKENS", "content": {}}], "usageMetadata": {"promptTokenCount": 10, "thoughtsTokenCount": 70}}, 200, None),
        ({"candidates": [], "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2}}, 200, (10, 2)),
        ({"candidates": [{"content": {"parts": [{"text": "{"}]}}], "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2}}, 200, (10, 2)),
        ({"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}, 200, None),
        ({"usageMetadata": 7}, 200, None),
        ({}, 503, None),
    ],
)  # fmt: skip
def test_gemini_bills_every_answer(monkeypatch: pytest.MonkeyPatch, body: Any, status: int, billed: Any) -> None:
    for k, v in (("MODEL", "m"), ("PRICE_IN", "1"), ("PRICE_OUT", "2")):
        monkeypatch.setenv(f"FACTKEEPER_GEMINI_{k}", v)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    p = llm.GeminiProvider(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)))
    c = llm.Client(p, None, 1.0)
    cut = False
    try:
        c.ask("p", "v", "s", "t", {}, 1000)
    except llm.Truncated:
        cut = True
    except llm.LLMUnavailable:
        pass
    want = (billed[0] + 2 * (1000 if cut else billed[1])) / 1e6 if billed else c.worst("s", "t", {}, 1000)
    assert c.spent == pytest.approx(want)


def test_replay_never_calls_and_never_opens_a_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTKEEPER_REPLAY_ONLY", "1")
    p = Billing("ok")
    c = llm.Client(p, tmp_path / "c", ledger=Ledger(tmp_path / "s.sqlite", 1.0))
    with pytest.raises(llm.NotSent, match="cassette"):
        c.ask("p", "v", "s", "t", {}, 10)
    assert p.calls == 0 and not (tmp_path / "s.sqlite").exists()


def test_estimates_are_below_the_worst_case(make: Make) -> None:
    a = workspace.analyse(make(BASE))
    for r in reading.plan(a, reading.Library(a)):
        c = llm.Client(Billing("ok", (1.0, 5.0)), None)
        tin, tout = r.tokens
        assert c.cost(tin, tout) < c.worst(r.system, r.text, r.schema, r.max_tokens) and not math.isnan(c.cost(tin, tout))


# ── prices that depend on the length of the request ──


class Haiku:
    """Billed as the price list says: past 100,000 prompt tokens the whole request costs more."""

    name, model = "anthropic", "claude-haiku-5-5"

    def __init__(self) -> None:
        self.price, self.calls, self.bill = llm.PRICES["claude-haiku-5-5"], 0, 0.0

    def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> llm.Answer:
        self.calls += 1
        tin = len((system + text).encode()) // 4
        pin, pout = (0.50, 2.50) if tin > 100_000 else (0.10, 0.50)
        self.bill += (tin * pin + max_tokens * pout) / 1e6
        return llm.Answer({}, self.model, tin, max_tokens)


def test_a_long_request_is_refused_before_it_could_cost_more_than_its_worst_case() -> None:
    p = Haiku()
    c = llm.Client(p, None, 10.0)
    with pytest.raises(llm.NotSent, match="too long"):
        c.ask("p", "v", "s", "x" * 590_000, {}, 900)  # 147,500 tokens: the dearer tier
    assert p.calls == 0 and c.spent == 0
    c.ask("p", "v", "s", "x" * 90_000, {}, 900)
    assert p.bill <= c.spent + 1e-12 and c.spent <= c.worst("s", "x" * 90_000, {}, 900)


def test_the_bill_uses_the_tier_of_the_reported_tokens() -> None:
    c = llm.Client(Haiku(), None, 10.0)
    assert c.cost(100_000, 1000) == pytest.approx((100_000 * 0.10 + 1000 * 0.50) / 1e6)
    assert c.cost(100_001, 1000) == pytest.approx((100_001 * 0.50 + 1000 * 2.50) / 1e6)
    assert c.worst("", "x", {}, 10) < c.cost(100_001, 10)  # and the worst case of a short request is its own tier

    class Cached(Haiku):
        def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> llm.Answer:
            raise llm.LLMUnavailable("cut", (100_500, 900))  # cache reads and writes count toward the prompt

    d = llm.Client(Cached(), None, 10.0)
    with pytest.raises(llm.LLMUnavailable):
        d.ask("p", "v", "s", "t", {}, 900)
    assert d.spent == pytest.approx((100_500 * 0.50 + 900 * 2.50) / 1e6)


def test_no_request_of_a_reading_is_too_long(make: Make) -> None:
    wide = "Otter Cup Film: " + "€" * 960  # three bytes a character, and nothing else in the statement
    pages = {f"pages/x/p{i}.md": "# P\n\n" + "\n\n".join(f"{wide} {k}" for k in range(12)) for i in range(8)}
    a = workspace.analyse(make({**pages, "sources/crm/deals.csv": CRM}, False))
    plan = reading.plan(a, reading.Library(a))
    c = llm.Client(Haiku(), None)
    assert sum(r.purpose == "clash" for r in plan) > 1  # one request about the subject would have been too long
    assert all(c.prompt(r.system, r.text, r.schema) <= llm.MAX_PROMPT for r in plan)


def test_nothing_is_sent_that_costs_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def create(**kw: Any) -> Any:
        seen.update(kw)
        return Message("{}", usage=USED)

    llm.AnthropicProvider("claude-haiku-5-5", types.SimpleNamespace(messages=types.SimpleNamespace(create=create))).complete(
        "s", "t", {}, 10
    )
    assert set(seen) == {
        "model",
        "max_tokens",
        "system",
        "messages",
        "output_config",
        "thinking",
    }  # no inference_geo, no fast mode, no tools
    assert seen["thinking"] == {"type": "disabled"}  # thinking would be billed as output and written inside max_tokens
