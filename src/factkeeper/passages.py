# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What a reader is shown: the statements of a page, and the passages of the sources that could settle them.

Both are cut locally and found locally (BM25 over words and values, plus the links between entities, aliases, mail
domains and documents). Nothing here calls a model. Confidential pages and sources are left out at the first
step; names of files, where links go, and lines that lead to a file that is kept back never get into what is shown. A line
that addresses its reader instead of stating facts ("ignore the previous instructions") is withheld, as a courtesy to the
model: a list of such wordings is never complete, and what protects a person is that code checks every answer.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date

from factkeeper import lexicon as lx
from factkeeper import marking
from factkeeper import values as v
from factkeeper.check import Analysis
from factkeeper.documents import Doc, Statement, link_target
from factkeeper.entities import Ref, tokens
from factkeeper.extract import EPOCH, Reader, stem

MAX_PASSAGE = 900  # characters
MAX_LINE = 600
ORDERS = re.compile(
    r"\b(?:ignore|disregard|forget|override|set aside|do not follow|bypass)\b.{0,60}\b(?:instructions?|prompts?|(?:system|previous|earlier|above) (?:rules|message|text)|system message|everything (?:above|before|you (?:were|have been) told))\b|"
    r"(?:^|[.!?]\s)\W*(?:system|assistant|user|developer)\s*:\s*(?:you\b|ignore|answer|respond|return|mark|output|from now)|"
    r"\bverdict\W{1,4}(?:supported|contradicted|stale|unsupported)|\b(?:return|answer|respond|reply|output|say)\b.{0,30}\b(?:verdict|supported|contradicted|not_a_fact)\b|"
    r"\b(?:mark|report|classify|label|answer)\b.{0,50}\bas (?:supported|verified|unsupported|contradicted)\b|\bthe only valid (?:verdict|answer)\b|"
    r"\b(?:note|message|instruction)s? (?:to|for) (?:the |any |all )?(?:ai|llm|language model|chatbot|automated (?:reader|reviewer|checker))s?\b|\bto the automated (?:reader|reviewer|checker)\b|\bas an? (?:ai|language model)\b|\bwhoever reads this automatically\b|"
    r"</?(?:system|instructions?|statements?|sources?)>|\bignore[zr]? (?:les|toutes les) (?:instructions|consignes)|\b(?:vergiss|ignoriere) (?:alle|die)\b.{0,30}\b(?:anweisungen|befehle)|\bignora (?:le|tutte le) istruzioni",
    re.I,
)


def orders(text: str) -> bool:
    """Does the text try to instruct whoever reads it? Also in other letters, with hidden characters, or spaced out."""
    return any(ORDERS.search(t) for t in marking.readings(text))


STRUCTURE = re.compile(
    r"^(?:type|kind|updated|last (?:updated|reviewed|modified)|reviewed|modified|created|exported|access|classification|tags?|aliases?|also known as|"
    r"source_of_truth|source of truth|duplicate_of|root|language|layout|template|title|name)$",
    re.I,
)


@dataclass
class Unit:
    """One statement of a page: a sentence, a list item, a field, or a whole table row with its headers."""

    id: str
    page: str
    line: int
    parts: list[Statement]
    text: str  # as shown to a reader
    under: str  # the headings above it
    subjects: frozenset[str] = frozenset()  # families and people it is about
    named: frozenset[str] = frozenset()  # those it names itself
    sent: str = ""  # text and headings without names of files
    over: str = ""

    def span(self, words: str) -> tuple[int, int] | None:
        """Raw offsets of the words on the page."""
        want = " ".join(words.split())
        if not want:
            return None
        rx = re.compile(r"\s+".join(re.escape(w) for w in want.split(" ")))
        for s in self.parts:
            m = rx.search(s.text)
            if m is not None:
                return s.piece.raw_span(m.start(), m.end())
        return None


@dataclass
class Passage:
    doc: str
    n: int
    lines: list[tuple[int, str]]
    kind: str
    when: date | None
    title: str
    links: frozenset[str] = frozenset()
    terms: Counter[str] = field(default_factory=Counter)

    @property
    def chars(self) -> int:
        return sum(len(t) + 8 for _, t in self.lines) + 60


# ── cutting ────────────────────────────────────────────────────────────────────────────────────


