# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""A workspace: a folder with ``pages/``, ``sources/`` and an optional ``factkeeper.toml``.

[company]
name = "Tallowmere Sport & Media"
domain = "tallowmere.example"
day_first = true

[access]                       # the strictest of the folder and the marking in the file counts
confidential = ["pages/hr/**", "sources/legal/private/**"]
public = ["pages/public/**"]

[model]
max_usd = 1.0                  # what reading this workspace with a model may cost in all, over every run

[required]                     # by page type; replaces the built-in list for that type
client = ["owner", "status", "contact"]
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import time
import tomllib
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path

from factkeeper import check, documents, extract
from factkeeper.documents import Doc, Unreadable
from factkeeper.entities import build
from factkeeper.ledger import BadAmount, amount

MAX_FILES = 5_000


@dataclass
class Config:
    company: str = ""
    domain: str = ""
    day_first: bool = True
    access: list[tuple[str, str]] = field(default_factory=list)  # (glob, level)
    required: dict[str, list[str]] = field(default_factory=dict)
    title: str = ""
    as_of: date | None = None  # what "today" is, for a frozen demo
    max_usd: float = 1.0  # what reading this workspace with a model may cost in all

    released: dict[str, str] = field(default_factory=dict)  # path -> hash of the file a person looked at and let go

    def level(self, path: str) -> str:
        return self.rule(path)[0]

    def rule(self, path: str) -> tuple[str, bool]:
        """(level of the folder, was it set?). Case, slashes and a forgotten "/**" never decide whether a folder is kept back."""
        for glob, level in self.access:
            if matches(path, glob):
                return level, True
        return "internal", False


def matches(path: str, glob: str) -> bool:
    p = "/" + path.replace("\\", "/").casefold().strip("/")
    g = re.sub(r"/{2,}", "/", glob.replace("\\", "/").strip().casefold()).removeprefix("./").strip("/")
    if not g:
        return False
    g = re.sub(r"[\[\]]", lambda m: f"[{m.group(0)}]", g)  # only * and ? are wildcards: a bracket is a letter of a folder name
    return any(fnmatch.fnmatchcase(p, t) for x in ("/" + g, "*/" + g) for t in (x, x + "/*", x.removesuffix("/**") + "/*"))


class ConfigError(ValueError):
    pass


def read_config(root: Path) -> Config:
    path = root / "factkeeper.toml"
    if not path.exists():
        return Config()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"factkeeper.toml: {exc}") from exc
    if bad := set(raw) - set(_SECTIONS):
        raise ConfigError(f"factkeeper.toml: unknown section {sorted(bad)[0]!r}; use {', '.join(_SECTIONS)}")
    part: dict[str, dict[str, object]] = {}
    for name, keys in _SECTIONS.items():
        got = raw.get(name, {})
        if not isinstance(got, dict):
            raise ConfigError(f"factkeeper.toml: {name} must be a section: [{name}]")
        if keys and (odd := set(got) - set(keys)):
            what = "access level" if name == "access" else f"setting in [{name}]"
            raise ConfigError(f"factkeeper.toml: unknown {what} {sorted(odd)[0]!r}; use {', '.join(keys)}")
        part[name] = got
    co = part["company"]
    for key, kind in (("name", str), ("domain", str), ("title", str), ("day_first", bool), ("as_of", date)):
        if key in co and (not isinstance(co[key], kind) or isinstance(co[key], datetime)):
            raise ConfigError(f"factkeeper.toml: [company] {key} must be a {_KIND[kind]}")
    access = [(g, lvl) for lvl in ("confidential", "internal", "public") for g in _texts(part["access"], "access", lvl)]
    required = {k.lower(): _texts(part["required"], "required", k) for k in part["required"]}
    try:
        cap = amount(part["model"].get("max_usd", 1.0), "[model] max_usd")
    except BadAmount as exc:
        raise ConfigError(f"factkeeper.toml: {exc}") from exc
    as_of = co.get("as_of")
    return Config(
        str(co.get("name", "")), str(co.get("domain", "")).lower(), bool(co.get("day_first", True)), access, required, str(co.get("title", "")),
        as_of if isinstance(as_of, date) else None, cap, released(root),
    )  # fmt: skip


