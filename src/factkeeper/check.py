# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Compare what the pages say with what the sources say, and report what does not hold.

Every page claim about a known entity gets one verdict. Sources are read as a timeline: a newer source changes
a fact when it has the standing to (a signed paper, the CRM's own dated row, an agreed change) and an offer or a
question never does. Where the sources themselves disagree and nothing settles it, the tool asks a person
instead of guessing.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from factkeeper import lexicon as lx
from factkeeper import values as v
from factkeeper.documents import Doc, Statement, link_target
from factkeeper.entities import Entity, Registry, core, page_kind, tokens
from factkeeper.extract import ASSERTED, EPOCH, HISTORIC, PROPOSED, Claim, same_name, stem

CLASSES = ("contradicted", "stale", "unsupported", "pages_disagree", "missing_field", "duplicate_entity", "orphan")
CLASS_NAME = {
    "contradicted": "Contradicted by source", "stale": "Stale: a newer source changes it", "unsupported": "No source supports it",
    "pages_disagree": "Two pages disagree", "missing_field": "Required field missing", "duplicate_entity": "Duplicate entity",
    "orphan": "Orphan page",
}  # fmt: skip
REQUIRED = {
    "org": ["owner", "status", "contact"],
    "deal": ["value", "start", "end", "owner", "status"],
    "person": ["role"],
    "decision": ["decided_on", "decided_by"],
}
SEVERITY = {
    "contradicted": 5,
    "stale": 4,
    "pages_disagree": 4,
    "unsupported": 3,
    "duplicate_entity": 3,
    "missing_field": 2,
    "orphan": 1,
}
RANK = {"public": 0, "internal": 1, "confidential": 2}
STAGE = {"lead": 1, "negotiating": 1, "active": 2, "paused": 3, "ended": 3, "lost": 3}  # every ended deal was once running
PEOPLE_ATTRS = {"owner", "contact", "producer", "signatory", "decided_by"}


@dataclass
class Evidence:
    doc: str
    line: int
    quote: str
    shown: str
    when: date | None
    kind: str
    relation: str  # current, earlier, proposed, other page, same thing
    start: int = 0
    end: int = 0
    value: str = ""


@dataclass
class Finding:
    cls: str
    page: str
    line: int
    start: int
    end: int
    entity: str
    attr: str
    shown: str
    quote: str
    title: str
    detail: str
    evidence: list[Evidence] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    confidence: float = 0.9
    access: str = "internal"
    correct: v.Value | None = None
    correct_shown: str = ""
    claim: Claim | None = None
    other: Claim | None = None
    basis: str = "rules"  # rules; model, checked; rules and model

    @property
    def key(self) -> str:
        """Stable while the facts behind it stay the same: a rejected finding comes back only when they change."""
        facts = [
            self.cls,
            self.page,
            self.entity,
            self.attr,
            " ".join(self.shown.split()),
            self.correct_shown,
            *sorted(self.related),
        ]
        return hashlib.sha256("\x1f".join(facts).encode()).hexdigest()[:16]

    @property
    def severity(self) -> int:
        return SEVERITY[self.cls]


@dataclass
class Question:
    """Something only a person (or, when allowed, a model held to quotes) can settle."""

    page: str
    line: int
    entity: str
    attr: str
    shown: str
    quote: str
    why: str
    evidence: list[Evidence]
    access: str = "internal"
    claim: Claim | None = None
    topic: str = "unclear"  # no_source, disputed, unclear, reading
    basis: str = "rules"

    @property
    def key(self) -> str:
        return hashlib.sha256("\x1f".join(["q", self.page, self.entity, self.attr, self.shown, self.why]).encode()).hexdigest()[
            :16
        ]


@dataclass
class Fact:
    """One attribute of one entity as the sources tell it, oldest first."""

    entity: str
    attr: str
    current: Claim | None
    history: list[Claim]  # superseded values
    claims: list[Claim]
    disputed: list[Claim]


@dataclass
class Verdict:
    claim: Claim
    verdict: str  # supported, weak, contradicted, stale, unsupported, unsure, not_checked
    note: str
    evidence: list[Evidence]
    correct: Claim | None = None


@dataclass
class Analysis:
    docs: dict[str, Doc]
    registry: Registry
    claims: dict[str, list[Claim]]
    verdicts: list[Verdict]
    findings: list[Finding]
    questions: list[Question]
    facts: dict[tuple[str, str], Fact]
    unreadable: list[tuple[str, str]]
    ms: int = 0
    reading: Any = None  # reading.Result, when a model has read the pages
    cfg: Any = None  # workspace.Config
    kept_back: set[str] = field(
        default_factory=set
    )  # files left out of this view; never shown, only used to keep their names back

    def pages(self) -> list[Doc]:
        return sorted((d for d in self.docs.values() if d.role == "page"), key=lambda d: d.path)

    def sources(self) -> list[Doc]:
        return sorted((d for d in self.docs.values() if d.role == "source"), key=lambda d: d.path)

    def finding(self, key: str) -> Finding | None:
        return next((f for f in self.findings if f.key == key), None)


# ── comparing two claims ───────────────────────────────────────────────────────────────────────


def was(reg: Registry, a: v.Value, b: v.Value, term: int | None = None) -> bool | None:
    """Is ``a`` the value an older source gave? As ``same``, except that a figure a change names without its period ("21k a
    year, up from 18.5k") is that figure: it says what the page repeats, not that the two are equal now."""
    r = same(reg, a, b, term)
    if r is None and isinstance(a, v.Money) and isinstance(b, v.Money) and None in (a.period, b.period) and a.part == b.part:
        return abs(a.amount - b.amount) <= a.tol + b.tol and (not (a.currency and b.currency) or a.currency == b.currency)
    return r


def same(reg: Registry, a: v.Value, b: v.Value, term: int | None = None) -> bool | None:
    if isinstance(a, v.Money) and isinstance(b, v.Money):
        return v.same_money(a, b, term)
    if isinstance(a, v.DateRange) and isinstance(b, v.DateRange):
        return v.same_date(a, b)
    if isinstance(a, v.Duration) and isinstance(b, v.Duration):
        return v.same_duration(a, b)
    if isinstance(a, v.Percent) and isinstance(b, v.Percent):
        return a.n == b.n
    if isinstance(a, v.Count) and isinstance(b, v.Count):
        return v.same_count(a, b)
    if isinstance(a, v.Text) and isinstance(b, v.Text):
        if a.of == "person" and b.of == "person":
            return a.norm == b.norm or same_name(_person_name(reg, a), _person_name(reg, b))
        if a.of == "status" and b.of == "status":
            return a.norm == b.norm or (a.norm in lx.PIPELINE and b.norm in lx.PIPELINE)
        if a.of == "role" and b.of == "role":
            x, y = set(a.norm.split()), set(b.norm.split())
            return x == y or (len(x & y) >= 2 and (x <= y or y <= x))
        return a.norm == b.norm
    return None


def _person_name(reg: Registry, t: v.Text) -> str:
    e = reg.entities.get(t.norm)
    return e.name if e is not None else t.text


def told(c: Claim) -> str:
    """A value as a person would say it, whatever the sentence it came from."""
    if isinstance(c.value, v.Text):
        if c.value.of == "status":
            return {
                "active": "active",
                "paused": "on hold",
                "ended": "ended",
                "negotiating": "in negotiation",
                "lead": "a lead",
                "lost": "lost",
            }.get(c.value.norm, c.shown)
        return " ".join(c.shown.split()).strip(" .")[:70]
    if isinstance(c.value, v.Count) and c.value.unit:
        return f"{c.value.n:,.0f} {c.value.unit if c.value.n == 1 else lx.plural(c.value.unit)}"
    return c.value.shown()


def overrides(new: Claim, old: Claim) -> bool:
    """Does the later claim have the standing to change the fact?"""
    if new.authority >= 3 or new.authority >= old.authority:
        return True
    return new.change or bool(new.old)


# ── the checker ────────────────────────────────────────────────────────────────────────────────


class Checker:
    def __init__(
        self,
        docs: dict[str, Doc],
        reg: Registry,
        claims: dict[str, list[Claim]],
        required: dict[str, list[str]],
        as_of: date | None,
    ) -> None:
        self.docs, self.reg, self.claims = docs, reg, claims
        self.required = required
        self.as_of = as_of
        self.src: dict[str, list[Claim]] = defaultdict(list)  # canonical entity -> claims of sources and authoritative pages
        self.pages: list[Doc] = [d for d in docs.values() if d.role == "page"]
        self.truth_pages = {
            d.path
            for d in self.pages
            if d.meta.get("source_of_truth", d.meta.get("source of truth", "")).strip().lower() in ("true", "yes", "1")
        }
        for path in sorted(claims):
            d = docs[path]
            if d.role == "page" and path not in self.truth_pages:
                continue
            for c in claims[path]:
                if path in self.truth_pages:
                    c.authority = 4
                if c.scope:
                    self.src[self.canon(c.scope[0])].append(c)
        self._contracts()
        self._attach()
        self.facts: dict[tuple[str, str], Fact] = {}
        self.terms: dict[str, int | None] = {}

    def canon(self, eid: str) -> str:
        """A client with a single deal and that deal are one subject."""
        e = self.reg.rep(eid)
        org = e if e.startswith("org:") else self.reg.family(e) if e.startswith("deal:") else ""
        if org:
            deals = self.reg.deals_of(org)
            if len(deals) == 1:
                return deals[0]
        return e

    def _contracts(self) -> None:
        """A signed contract says by existing that the deal is active, and when it was signed."""
        for d in self.docs.values():
            if d.kind not in ("contract", "amendment") or d.path not in self.reg.doc_entity or d.when is None:
                continue
            if re.search(r"\bdraft\b|not executed", d.title + d.meta.get("status", "") + d.raw[:200], re.I):
                continue
            eid = self.canon(self.reg.doc_entity[d.path])
            first = next((s for s in d.statements if not s.front), None)
            pos = first.piece.pos if first else (0,)
            base: dict[str, Any] = {
                "scope": (eid,),
                "how": "document",
                "when": d.when,
                "authority": 4,
                "quote": first.text if first else d.title,
                "shown": d.title,
                "score": 0.5,
            }
            line = first.line if first else 1
            if d.kind == "contract":
                self.src[eid].append(
                    Claim(d.path, line, pos[0], pos[-1] + 1, "status", v.Text("signed contract", "active", "status"), **base)
                )
                self.src[eid].append(Claim(d.path, line, pos[0], pos[-1] + 1, "signed", v.DateRange(d.when, d.when), **base))

    def _attach(self) -> None:
        """A note about a client with several deals belongs to the deal whose old value or kind of delivery it names."""
        for org in [e for e in list(self.src) if e.startswith("org:")]:
            deals = self.reg.deals_of(org)
            stay: list[Claim] = []
            for c in self.src[org]:
                fit: list[str] = []
                if c.mode == ASSERTED and c.old and c.attr not in PEOPLE_ATTRS:
                    fit = [
                        d
                        for d in deals
                        if any(
                            x.attr == c.attr and x.mode == ASSERTED and same(self.reg, x.value, o)
                            for x in self.src.get(d, [])
                            for o in c.old
                        )
                    ]
                if len(fit) != 1 and c.attr.startswith("count:"):
                    fit = [d for d in deals if any(x.attr == c.attr and x.authority >= 3 for x in self.src.get(d, []))]
                if len(fit) == 1:
                    self.src[fit[0]].append(c)
                else:
                    stay.append(c)
            self.src[org] = stay

    # ── facts ──
    def relevant(self, eid: str, attr: str) -> tuple[list[Claim], list[Claim]]:
        """(claims about exactly this subject, claims about its family that may support but not contradict)"""
        e = self.canon(eid)
        mine = [c for c in self.src.get(e, []) if c.attr == attr]
        side: list[Claim] = []
        if e.startswith("deal:"):
            if attr == "contact":  # people change at the client, whichever deal the note was about
                return [c for c in self._family(e) if c.attr == attr], []
            up = [c for c in self.src.get(self.reg.family(e), []) if c.attr == attr] if self.reg.family(e) != e else []
            if attr in PEOPLE_ATTRS and not any(c.mode == ASSERTED for c in mine):
                mine = mine + up
            else:
                side += up
        elif e.startswith("org:"):
            if attr == "contact":
                return [c for c in self._family(e) if c.attr == attr], []
            for d in self.reg.deals_of(e):
                side += [c for c in self.src.get(d, []) if c.attr == attr]
        return mine, side

    def fact(self, eid: str, attr: str, quals: frozenset[str] = frozenset()) -> Fact:
        e = self.canon(eid)
        if not quals and (e, attr) in self.facts:
            return self.facts[e, attr]
        mine, _ = self.relevant(e, attr)
        mine = [c for c in mine if not lx.clash(c.quals, quals)]
        f = self._timeline(e, attr, mine)
        if not quals:
            self.facts[e, attr] = f
        return f

    def _timeline(self, e: str, attr: str, claims: list[Claim]) -> Fact:
        said = [c for c in claims if c.mode == ASSERTED]
        term = self.term(e) if attr in ("value", "budget") else None
        dated = sorted((c for c in said if c.when and not c.undated), key=lambda c: (c.when or EPOCH, c.authority, c.score))
        loose = sorted((c for c in said if not c.when or c.undated), key=lambda c: (c.undated, -c.authority))
        current: Claim | None = None
        history: list[Claim] = []
        disputed: list[Claim] = []
        for c in dated:
            if current is None:
                current = c
                continue
            eq = same(self.reg, c.value, current.value, term)
            if eq is None:
                continue
            if eq:
                if c.authority >= current.authority or self._finer(c, current):
                    current = c if not self._finer(current, c) else current
                disputed = [
                    x
                    for x in disputed
                    if same(self.reg, x.value, current.value, term) is False and (x.when or EPOCH) > (c.when or EPOCH)
                ]
            elif c.when == current.when and c.doc != current.doc and not c.old:
                if c.authority > current.authority:
                    disputed = [x for x in disputed if x is not current]
                    current = c
                elif c.authority == current.authority:
                    disputed.append(c)
            elif c.doc == current.doc and not (c.old or c.change) and c.when == current.when:
                if c.score > current.score + 0.15:
                    current = c
            elif overrides(c, current):
                history.append(current)
                current, disputed = c, []
            else:
                disputed.append(c)
        if current is not None and dated:
            current = self._best(dated, current, term)
        for c in loose:
            if current is None:
                current = c
            elif same(self.reg, c.value, current.value, term) is False:
                (history if current.change or current.old else disputed).append(
                    c
                )  # an undated row does not stand against a dated change
        for c in claims:
            if c.mode == HISTORIC:
                history.append(c)
        return Fact(e, attr, current, history, claims, disputed)

    def _best(self, dated: list[Claim], current: Claim, term: int | None) -> Claim:
        """Of the sources that give the value that holds now, the one to quote: the paper or message that set it, not the row that repeats it."""
        run: list[Claim] = []
        for c in dated:
            eq = same(self.reg, c.value, current.value, term)
            if eq:
                run.append(c)
            elif eq is False and run and overrides(c, run[-1]):
                run = []
        # a value that a later source of the run says it replaces ("up from 14k") is not the one to quote, close as it may be
        run = [
            c
            for c in run
            if not any(
                x is not c and (x.when or EPOCH) >= (c.when or EPOCH) and any(same(self.reg, c.value, o, term) for o in x.old)
                for x in run
            )
        ] or run
        fine = [c for c in run if not any(self._finer(o, c) for o in run)] or [current]
        fine = [c for c in fine if c.score >= 0.6 or c.attr in ("status", "signed")] or fine
        return max(
            fine,
            key=lambda c: (
                c.authority >= 4,
                bool(c.old) or c.change,
                c.authority,
                len(c.quote) > 12,
                -(c.when or EPOCH).toordinal(),
            ),
        )

    @staticmethod
    def _finer(a: Claim, b: Claim) -> bool:
        """``a`` says the same more exactly: a day against a month, a full amount against '48k'."""
        if isinstance(a.value, v.DateRange) and isinstance(b.value, v.DateRange):
            return (a.value.hi - a.value.lo) < (b.value.hi - b.value.lo)
        if isinstance(a.value, v.Money) and isinstance(b.value, v.Money):
            return (a.value.tol, a.value.period is None) < (b.value.tol, b.value.period is None)
        return False

    def term(self, e: str) -> int | None:
        """Length of the deal in months, from its term or its dates, for comparing a monthly with a total price."""
        if e in self.terms:
            return self.terms[e]
        self.terms[e] = None
        t = self.fact(e, "term").current
        if t is not None and isinstance(t.value, v.Duration):
            self.terms[e] = int((t.value.days / Decimal("30.44")).to_integral_value())
        else:
            a, b = self.fact(e, "start").current, self.fact(e, "end").current
            if a is not None and b is not None and isinstance(a.value, v.DateRange) and isinstance(b.value, v.DateRange):
                n = round(((b.value.hi - a.value.lo).days + 1) / 30.44)
                self.terms[e] = n if 0 < n < 240 else None
        return self.terms[e]

    # ── one page claim ──
    def judge(self, c: Claim) -> Verdict:
        if c.mode != ASSERTED:
            return Verdict(c, "not_checked", f"written as {c.mode}", [])
        if not c.scope:
            return Verdict(c, "not_checked", "the text does not say what it is about", [])
        if c.doc in self.truth_pages:
            return Verdict(c, "not_checked", "this page is marked as the source of truth", [])
        e = self.canon(c.scope[0])
        term = self.term(e) if isinstance(c.value, v.Money) else None
        if c.attr.startswith("other"):
            return self._judge_other(c, e, term)
        fact = self.fact(e, c.attr, c.quals)
        mine, side = self.relevant(e, c.attr)
        if c.attr == "contact" and fact.current is not None:
            got = self._judge_contact(c, fact)
            return self._seen(c, e) or got if got.verdict == "contradicted" else got
        cur = fact.current
        if cur is not None:
            eq = same(self.reg, c.value, cur.value, term)
            if eq:
                return Verdict(c, "supported", "matches the current value", [self.ev(cur, "current")], cur)
            if eq is None:
                return self._weak(c, e, term) or Verdict(
                    c,
                    "unsure",
                    "the source gives this on another basis (period or VAT), so the two cannot be compared",
                    [self.ev(cur, "current")],
                )
            later = [d for d in fact.disputed if same(self.reg, c.value, d.value, term)]
            if later:
                return Verdict(
                    c,
                    "unsure",
                    "the sources disagree and neither clearly replaces the other",
                    [self.ev(cur, "current"), *[self.ev(x, "other source") for x in later]],
                    cur,
                )
            if (
                c.attr == "status"
                and isinstance(c.value, v.Text)
                and isinstance(cur.value, v.Text)
                and STAGE.get(c.value.norm, 9) < STAGE.get(cur.value.norm, 0)
            ):
                return Verdict(c, "stale", "it has moved on since: an earlier stage", [self.ev(cur, "current")], cur)
            older = [h for h in fact.history if was(self.reg, c.value, h.value, term)]
            older += [
                x
                for x in fact.claims
                if x.mode == ASSERTED and x is not cur and x not in older and same(self.reg, c.value, x.value, term)
            ]
            for x in [cur, *fact.claims]:
                if x.mode == ASSERTED and any(was(self.reg, c.value, o, term) for o in x.old):
                    older.append(x)
            if older:
                return Verdict(
                    c,
                    "stale",
                    "an older source said so; a newer one changes it",
                    [self.ev(cur, "current"), *[self.ev(x, "earlier") for x in older[:2] if x is not cur]],
                    cur,
                )
            if any(same(self.reg, c.value, s.value, term) for s in side if s.mode == ASSERTED):
                s0 = next(s for s in side if s.mode == ASSERTED and same(self.reg, c.value, s.value, term))
                return Verdict(c, "weak", "matches a source about the same client", [self.ev(s0, "related")])
            offered = [x for x in mine if x.mode == PROPOSED and same(self.reg, c.value, x.value, term)]
            note = "only ever proposed, not agreed" if offered else "no source gives this value"
            return Verdict(
                c, "contradicted", note, [self.ev(cur, "current"), *[self.ev(x, "proposed") for x in offered[:1]]], cur
            )
        equal_side = [s for s in side if s.mode == ASSERTED and same(self.reg, c.value, s.value, term)]
        if equal_side:
            return Verdict(
                c, "supported", "matches a source about the same client", [self.ev(equal_side[0], "related")], equal_side[0]
            )
        if (w := self._weak(c, e, term) or self._seen(c, e)) is not None:
            return w
        asserted_side = [s for s in side if s.mode == ASSERTED]
        if asserted_side:
            vals = {s.scope[0] for s in asserted_side}
            if e.startswith("org:") and len(vals) >= 1 and c.attr not in ("status",):
                return Verdict(
                    c,
                    "unsure",
                    "the client has several deals and the text does not say which one",
                    [self.ev(s, "related") for s in asserted_side[:3]],
                )
        offered = [x for x in mine if x.mode == PROPOSED and same(self.reg, c.value, x.value, term)]
        note = "a source mentions it only as a proposal" if offered else "no source about this subject mentions it"
        return Verdict(c, "unsupported", note, [self.ev(x, "proposed") for x in offered[:2]])

    def _judge_contact(self, c: Claim, fact: Fact) -> Verdict:
        """A client may have several contacts; a page is wrong when its person was replaced or is nobody's contact."""
        gone = [x for x in fact.claims if x.mode != ASSERTED and x.mode != PROPOSED and same(self.reg, c.value, x.value)]
        agree = [x for x in fact.claims if x.mode == ASSERTED and same(self.reg, c.value, x.value)]
        cur = fact.current
        assert cur is not None
        last_gone = max((x.when or EPOCH for x in gone), default=None)
        last_agree = max((x.when or EPOCH for x in agree), default=None)
        replaced = [x for x in fact.claims if x.mode == ASSERTED and any(same(self.reg, c.value, o) for o in x.old)]
        if last_gone is not None and last_gone > (last_agree or EPOCH):
            after = [x for x in fact.claims if x.mode == ASSERTED and not same(self.reg, c.value, x.value)]
            now = max(after, key=lambda x: x.when or EPOCH, default=None)
            if now is not None and (now.when or EPOCH) >= last_gone:
                return Verdict(
                    c,
                    "stale",
                    "the contact has changed since",
                    [self.ev(now, "current"), *[self.ev(x, "earlier") for x in agree[:1]]],
                    now,
                )
        if same(self.reg, c.value, cur.value):
            return Verdict(c, "supported", "matches the current value", [self.ev(cur, "current")], cur)
        if agree and (last_gone is None or (last_agree or EPOCH) > last_gone) and not replaced:
            newer = [
                x
                for x in fact.claims
                if x.mode == ASSERTED
                and x.change
                and (x.when or EPOCH) > (last_agree or EPOCH)
                and not same(self.reg, c.value, x.value)
            ]
            dated_crm = cur.authority == 3 and (cur.when or EPOCH) > (last_agree or EPOCH) and agree[0].authority <= 3
            if not newer and not dated_crm:
                return Verdict(c, "supported", "named as a contact by a source", [self.ev(agree[-1], "current")], agree[-1])
        if agree or gone or replaced:
            return Verdict(
                c,
                "stale",
                "the contact has changed since",
                [self.ev(cur, "current"), *[self.ev(x, "earlier") for x in (agree or gone or replaced)[:1] if x is not cur]],
                cur,
            )
        return Verdict(c, "contradicted", "the sources name somebody else", [self.ev(cur, "current")], cur)

    def _family(self, e: str) -> list[Claim]:
        out = list(self.src.get(e, []))
        fam = self.reg.family(e)
        for x in {fam, *(self.reg.deals_of(fam) if fam.startswith("org:") else [])} - {e}:
            out += self.src.get(x, [])
        return out

    def _weak(self, c: Claim, e: str, term: int | None) -> Verdict | None:
        """The same value next to the same subject, where the words around it did not name the attribute clearly."""
        for x in self._family(e):
            if x.mode not in (ASSERTED, HISTORIC) or x.value.kind != c.value.kind or not same(self.reg, c.value, x.value, term):
                continue
            unclear = x.attr.startswith("other") or c.attr.startswith("other") or x.score < 0.5
            kin = {x.attr, c.attr} in (
                {"value", "rate"},
                {"value", "budget"},
                {"start", "signed"},
                {"end", "renewal"},
                {"delivery", "end"},
                {"end", "notice_by"},
                {"renewal", "notice_by"},
                {"owner", "producer"},
                {"delivery", "launch"},
            )
            if x.attr == c.attr and lx.clash(x.quals, c.quals):
                continue
            if (unclear and x.mode == ASSERTED) or (
                kin and c.attr in ("rate", "value", "budget", "signed", "renewal", "notice_by")
            ):
                return Verdict(c, "weak", "a source about the same subject gives this value", [self.ev(x, "related")])
        if isinstance(c.value, v.Count):  # "14 race reports" where the contract says "fourteen races"
            words = {stem(w) for w in re.findall(r"[a-z]{4,}", c.shown.lower())}
            for x in self._family(e):
                if (
                    x.mode == ASSERTED
                    and isinstance(x.value, v.Count)
                    and x.value.n == c.value.n
                    and words & {stem(w) for w in re.findall(r"[a-z]{4,}", x.shown.lower())}
                ):
                    return Verdict(c, "weak", "a source gives the same number of nearly the same thing", [self.ev(x, "related")])
        if isinstance(c.value, v.Money):  # a price per episode times the number of episodes
            rates = [x for x in self._family(e) if x.attr == "rate" and x.mode == ASSERTED and isinstance(x.value, v.Money)]
            counts = [
                x for x in self._family(e) if x.attr.startswith("count:") and x.mode == ASSERTED and isinstance(x.value, v.Count)
            ]
            for r in rates:
                for n in counts:
                    assert isinstance(r.value, v.Money) and isinstance(n.value, v.Count)
                    if (
                        r.value.period == n.attr[6:]
                        and abs(r.value.amount * n.value.n - c.value.amount) <= c.value.tol + r.value.tol * n.value.n
                    ):
                        return Verdict(c, "weak", f"{n.shown} at {r.shown} each", [self.ev(r, "related"), self.ev(n, "related")])
        return None

    def _seen(self, c: Claim, e: str) -> Verdict | None:
        """Somebody the page calls a contact (or an owner) writes or signs for that client, although no text says the word."""
        if c.attr not in ("contact", "owner") or not isinstance(c.value, v.Text):
            return None
        fam = self.reg.family(e)
        name = _person_name(self.reg, c.value)
        person = self.reg.entities.get(c.value.norm)
        if c.attr == "contact" and person is not None and person.org and self.reg.rep(person.org) == fam:
            ev = (
                Evidence(person.origins[0][0], person.origins[0][1], person.name, person.name, None, "crm", "related")
                if person.origins
                else None
            )
            return Verdict(c, "weak", "works for the client", [ev] if ev else [])
        for d in sorted(self.docs.values(), key=lambda x: x.path):
            about = self.reg.doc_entity.get(d.path)
            if (
                d.role != "source"
                or about is None
                or self.reg.family(about) != fam
                or d.kind not in ("contract", "amendment", "email")
            ):
                continue
            if (
                d.kind == "email"
                and c.attr == "contact"
                and any(same_name(name, n) and a.split("@")[1] != self.reg.domain for n, a in d.people if n)
            ):
                return Verdict(
                    c, "weak", "writes for the client", [Evidence(d.path, 1, d.line_text(1), name, d.when, d.kind, "related")]
                )
            if (
                d.kind == "email"
                and c.attr == "owner"
                and person is not None
                and person.staff
                and any(same_name(name, n) for n, _ in d.people[:2] if n)
            ):
                return Verdict(
                    c, "weak", "writes to the client", [Evidence(d.path, 1, d.line_text(1), name, d.when, d.kind, "related")]
                )
            if d.kind != "email":
                for s in d.statements:
                    if name in s.text and (c.attr == "contact") != bool(person is not None and person.staff):
                        return Verdict(
                            c,
                            "weak",
                            "named in the contract",
                            [Evidence(d.path, s.line, s.text, name, d.when, d.kind, "related")],
                        )
        return None

    def _judge_other(self, c: Claim, e: str, term: int | None) -> Verdict:
        if (w := self._weak(c, e, term)) is not None:
            return w
        keys = {k for k in c.attr[6:].split("+") if k}
        best: Claim | None = None
        for x in self._family(e):
            if (
                x.mode == ASSERTED
                and x.attr.startswith("other")
                and x.value.kind == c.value.kind
                and not lx.clash(x.quals, c.quals)
            ):
                shared = keys & {k for k in x.attr[6:].split("+") if k}
                enough = len(shared) >= 2 or (shared and len(keys) <= 2)
                if enough and (best is None or (x.when or EPOCH) >= (best.when or EPOCH)):
                    best = x
        if best is not None and same(self.reg, c.value, best.value, term) is False:
            return Verdict(c, "contradicted", "a source gives another value for the same thing", [self.ev(best, "current")], best)
        if c.score <= 0.3 and c.value.kind in ("date", "duration", "percent"):
            return Verdict(c, "not_checked", "the text does not say clearly what this value is", [])
        return Verdict(c, "unsupported", "no source about this subject mentions it", [])

    def ev(self, c: Claim, relation: str) -> Evidence:
        d = self.docs[c.doc]
        return Evidence(c.doc, c.line, c.quote, c.shown, c.when, d.kind, relation, c.start, c.end, c.value.shown())

    # ── all pages ──
    def run(self) -> tuple[list[Verdict], list[Finding], list[Question]]:
        verdicts: list[Verdict] = []
        for d in sorted(self.pages, key=lambda x: x.path):
            for c in self.claims[d.path]:
                verdicts.append(self.judge(c))
        findings: list[Finding] = []
        questions: list[Question] = []
        taken: set[int] = set()
        for f, ids in self._disagreements(verdicts):
            findings.append(f)
            taken |= ids
        for vd in verdicts:
            if id(vd) in taken:
                continue
            vd = self._doubt(vd)
            if vd.verdict in ("contradicted", "stale"):
                findings.append(self._finding(vd))
            elif vd.verdict in ("unsure", "unsupported"):  # rules that find no source may only have failed to understand it
                c = vd.claim
                questions.append(
                    Question(
                        c.doc,
                        c.line,
                        c.scope[0],
                        c.attr,
                        c.shown,
                        c.quote,
                        vd.note,
                        vd.evidence,
                        self._access([c.doc, *[x.doc for x in vd.evidence]]),
                        c,
                        "no_source" if vd.verdict == "unsupported" else "disputed" if vd.correct is not None else "unclear",
                    )
                )
        questions = self._once(questions)
        findings += self._missing(questions) + self._duplicates() + self._orphans()
        findings = self._merge(findings)
        findings.sort(key=lambda f: (-f.severity, -f.confidence, f.page, f.line, f.start))
        return verdicts, findings, questions

    def _once(self, questions: list[Question]) -> list[Question]:
        """The same value asked about twice on a page (front matter and body) is one question."""
        out: dict[tuple[str, ...], Question] = {}
        for q in questions:
            norm = (
                q.claim.value.norm
                if q.claim is not None and isinstance(q.claim.value, v.Text)
                else q.claim.value.shown()
                if q.claim is not None
                else q.shown
            )
            out.setdefault(
                (q.page, self.canon(q.entity) if q.entity in self.reg.entities else q.entity, q.attr, norm, q.topic), q
            )
        return list(out.values())

    @staticmethod
    def _doubt(vd: Verdict) -> Verdict:
        """The text does not say clearly what the value is: ask, do not accuse."""
        c, cur = vd.claim, vd.correct
        unclear = c.attr.startswith("other") or (not c.labelled and c.score < 0.45)
        if vd.verdict == "unsupported" and unclear:
            vd.verdict, vd.note = "unsure", "no source gives this value, and the text does not say clearly what it is"
        elif (
            vd.verdict in ("contradicted", "stale")
            and cur is not None
            and not c.labelled
            and min(c.score, cur.score) < 0.4
            and cur.attr != "status"
            and cur.attr != "signed"
        ):
            vd.verdict, vd.note = (
                "unsure",
                "a source gives another value, but one of the two texts does not say clearly what its value is",
            )
        return vd

    def _access(self, paths: list[str]) -> str:
        levels = [self.docs[p].access for p in paths if p in self.docs]
        return max(levels, key=RANK.__getitem__, default="internal")

    def name(self, eid: str) -> str:
        e = self.reg.entities.get(eid)
        return e.name if e is not None else eid.split(":", 1)[-1]

    def _finding(self, vd: Verdict) -> Finding:
        c = vd.claim
        who, what = self.name(c.scope[0]), lx.name_of(c.attr)
        if vd.correct is not None and vd.verdict in ("contradicted", "stale"):
            cur = vd.correct
            title = f"{who}: {what} is {told(cur)}, the page says {' '.join(c.shown.split())[:70]}"
            detail = self._story(vd)
            conf = 0.95 if cur.authority >= 3 and c.score >= 0.7 else 0.8 if c.score >= 0.6 else 0.6
            return Finding(
                vd.verdict,
                c.doc,
                c.line,
                c.start,
                c.end,
                c.scope[0],
                c.attr,
                c.shown,
                c.quote,
                title,
                detail,
                vd.evidence,
                confidence=conf,
                access=self._access([c.doc, *[x.doc for x in vd.evidence]]),
                correct=cur.value,
                correct_shown=cur.shown,
                claim=c,
                other=cur,
            )
        raise ValueError(vd.verdict)  # the rules accuse only with a source in hand

    def _story(self, vd: Verdict) -> str:
        """One sentence a person can check: which source, of which day."""

        def src(c: Claim) -> str:
            kind = {
                "contract": "the contract",
                "amendment": "the amendment",
                "email": "the e-mail",
                "crm": "the CRM row",
                "meeting": "the minutes",
                "note": "the note",
                "page": "the page",
                "sheet": "the sheet",
            }[self.docs[c.doc].kind]
            return f"{kind} of {c.when.day} {c.when:%B %Y}" if c.when else kind

        cur = vd.correct
        assert cur is not None
        older = [e for e in vd.evidence if e.relation == "earlier" and e.when]
        if vd.verdict == "stale" and older and cur.when and older[0].when and older[0].when < cur.when:
            return f"It was right until {src(cur)} changed it."
        if vd.verdict == "stale":
            return f"{src(cur)[0].upper()}{src(cur)[1:]} {'change' if self.docs[cur.doc].kind == 'meeting' else 'changes'} it."
        extra = " The page's value was only an offer." if "proposed" in vd.note else ""
        return f"{src(cur)[0].upper()}{src(cur)[1:]} {'give' if self.docs[cur.doc].kind == 'meeting' else 'gives'} {told(cur)}; no source gives the page's value.{extra}"

    def _merge(self, findings: list[Finding]) -> list[Finding]:
        """The same wrong value repeated on a page (front matter and body) is one finding with more places."""
        out: dict[tuple[str, ...], Finding] = {}
        for f in findings:
            norm = (
                f.claim.value.shown()
                if f.claim is not None and not isinstance(f.claim.value, v.Text)
                else f.claim.value.norm
                if f.claim is not None and isinstance(f.claim.value, v.Text)
                else f.shown
            )
            k = (f.cls, f.page, self.canon(f.entity) if f.entity in self.reg.entities else f.entity, f.attr, norm, *f.related)
            if k in out:
                first = out[k]
                first.evidence.append(Evidence(f.page, f.line, f.quote, f.shown, None, "page", "also here", f.start, f.end))
            else:
                out[k] = f
        return list(out.values())

    def _disagreements(self, verdicts: list[Verdict]) -> list[tuple[Finding, set[int]]]:
        by: dict[tuple[str, str], list[Verdict]] = defaultdict(list)
        for vd in verdicts:
            c = vd.claim
            if c.mode == ASSERTED and c.scope and not c.attr.startswith("other") and c.doc not in self.truth_pages:
                by[self.canon(c.scope[0]), c.attr].append(vd)
        out: list[tuple[Finding, set[int]]] = []
        for (e, attr), vds in sorted(by.items()):
            open_ = [x for x in vds if x.verdict in ("unsupported", "unsure")]
            done: set[int] = set()
            term = self.term(e) if attr in ("value", "budget") else None
            for i, x in enumerate(open_):
                for y in open_[i + 1 :]:
                    a, b = x.claim, y.claim
                    if a.doc == b.doc or (id(x) in done and id(y) in done) or lx.clash(a.quals, b.quals):
                        continue
                    if same(self.reg, a.value, b.value, term) is not False:
                        continue
                    if attr == "contact" and not (a.labelled and b.labelled):
                        continue
                    old, new = (
                        (a, b) if (self.docs[a.doc].when or EPOCH, a.doc) <= (self.docs[b.doc].when or EPOCH, b.doc) else (b, a)
                    )
                    title = f"{self.name(e)}: {lx.name_of(attr)} is {old.shown} on one page and {new.shown} on another"
                    f = Finding("pages_disagree", old.doc, old.line, old.start, old.end, a.scope[0], attr, old.shown, old.quote, title,
                                "No source settles it, so a person has to.", [Evidence(new.doc, new.line, new.quote, new.shown, self.docs[new.doc].when, "page", "other page", new.start, new.end)],
                                [new.doc], 0.85, self._access([a.doc, b.doc]), None, "", old, new)  # fmt: skip
                    out.append((f, {id(x), id(y)}))
                    done |= {id(x), id(y)}
        return out

    # ── page-level checks ──
    def _hint(self, d: Doc, attr: str) -> Statement | None:
        """A sentence that may state the missing field in words the reader did not understand: then it is a question, not a finding."""
        mine = self.claims[d.path]
        taken = {(c.line, c.shown) for c in mine if not c.attr.startswith("other")}
        for c in mine:
            if attr == "value" and c.value.kind == "money" and c.attr.startswith("other"):
                return next((s for s in d.statements if s.line == c.line), None)
        for s in d.statements:
            if s.front or s.heading or (s.label and lx.SKIP_LABELS.match(s.label)):
                continue
            if attr in ("start", "end"):
                for m in v.find_dates(s.text, d.when or EPOCH):
                    if not any(
                        line == s.line and shown in s.text and s.text[m.start : m.end] in shown for line, shown in taken
                    ) and not re.search(r"updat|review|written|edited", s.text, re.I):
                        return s
            elif attr in ("owner", "contact"):
                for r in self.reg.mentions(s.text):
                    if r.kind == "person" and not any(c.line == s.line and c.value.kind in ("person", "role") for c in mine):
                        staff = any(self.reg.entities[x].staff for x in r.ids)
                        if staff == (attr == "owner"):
                            return s
            elif (
                attr == "status"
                and re.search(
                    r"\b(?:active|on hold|paused|running|on air|in production|cancelled|terminated|signed|negotiat\w+|alive|finished|ongoing)\b",
                    s.text,
                    re.I,
                )
                and not any(c.line == s.line and c.attr == "signed" for c in mine)
            ):
                return s
        return None

    def _missing(self, maybe: list[Question]) -> list[Finding]:
        out = []
        for d in sorted(self.pages, key=lambda x: x.path):
            kind = page_kind(d)
            type_ = d.meta.get("type", "").strip().lower()
            need = self.required.get(type_) or self.required.get(kind) or []
            if not need or "duplicate_of" in d.meta or d.path in self.truth_pages:
                continue
            eid = self.reg.page_entity.get(d.path, "")
            have = {
                c.attr
                for c in self.claims[d.path]
                if c.mode == ASSERTED
                and (
                    not c.scope
                    or not eid
                    or self.canon(c.scope[0]) == self.canon(eid)
                    or self.reg.family(c.scope[0]) == self.reg.family(eid)
                )
            }
            for s in d.statements:
                lab = lx.label_attr(s.label) if s.label else None
                if lab is None and not s.label and (m := re.match(r"\s*([A-Za-z][\w /&.'’-]{1,38}?)\s*[:=]\s*(\S.*)$", s.text)):
                    lab, text = lx.label_attr(m.group(1)), m.group(2)
                else:
                    text = s.text
                if lab and not _PLACEHOLDER.fullmatch(text.strip()):
                    have.add(lab)
                if _OPEN_END.search(s.text):
                    have.add("end")
            if "rate" in have or any(
                c.attr == "budget" and self.judge(c).verdict in ("weak", "supported") for c in self.claims[d.path]
            ):
                have.add("value")
            if "renewal" in have and "end" not in have and _OPEN_END.search(d.raw):
                have.add("end")
            for attr in need:
                if attr in have:
                    continue
                fact = self.fact(eid, attr) if eid else None
                cur = fact.current if fact is not None and not fact.disputed else None
                if (hint := self._hint(d, attr)) is not None:
                    maybe.append(
                        Question(
                            d.path,
                            hint.line,
                            eid,
                            attr,
                            "",
                            hint.text,
                            f"the page may give the {lx.name_of(attr)} here, but the text is not clear",
                            [self.ev(cur, "current")] if cur else [],
                            d.access,
                        )
                    )
                    continue
                ev = [self.ev(cur, "current")] if cur is not None else []
                where = (
                    f"A source gives it: {cur.shown}." if cur is not None else "No source gives it either: ask the page's owner."
                )
                out.append(
                    Finding(
                        "missing_field",
                        d.path,
                        1,
                        0,
                        0,
                        eid,
                        attr,
                        "",
                        "",
                        f"{self.name(eid) if eid else d.title}: the page has no {lx.name_of(attr)}",
                        where,
                        ev,
                        confidence=0.9,
                        access=self._access([d.path, *[x.doc for x in ev]]),
                        correct=cur.value if cur else None,
                        correct_shown=cur.shown if cur else "",
                        other=cur,
                    )
                )
        return out

    def _duplicates(self) -> list[Finding]:
        out: list[Finding] = []
        seen: set[frozenset[str]] = set()

        def place(e: Entity) -> tuple[str, int] | None:
            return (e.pages[0], 1) if e.pages else next(((p, n) for p, n in e.origins if self.docs[p].role == "source"), None)

        def emit(keep: tuple[str, int], other: tuple[str, int], a: str, b: str, eid: str, why: str, conf: float) -> None:
            pair = frozenset({keep[0], other[0], f"{keep[1]}|{other[1]}"})
            if pair in seen or keep == other or any("duplicate_of" in self.docs[p].meta for p in (keep[0], other[0])):
                return
            seen.add(pair)
            ev = Evidence(
                keep[0],
                keep[1],
                self.docs[keep[0]].line_text(keep[1]) if keep[1] > 1 else self.docs[keep[0]].title,
                a,
                None,
                self.docs[keep[0]].kind,
                "same thing",
            )
            title = f"“{a}” and “{b}” look like the same {({'org': 'organisation', 'deal': 'deal', 'person': 'person'}).get(eid.split(':')[0], 'entry')}"
            out.append(Finding("duplicate_entity", other[0], other[1], 0, 0, eid, "", b, self.docs[other[0]].line_text(other[1]) if other[1] > 1 else self.docs[other[0]].title,
                               title, f"{why[0].upper()}{why[1:]}.", [ev], [keep[0]], conf, self._access([keep[0], other[0]])))  # fmt: skip

        for e in sorted(self.reg.entities.values(), key=lambda x: x.id):
            if e.kind in ("org", "deal", "person") and len(e.pages) > 1:
                for p in e.pages[1:]:
                    emit(
                        (e.pages[0], 1),
                        (p, 1),
                        self.docs[e.pages[0]].title,
                        self.docs[p].title,
                        e.id,
                        "both pages are about the same name",
                        0.95,
                    )
        for a, b, score, why in self.reg.duplicates:
            x, y = self.reg.entities[a], self.reg.entities[b]
            if bool(x.pages) != bool(y.pages):
                continue  # a page and a CRM spelling: one thing, two spellings, nothing to merge on the pages
            px, py = place(x), place(y)
            if px and py:
                emit(px, py, x.name, y.name, b, why, score)
        return out

    def _orphans(self) -> list[Finding]:
        by_slug: dict[str, str] = {}
        names: dict[str, str] = {}
        for d in self.pages:
            slug = re.sub(r"\.(?:md|markdown|html?|csv)$", "", d.path.lower())
            by_slug[slug] = d.path
            names.setdefault(slug.rsplit("/", 1)[-1], d.path)
            for n in [d.title, d.meta.get("name", ""), *d.list_meta("aliases")]:
                if n:
                    names.setdefault(" ".join(tokens(n)), d.path)
                    names.setdefault(" ".join(core(n)), d.path)
        roots = [
            d.path
            for d in self.pages
            if d.path.lower().rsplit("/", 1)[-1].rsplit(".", 1)[0] in ("index", "readme", "home")
            or d.meta.get("root", "").lower() in ("true", "yes")
        ]
        edges: dict[str, set[str]] = defaultdict(set)
        for d in self.pages:
            for ln in d.links:
                t = link_target(d.path, ln.target)
                hit = (
                    by_slug.get(t)
                    or by_slug.get(_strip_root(t))
                    or names.get(t.rsplit("/", 1)[-1])
                    or names.get(" ".join(tokens(ln.target)))
                )
                if hit is None and not re.match(r"https?:", ln.target):
                    hit = names.get(" ".join(tokens(ln.text)))
                if hit and hit != d.path:
                    edges[d.path].add(hit)
            if d.meta.get("duplicate_of"):
                t = link_target(d.path, d.meta["duplicate_of"])
                if (hit := by_slug.get(t) or names.get(t.rsplit("/", 1)[-1])) is not None:
                    edges[hit].add(d.path)
        seen = set(roots)
        todo = list(roots)
        while todo:
            for nxt in edges.get(todo.pop(), ()):
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        linked = {b for bs in edges.values() for b in bs}
        out = []
        for d in sorted(self.pages, key=lambda x: x.path):
            if d.path in seen or (not roots and d.path in linked):
                continue
            why = "Only pages that are themselves unreachable link to it." if d.path in linked else "No page links to it."
            out.append(
                Finding(
                    "orphan",
                    d.path,
                    1,
                    0,
                    0,
                    self.reg.page_entity.get(d.path, ""),
                    "",
                    d.title,
                    d.title,
                    f"“{d.title}” cannot be reached from the index",
                    why,
                    [],
                    roots[:1],
                    0.95,
                    d.access,
                )
            )
        return out


def _strip_root(slug: str) -> str:
    return re.sub(r"^(?:\./)?(?:pages/)?", "pages/", slug)


_PLACEHOLDER = re.compile(
    r"(?:tb[cda]|\?+|-+|–|—|n/?a|none yet|unknown|todo|to do|to be (?:confirmed|added|filled in|completed)|xxx+|\.\.\.|)[.!]?",
    re.I,
)
_OPEN_END = re.compile(
    r"\b(?:open[- ]ended|rolling (?:contract|agreement|basis|monthly)|no (?:fixed )?end date|until (?:further notice|terminated|cancelled)|evergreen|indefinite(?:ly)?)\b",
    re.I,
)


def run(docs: dict[str, Doc], reg: Registry, claims: dict[str, list[Claim]], required: dict[str, list[str]] | None = None, as_of: date | None = None) -> tuple[list[Verdict], list[Finding], list[Question], dict[tuple[str, str], Fact]]:  # fmt: skip
    ch = Checker(docs, reg, claims, {**REQUIRED, **(required or {})}, as_of)
    verdicts, findings, questions = ch.run()
    for e, cs in list(ch.src.items()):
        for attr in sorted({c.attr for c in cs if not c.attr.startswith("other")}):
            ch.fact(e, attr)
    return verdicts, findings, questions, ch.facts


def stems_of(text: str) -> set[str]:
    return {stem(w) for w in re.findall(r"[A-Za-z]{3,}", text)}