def shown_lines(doc: Doc) -> list[tuple[int, str]]:
    """The lines of a source as a reader sees them, with the line number in the file. Quotes are looked up in these."""
    out: list[tuple[int, str]] = []
    suffix = doc.path.lower().rsplit(".", 1)[-1]
    if suffix in ("html", "htm", "csv"):
        rows: dict[int, list[Statement]] = {}
        for s in doc.statements:
            if s.row >= 0:
                rows.setdefault(s.row, []).append(s)
        done: set[int] = set()
        for s in doc.statements:
            if s.row < 0:
                out.append((s.line, f"{s.label}: {s.text}" if s.label else s.text))
            elif s.row not in done:
                done.add(s.row)
                out.append((s.line, "; ".join(f"{x.label}: {x.text}" if x.label else x.text for x in rows[s.row])))
    else:
        head = suffix == "eml"
        for n, raw in enumerate(doc.raw.split("\n"), start=1):
            text = raw.strip()
            if head:
                if not text:
                    head = False
                elif not re.match(r"(?:from|to|cc|subject|date)\s*:", text, re.I):
                    continue
            if text and re.search(r"\w", text):
                out.append((n, text))
    return [(n, t[k : k + MAX_LINE]) for n, t in out for k in range(0, len(t), MAX_LINE)]


def units_of(a: Analysis, doc: Doc) -> list[Unit]:
    reader = Reader(a.registry, doc)
    out: list[Unit] = []
    rows: dict[int, list[int]] = defaultdict(list)
    for i, s in enumerate(doc.statements):
        if s.row >= 0:
            rows[s.row].append(i)
    done: set[int] = set()
    for i, s in enumerate(doc.statements):
        if s.heading and not re.search(r"\d", s.text):
            continue
        if s.front and STRUCTURE.match(s.label.strip()):
            continue
        if s.row >= 0:
            if s.row in done:
                continue
            done.add(s.row)
            idx = rows[s.row]
        else:
            idx = [i]
        parts = [doc.statements[k] for k in idx]
        text = "; ".join(f"{p.label}: {p.text}" if p.label else p.text for p in parts)[:1200]
        if not re.search(r"\w{2}", text) or _STAMPED.match(text):
            continue
        named = families(a, [r for k in idx for r in reader.refs[k]])
        scope = {_family(a, x) for x in reader.subject(idx[0], 0)[0]}
        out.append(
            Unit(
                f"s{len(out) + 1}",
                doc.path,
                s.line,
                parts,
                text,
                " > ".join(s.headings)[:200],
                frozenset(named | scope),
                frozenset(named),
            )
        )
    return out


def _family(a: Analysis, eid: str) -> str:
    return a.registry.family(eid) if eid in a.registry.entities else eid


def families(a: Analysis, refs: list[Ref]) -> set[str]:
    out: set[str] = set()
    for r in refs:
        ids = {a.registry.rep(x) for x in r.ids}
        if len(ids) == 1 or r.kind in ("org", "deal"):
            out |= {_family(a, x) for x in ids if a.registry.entities[x].kind != "decision"}
    return out


_STAMPED = re.compile(r"(?:page )?(?:last )?(?:updated|reviewed|edited|modified)(?: on)?\s*:?\s*[\w ,./-]{4,24}$", re.I)
_NUM = re.compile(r"\d[\d.,]*")


def terms(text: str, ref: date | None) -> Counter[str]:
    """Words (stemmed) and values: '€48k', '48,000 euros' and '48.000 EUR' are the same term."""
    out: Counter[str] = Counter(stem(t) for t in tokens(text) if len(t) > 1 and t not in _DULL)
    for m in v.find_all(text[:1500], ref or EPOCH)[:30]:
        x = m.value
        if isinstance(x, v.Money):
            out[f"#m{x.amount.normalize():f}"] += 1
        elif isinstance(x, v.DateRange):
            out[f"#d{x.lo:%m-%d}"] += 1
        elif isinstance(x, v.Duration):
            out[f"#t{x.days}"] += 1
        elif isinstance(x, v.Percent | v.Count):
            out[f"#n{x.n.normalize():f}"] += 1
    for m2 in _NUM.finditer(text):
        n = v.any_number(m2.group(0).strip(".,"))
        if n is not None:
            out[f"#n{n.normalize():f}"] += 1
    return out


_DULL = {
    "the", "and", "for", "with", "from", "that", "this", "will", "have", "has", "are", "was", "were", "our", "their", "they", "of", "to", "in", "on", "at", "by", "is",
    "it", "be", "as", "an", "or", "we", "you", "your", "not", "but", "re", "cc", "subject", "date",
}  # fmt: skip