_SECTIONS: dict[str, tuple[str, ...]] = {
    "company": ("name", "domain", "title", "day_first", "as_of"), "access": documents.LEVELS, "model": ("max_usd",), "required": (),
}  # fmt: skip
_KIND = {str: "text", bool: "yes or no (true, false)", date: "date"}


def _texts(part: dict[str, object], name: str, key: str) -> list[str]:
    got = part.get(key, [])
    if not isinstance(got, list) or not all(isinstance(x, str) and x.strip() for x in got):
        raise ConfigError(f'factkeeper.toml: [{name}] {key} must be a list of texts: {key} = ["..."]')
    return [str(x) for x in got]


def released_raw(root: Path) -> dict[str, dict[str, str]]:
    """What a person looked at and let go although words in it could be a marking."""
    try:
        got = json.loads((root / ".factkeeper" / "released.json").read_text(encoding="utf-8"))
        return {str(k): {str(a): str(b) for a, b in x.items()} for k, x in got.items() if "sha256" in x}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}  # then they are kept back


def released(root: Path) -> dict[str, str]:
    return {k: x["sha256"] for k, x in released_raw(root).items()}


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(path)


def files(root: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """([(workspace path, role)] in a fixed order, what was left out and why). Links that leave the folder are not followed."""
    out: list[tuple[str, str]] = []
    left: list[str] = []
    for role, suffixes in (("page", documents.PAGE_SUFFIXES), ("source", documents.SOURCE_SUFFIXES)):
        base = root / f"{role}s"
        if not base.is_dir() or base.is_symlink() or base.is_junction():
            continue
        mine: list[tuple[str, str]] = []
        for at, dirs, names in os.walk(base):
            here = Path(at)
            dirs[:] = sorted(
                d for d in dirs if not d.startswith(".") and not (here / d).is_symlink() and not (here / d).is_junction()
            )
            for n in names:
                p = here / n
                if not n.startswith(".") and p.suffix.lower() in suffixes and p.is_file() and not p.is_symlink():
                    mine.append((p.relative_to(root).as_posix(), role))
        mine.sort()
        if len(mine) > MAX_FILES:
            left.append(f"{len(mine) - MAX_FILES} more {role}s: at most {MAX_FILES} are read")
        out += mine[:MAX_FILES]
    return out, left


class Cache:
    """Parsed documents by content, shared by every session of a process (bounded)."""

    def __init__(self, size: int = 2_000) -> None:
        self.size = size
        self.items: OrderedDict[str, Doc] = OrderedDict()

    def get(self, path: str, data: bytes, role: str, level: str, explicit: bool = False) -> Doc:
        key = hashlib.sha256(f"{path}|{role}|{level}|{explicit}|".encode() + data).hexdigest()
        doc = self.items.pop(key, None)
        if doc is None:
            doc = documents.parse(path, data, role, level, explicit)
        self.items[key] = doc
        while len(self.items) > self.size:
            self.items.popitem(last=False)
        return doc


CACHE = Cache()


def load(
    root: Path, cfg: Config | None = None, until: date | None = None
) -> tuple[dict[str, Doc], list[tuple[str, str]], Config]:
    """Read every file; ``until`` leaves out sources dated later (for replaying how the year went)."""
    cfg = cfg or read_config(root)
    docs: dict[str, Doc] = {}
    found, left = files(root)
    unreadable: list[tuple[str, str]] = [("", x) for x in left]
    for glob, level in cfg.access:  # a pattern that keeps nothing back is most likely a mistake
        if not any(matches(p, glob) for p, _ in found):
            unreadable.append(("factkeeper.toml", f"the {level} pattern {glob!r} matches no file"))  # shown to those who read all
    for path, role in found:
        level, explicit = cfg.rule(path)
        try:
            data = (root / path).read_bytes()
            doc = CACHE.get(path, data, role, level, explicit)
        except (Unreadable, OSError) as exc:
            unreadable.append((path, str(exc)))
            continue
        if doc.unsure and cfg.released.get(path) == hashlib.sha256(data).hexdigest():
            doc = replace(doc, access=level, unsure="")
        if until and role == "source" and doc.when and doc.when > until:
            continue
        docs[path] = doc
    return spread(docs), unreadable, cfg


def spread(docs: dict[str, Doc]) -> dict[str, Doc]:
    """A mail that answers a confidential one, or repeats lines of a confidential text, is confidential too."""
    secret = [d for d in docs.values() if d.access == "confidential" and d.role == "source"]
    if not secret:
        return docs
    out = dict(docs)
    todo = list(secret)
    ids = {d.ids[0] for d in secret if d.ids and d.ids[0]}
    said = {x for d in secret if not d.path.lower().endswith(".csv") for x in _sayings(d)}
    while todo:
        todo = []
        for d in out.values():
            if d.access == "confidential" or d.role != "source" or d.path.lower().endswith(".csv"):
                continue
            answers = bool(ids & set(d.ids[1:]))
            if answers or said & _sayings(d):
                why = "it answers a confidential mail" if answers else "it repeats lines of a confidential file"
                new = replace(d, access="confidential", unsure=why)
                out[d.path] = new
                todo.append(new)
        ids |= {d.ids[0] for d in todo if d.ids and d.ids[0]}
        said |= {x for d in todo for x in _sayings(d)}
    return out


def _sayings(d: Doc) -> set[str]:
    body = d.raw.split("\n\n", 1)[-1] if d.kind == "email" else d.raw
    rows = (re.sub(r"[\W_]+", " ", re.sub(r"^(?:\s*>)+", "", x)).strip().lower() for x in body.split("\n"))
    return {x for x in rows if len(x) >= 32 and len(x.split()) >= 5}


def analyse(root: Path, cfg: Config | None = None, until: date | None = None, clearance: str = "confidential") -> check.Analysis:
    docs, unreadable, cfg = load(root, cfg, until)
    return visible(analyse_docs(docs, unreadable, cfg), clearance)


def visible(a: check.Analysis, clearance: str) -> check.Analysis:
    """The workspace as somebody with this clearance sees it: read again as if the other files were not there.

    Nothing that is counted, shown, compared, proposed or sent can then depend on a file this person may not read."""
    top = check.RANK[clearance]
    if all(check.RANK[d.access] <= top for d in a.docs.values()) and (top == 2 or not a.unreadable):
        return a
    docs = {p: d for p, d in a.docs.items() if check.RANK[d.access] <= top}
    # an unreadable file may carry any marking
    out = analyse_docs(docs, [x for x in a.unreadable if not x[0]] if top < 2 else a.unreadable, a.cfg)
    out.kept_back = {p for p in a.docs if p not in docs}
    return out


def analyse_docs(docs: dict[str, Doc], unreadable: list[tuple[str, str]], cfg: Config) -> check.Analysis:
    t0 = time.perf_counter()
    docs, unreadable = dict(docs), list(unreadable)
    reg = build(list(docs.values()), cfg.company, cfg.domain)
    claims: dict[str, list[extract.Claim]] = {}
    for path, doc in list(docs.items()):
        try:
            r = extract.Reader(reg, doc, cfg.day_first)
            claims[path] = r.claims() + (extract.decision_claims(reg, doc, r) if doc.role == "source" else [])
        except Exception as exc:  # one broken file must not take the others with it
            unreadable.append((path, f"the file could not be understood ({type(exc).__name__})"))
            claims[path] = []
    extract.promote_threads(docs, claims)
    verdicts, findings, questions, facts = check.run(docs, reg, claims, cfg.required)
    ms = int((time.perf_counter() - t0) * 1000)
    return check.Analysis(docs, reg, claims, verdicts, findings, questions, facts, unreadable, ms, cfg=cfg)