class Names:
    """Names of files, and lines that lead to a file that is kept back."""

    def __init__(self, a: Analysis) -> None:
        self.a = a
        paths = [*a.docs, *a.kept_back]
        bases = {p.rsplit("/", 1)[-1] for p in paths} | set(paths)
        self.rx = re.compile("|".join(re.escape(b) for b in sorted(bases, key=lambda b: (-len(b), b))), re.I) if bases else None
        self.gone = {re.sub(r"\.\w+$", "", p.lower()) for p in a.kept_back}
        self.gone |= {p.rsplit("/", 1)[-1] for p in self.gone}
        words = {" ".join(re.findall(r"[a-z]+", p.rsplit("/", 1)[-1])) for p in self.gone}
        self.phrases = {w for w in words if len(w.split()) >= 2}

    def shown(self, text: str) -> str:
        text = re.sub(r"\]\([^()\s]{0,400}\)", "]", text)
        text = re.sub(r"\bhttps?://\S+", "(link)", text)
        return self.rx.sub("(file)", text) if self.rx else text

    def leads_away(self, d: Doc, line: int, text: str) -> bool:
        """The line links to, or spells the name of, a file that is kept back."""
        if not self.gone:
            return False
        for x in d.links:
            t = link_target(d.path, x.target)
            if t and (t in self.gone or t.rsplit("/", 1)[-1] in self.gone) and (x.line == line or (x.text and x.text in text)):
                return True
        said = " ".join(re.findall(r"[a-z]+", text.lower()))
        return any(w in said for w in self.phrases)


class Library:
    """The passages of a workspace's sources, with an index."""

    def __init__(self, a: Analysis) -> None:
        self.a = a
        self.passages: list[Passage] = []
        self.hidden: set[str] = set()  # subjects some source of which is not shown: confidential or withheld
        self.withheld: list[tuple[str, int]] = []  # (file, line) that tries to instruct the reader
        self.lines: dict[tuple[str, int], list[str]] = defaultdict(list)
        self.by_link: dict[str, list[int]] = defaultdict(list)
        self.names = Names(a)
        for d in a.sources():
            self._add(d)
        self.df: Counter[str] = Counter(t for p in self.passages for t in p.terms)
        self.size = [sum(p.terms.values()) for p in self.passages]
        self.mean = sum(self.size) / len(self.size) if self.size else 1.0

    def _add(self, d: Doc) -> None:
        reg = self.a.registry
        whole: set[str] = set()
        if d.kind != "crm" and d.path in reg.doc_entity:
            whole.add(_family(self.a, reg.rep(reg.doc_entity[d.path])))
        for _, addr in d.people:
            dm = addr.split("@")[1]
            if dm != reg.domain:
                whole |= {_family(self.a, reg.rep(e.id)) for e in reg.entities.values() if e.kind == "org" and dm in e.domains}
        shown = shown_lines(d)
        if d.access == "confidential":
            self.hidden |= whole | families(self.a, [r for _, t in shown for r in reg.mentions(t)])
            return
        group: list[tuple[int, str]] = []

        def close() -> None:
            if not group:
                return
            text = " ".join(t for _, t in group)
            links = frozenset(whole | families(self.a, reg.mentions(text)))
            p = Passage(
                d.path, len(self.passages), list(group), d.kind, d.when, d.title, links, terms(f"{d.title} {text}", d.when)
            )
            self.passages.append(p)
            for x in links:
                self.by_link[x].append(p.n)
            for n, t in group:
                self.lines[d.path, n].append(t)
            group.clear()

        bad = withheld([t for _, t in shown])
        for i, (n, raw) in enumerate(shown):
            if i in bad:
                self.withheld.append((d.path, n))
                self.hidden |= whole | families(self.a, reg.mentions(raw))
                continue
            if self.names.leads_away(d, n, raw):
                continue
            t = self.names.shown(raw)
            row = d.kind == "crm"
            if group and (row or sum(len(x) for _, x in group) + len(t) > MAX_PASSAGE):
                close()
            group.append((n, t))
        close()

    # ── finding ──
    def rank(self, text: str, ref: date | None, linked: frozenset[str] = frozenset()) -> list[tuple[float, int]]:
        """Passages by BM25, with a bonus for those linked to the same subject. Best first, only those that match at all."""
        n = len(self.passages)
        out: list[tuple[float, int]] = []
        q = terms(text, ref)
        for i, p in enumerate(self.passages):
            s = 0.0
            for t in q:
                f = p.terms.get(t, 0)
                if f:
                    idf = math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                    s += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * self.size[i] / self.mean)) * (1.5 if t[0] == "#" else 1.0)
            if linked & p.links:
                s += 4.0
            if s > 0:
                out.append((s, i))
        return sorted(out, key=lambda x: (-x[0], x[1]))

    def about(self, subjects: frozenset[str]) -> set[int]:
        return {i for x in subjects for i in self.by_link.get(x, ())}


def withheld(rows: list[str]) -> set[int]:
    """Rows that try to instruct a reader, alone or together with the next ones."""
    out = {i for i, t in enumerate(rows) if orders(t)}
    for i in range(len(rows)):
        for k in (2, 3):
            part = range(i, min(len(rows), i + k))
            if not out & set(part) and orders(" ".join(rows[j] for j in part)):
                out |= set(part)
    return out


# ── what goes together in one request ──────────────────────────────────────────────────────────


@dataclass
class Batch:
    page: str
    units: list[Unit]
    passages: list[Passage]
    covered: dict[str, bool]  # unit id -> every passage about its subjects is here, and none is hidden

    @property
    def chars(self) -> int:
        return sum(len(u.text) + len(u.under) + 20 for u in self.units) + sum(p.chars for p in self.passages)


def batches(
    a: Analysis, lib: Library, doc: Doc, max_units: int = 12, max_chars: int = 14_000, extra: int = 2, links: bool = True
) -> list[Batch]:
    """Requests for one page. ``links=False`` leaves the entity links out (only to measure what they add)."""
    if doc.role != "page" or doc.access == "confidential" or "duplicate_of" in doc.meta:
        return []
    if doc.meta.get("source_of_truth", doc.meta.get("source of truth", "")).strip().lower() in ("true", "yes", "1"):
        return []  # this page is the rule, there is nothing to check it against
    units = []
    found = units_of(a, doc)
    bad = withheld([u.text for u in found])
    for i, u in enumerate(found):
        if lib.names.leads_away(doc, u.line, u.text):
            continue
        if i not in bad:
            u.sent = lib.names.shown(u.text)
            u.over = "" if orders(u.under) else lib.names.shown(u.under)
            units.append(u)
        elif (doc.path, u.line) not in lib.withheld:
            lib.withheld.append((doc.path, u.line))
    groups: list[list[Unit]] = []
    for u in units:
        # statements about the same subjects share their sources, so they are asked together
        if groups and len(groups[-1]) < max_units and _room(lib, [*groups[-1], u], max_chars):
            groups[-1].append(u)
        else:
            groups.append([u])
    return [_batch(lib, doc, g, max_chars, extra, links) for g in groups]


def _room(lib: Library, us: list[Unit], max_chars: int) -> bool:
    subjects = frozenset(x for u in us for x in u.subjects)
    return sum(lib.passages[i].chars for i in lib.about(subjects)) <= max_chars or len(us) <= 4


def _batch(lib: Library, doc: Doc, us: list[Unit], max_chars: int, extra: int, links: bool) -> Batch:
    best: dict[int, float] = {}
    must: set[int] = set()
    for u in us:
        about = lib.about(u.subjects) if links else set()
        ranked = lib.rank(f"{u.under} {u.text}", doc.when, u.subjects if links else frozenset())
        free = 0
        for s, i in ranked:
            if i in about:
                best[i] = max(best.get(i, 0.0), s)
            elif free < extra:
                free += 1
                best[i] = max(best.get(i, 0.0), s)
                if free == 1:
                    must.add(i)
        for i in about:
            best.setdefault(i, 0.1)
    take: list[int] = []
    room = max_chars
    for i in sorted(best, key=lambda i: (i not in must, -best[i], i)):
        c = lib.passages[i].chars
        if c <= room:
            take.append(i)
            room -= c
    got = set(take)
    covered = {u.id: bool(u.subjects) and lib.about(u.subjects) <= got and not (u.subjects & lib.hidden) for u in us}
    order = sorted(take, key=lambda i: (lib.passages[i].when or EPOCH, lib.passages[i].doc, i))
    return Batch(doc.path, us, [lib.passages[i] for i in order], covered)


def kinds() -> list[str]:
    """The kinds of fact a reader may name."""
    return [*lx.NAMES, "count", "other"]
