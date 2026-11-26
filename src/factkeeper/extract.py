# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Claims: who or what, which attribute, which value, as of when, how sure the writer is, and the exact span.

For every statement the reader finds typed values, decides which attribute each belongs to from the words
around it (or from the field or table header it stands under), and which entity it is about (named in the
sentence, in the table row, earlier in the same paragraph, in the heading, or the whole document).
Offers, questions and refusals are kept apart from agreed facts; "from A to B" yields the new value and the old one.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from datetime import date
from itertools import pairwise

from factkeeper import lexicon as lx
from factkeeper import modality
from factkeeper import values as v
from factkeeper.documents import Doc, Statement
from factkeeper.entities import WHAT, Ref, Registry, core, is_team, rows_of, tokens

ASSERTED, PROPOSED, HISTORIC, NEGATED = "asserted", "proposed", "historic", "negated"
AUTHORITY = {"contract": 4, "amendment": 4, "crm": 3, "email": 2, "meeting": 2, "note": 1, "page": 0, "sheet": 0}
EPOCH = date(2026, 1, 1)


@dataclass
class Claim:
    doc: str
    line: int
    start: int  # raw offsets of the value
    end: int
    attr: str
    value: v.Value
    scope: tuple[str, ...]  # candidate entities, most likely first; empty when the text does not say
    how: str  # named, row, block, heading, document, none
    mode: str = ASSERTED
    when: date | None = None
    authority: int = 0
    change: bool = False
    agreed: bool = False
    score: float = 1.0  # how clearly the words around it name the attribute
    quals: frozenset[str] = frozenset()
    quote: str = ""
    shown: str = ""  # the value as written
    quoted: bool = False
    block: int = 0
    labelled: bool = False
    old: list[v.Value] = field(default_factory=list)
    undated: bool = False  # a CRM row without its own date

    @property
    def id(self) -> str:
        return f"{self.doc}#{self.start}-{self.end}:{self.attr}"


# ── clauses ────────────────────────────────────────────────────────────────────────────────────

_CLAUSE = re.compile(
    r"\s*;\s*|\s+[–—]\s+|,\s+(?:but|while|whereas|although|though|however|and (?=(?:we|they|the|it|he|she|our|their|this|that|[A-Z])\b)|with (?=(?:the|a|an|[A-Z\d€$£])))|\s+(?:but|whereas|although)\s+|\.\s+|\)\s+(?=[A-Z])|:\s+(?=\S+ \S+ \S+ \S+)"
)


def clauses(text: str) -> list[tuple[int, int]]:
    out, at = [], 0
    for m in _CLAUSE.finditer(text):
        if m.start() > at:
            out.append((at, m.start()))
        at = m.end()
    if at < len(text):
        out.append((at, len(text)))
    return out or [(0, len(text))]


def clause_at(cl: list[tuple[int, int]], pos: int) -> tuple[int, int]:
    i = bisect_right([c[0] for c in cl], pos) - 1
    return cl[max(0, i)]


# ── attributes from prose ──────────────────────────────────────────────────────────────────────

_CUES = {"money": lx.MONEY, "percent": lx.PERCENT, "date": lx.DATE, "duration": lx.DURATION, "person": lx.PERSON}
WINDOW = 320  # how far from a value its words can be
MAX_VALUES = 40  # a statement with more values is a wall of numbers, not a sentence
_WORDISH = re.compile(r"[A-Za-z][A-Za-z'’-]{2,}")
_STOP = {
    "the", "and", "for", "with", "from", "that", "this", "will", "have", "has", "had", "are", "was", "were", "our", "their", "them", "they",
    "about", "into", "over", "under", "which", "also", "just", "only", "then", "than", "been", "being", "its", "his", "her", "you", "your",
    "per", "all", "any", "each", "now", "new", "still", "would", "should", "could", "can", "may", "not", "but", "out", "off", "one", "two",
    "plus", "both", "more", "some", "said", "says", "agreed", "confirmed", "comes", "goes", "make", "made", "get", "got", "keep", "kept",
}  # fmt: skip


def stem(w: str) -> str:
    w = w.lower().strip("'’")
    for suf in ("ations", "ation", "ingly", "ments", "ment", "ings", "ing", "ies", "ers", "ed", "es", "s", "y", "er", "e"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)]
    return w


def stems(text: str) -> set[str]:
    return {stem(w) for w in _WORDISH.findall(text) if w.lower() not in _STOP}


def _other(text: str, a: int, b: int, c0: int, c1: int) -> str:
    """A key made of the nearest content words, for a value whose attribute the lexicon does not know."""
    before = [w for w in _WORDISH.findall(text[c0:a]) if w.lower() not in _STOP][-3:]
    after = [w for w in _WORDISH.findall(text[b:c1]) if w.lower() not in _STOP][:2]
    return "other:" + "+".join(sorted({stem(w) for w in before + after}))


def attribute(
    text: str,
    start: int,
    end: int,
    all_m: list[tuple[int, int, str]],
    cl: tuple[int, int],
    kind: str,
    names: list[tuple[int, int]] | None = None,
) -> tuple[str, float]:
    """Best attribute for the value at [start, end) by the words around it, and how clear that is (0..1.3).
    ``names``: spans of entity names; a long name between the cue and the value does not weaken the cue."""

    def gap(a: int, b: int) -> int:
        return b - a - sum(min(b, y) - max(a, x) for x, y in names or () if x < b and a < y)

    c0, c1 = max(cl[0], start - WINDOW), min(cl[1], end + WINDOW)
    scores: dict[str, float] = {}
    bare: dict[str, bool] = {}
    crossed: dict[str, int] = {}
    before, after = text[c0:start], text[end:c1]
    for cue in _CUES.get(kind, []):
        s = 0.0
        if cue.before is not None:
            for hit in cue.before.finditer(before):
                dist = gap(c0 + hit.end(), start)
                crossing = sum(1 for a, b, k in all_m if k == kind and c0 + hit.end() <= a and b <= start)
                got = cue.weight - 0.011 * dist - 0.22 * crossing
                if cue.weight <= 0.5 and dist > 2:
                    got = 0
                if kind == "person" and re.search(r"\band\b", before[hit.end() :]):
                    got -= 0.25
                if got > s:
                    s = got
                    if got > scores.get(cue.attr, 0.0):
                        bare[cue.attr] = bool(_BARE.fullmatch(hit.group(0)))
                        crossed[cue.attr] = crossing
        if cue.after is not None and (hit2 := cue.after.search(after)):
            crossing = sum(1 for a, b, k in all_m if k == kind and end <= a and b <= end + hit2.start())
            if kind == "money" and re.search(r"[,;(]", after[: hit2.start()]):
                crossing += 1  # "88,000 euros all in, a third of it up front"
            s2 = cue.weight - 0.06 - 0.014 * gap(end, end + hit2.start()) - 0.3 * crossing
            if s2 > s:
                s = s2
                if s2 > scores.get(cue.attr, 0.0):
                    bare[cue.attr] = False
        scores[cue.attr] = max(s, scores.get(cue.attr, 0.0))
    if not scores:
        return "", 0.0
    best = max(scores, key=lambda a: scores[a])
    if bare.get(best):  # "the option to renew has to be declared until 15 November": the noun names the date, not "until"
        noun = [
            a
            for a in ("renewal", "notice_by", "delivery", "launch", "signed", "payment_due")
            if scores.get(a, 0.0) >= 0.4 and not crossed.get(a)
        ]
        if noun:
            best = max(noun, key=lambda a: scores[a])
    return (best, round(scores[best], 3)) if scores[best] >= 0.3 else ("", 0.0)


_BARE = re.compile(r"from|since|until|till|til|through(?: to)?|thru|up to|up until|as (?:of|from)", re.I)


# ── entities of a statement ────────────────────────────────────────────────────────────────────

_CONTEXT_LABEL = re.compile(r"^(?:deal|project|engagement|opportunity|production|show)(?:\s*(?:name|title|id))?$", re.I)
_ORG_LABEL = re.compile(r"^(?:client|account|company|customer|partner|organi[sz]ation)(?:\s*name)?$", re.I)
_DEC_LABEL = re.compile(r"decision|what (?:we|was) decided|resolution|outcome", re.I)
_ROW_DATE = re.compile(
    r"updated(?: at| on)?|last (?:updated|modified|touched|activity|edited|change)|modified(?: at| on)?|as of|changed|date", re.I
)

LABELLED = lx.LABEL_KIND
WHOLE_PERIODS = {None, "year", "quarter", "month", "week", "season", "total"}  # anything else is a price for one piece
CONDITIONAL = {"kill_fee", "penalty", "bonus", "notice"}
_KV_DASH = re.compile(r"^\s*(?P<l>[A-Za-z][\w /&.'’]{1,28}?)\s+[–—-]\s+(?P<v>\S.*)$")
_NAMED_KV = re.compile(r"^\s*(?P<l>[A-Za-z][\w /&.'’(),-]{1,70}?)\s*(?::|=|→|->)\s*(?P<v>\S.*)$")


class Reader:
    """Reads one document's claims with the registry as it stands."""

    def __init__(self, reg: Registry, doc: Doc, day_first: bool = True) -> None:
        self.reg, self.doc, self.day_first = reg, doc, day_first
        self.refs = [reg.mentions(s.text) for s in doc.statements]
        self.heads: dict[tuple[str, ...], tuple[str, ...]] = {}
        self.base = reg.doc_entity.get(doc.path)
        if self.base:
            self.base = reg.rep(self.base)
        self.rows: dict[int, tuple[str, ...]] = {}
        self.row_when: dict[int, date] = {}
        self._later: list[tuple[int, str]] | None = None
        self._fixes = False
        self.basis = {
            s.row: s.text
            for s in doc.statements
            if s.row >= 0 and re.fullmatch(r"basis|per|billing|billed|unit|frequency", s.label.strip(), re.I)
        }
        self._rows()
        head = (
            doc.title + " " + doc.meta.get("status", "") + " " + (doc.raw[:200] if doc.kind in ("contract", "amendment") else "")
        )
        self.draft = doc.kind in ("contract", "amendment", "note") and bool(
            re.search(r"\bdraft\b|for discussion (?:only|purposes)|not executed|unsigned version", head, re.I)
        )
        if doc.role == "source" and doc.kind in ("meeting", "note") and modality.void(doc.title, doc.raw[:200]):
            self.draft = True

    # ── scope ──
    def _ids(self, refs: list[Ref], kinds: tuple[str, ...]) -> list[str]:
        out: list[str] = []
        for r in refs:
            if r.kind not in kinds:
                continue
            ids = {self.reg.rep(i) for i in r.ids}
            if len(ids) > 1 and r.kind == "deal":  # "the docuseries": the client named nearby decides
                fams = {self.reg.family(i) for x in refs for i in x.ids if x.kind == "org"}
                fams |= {self.reg.family(self.base)} if self.base else set()
                ids = {i for i in ids if self.reg.family(i) in fams} or ids
            if len(ids) == 1:
                out.append(ids.pop())
        return out

    def _rows(self) -> None:
        for row in rows_of(self.doc):
            if len(row) == 1:
                continue  # a field, not a record: the heading or the page says what it is about
            by = {s.label.strip().lower(): s for s in row}
            chosen: list[str] = []
            for rx, kinds in ((_CONTEXT_LABEL, ("deal",)), (_ORG_LABEL, ("org", "deal"))):
                for lab, s in by.items():
                    if rx.match(lab):
                        chosen += self._ids(self.reg.mentions(s.text), kinds)
            dec = next((s for s in row if _DEC_LABEL.fullmatch(s.label.strip()) or WHAT.match(s.label.strip())), None)
            if dec is not None and (e := self.reg.find("decision", dec.text)) is not None:
                chosen = [e.id]
            if not chosen:
                for s in row[:2]:
                    chosen += self._ids(self.reg.mentions(s.text), ("deal", "org", "person"))[:1]
                    if chosen:
                        break
            if not chosen and self.doc.kind == "crm":
                for s in row:
                    chosen += self._ids(self.reg.mentions(s.text), ("deal", "org"))[:1]
            if chosen:
                deal = [c for c in chosen if c.startswith("deal:")]
                self.rows[row[0].row] = tuple(dict.fromkeys(deal + chosen))
            for s in row:
                if _ROW_DATE.fullmatch(s.label.strip()):
                    got = v.find_dates(s.text, self.doc.when or EPOCH, self.day_first)
                    if got and isinstance(got[0].value, v.DateRange):
                        self.row_when[s.row] = got[0].value.lo

    def _head(self, chain: tuple[str, ...]) -> tuple[str, ...]:
        if chain not in self.heads:
            got: tuple[str, ...] = ()
            for h in reversed(chain):
                if (dec := self.reg.heading_entity.get((self.doc.path, h))) is not None:
                    got = (dec,)
                    break
                refs = self.reg.mentions(h)
                ids = self._ids(refs, ("deal",)) or self._ids(refs, ("org",)) or self._ids(refs, ("person",))
                if ids:
                    got = (ids[0],)
                    break
            self.heads[chain] = got
        return self.heads[chain]

    def subject(self, i: int, at: int) -> tuple[tuple[str, ...], str]:
        s = self.doc.statements[i]
        if s.row in self.rows:
            return self.rows[s.row], "row"
        own = self._near(self.refs[i], at)
        if own:
            return (self._narrow(own),), "named"
        j = i - 1  # earlier in the same paragraph, or the item this one is nested under
        while j >= 0 and i - j <= 6:
            p = self.doc.statements[j]
            if p.block == s.block or p.block == s.parent:
                ids = self._ids(self.refs[j], ("deal",)) or self._ids(self.refs[j], ("org",))
                if ids:
                    return (self._narrow(ids[-1]),), "block"
            elif s.parent < 0:
                break
            j -= 1
        if s.front and self.base:
            return (self.base,), "document"
        head = self._head(s.headings)
        if head:
            return (self._narrow(head[0]),), "heading"
        if self.base:
            return (self.base,), "document"
        return (), "none"

    def _near(self, refs: list[Ref], at: int) -> str | None:
        orgs_only = [x for x in refs if x.kind == "org"]
        on_deal = bool(self.base and self.base.startswith("deal:"))
        deals = [
            (r, i)
            for r in refs
            if r.kind == "deal" and not (r.weak and on_deal and not orgs_only)
            for i in self._ids([r, *orgs_only], ("deal",))[:1]
        ]
        orgs = [(r, i) for r in orgs_only for i in self._ids([r], ("org",))]
        for group in (deals, orgs):
            if group:
                prior = [i for r, i in group if r.start <= at]
                return prior[-1] if prior else group[0][1]
        return None

    def _narrow(self, eid: str) -> str:
        """Naming the client on a page or in an e-mail about one of its deals means that deal."""
        if self.base and self.base.startswith("deal:") and eid.startswith("org:") and self.reg.family(self.base) == eid:
            return self.base
        return eid

    # ── modality ──
    def mode(self, s: Statement, cl: tuple[int, int], a: int, b: int, spread: bool, ifs: bool = True) -> tuple[str, bool, bool]:
        """(mode, is it phrased as a change, is it phrased as agreed)"""
        text = s.text
        clause = text[cl[0] : cl[1]]
        rest = clause[: max(0, a - cl[0])] + " " + clause[max(0, b - cl[0]) :]
        heading = " ".join(s.headings[-1:])
        agreed = bool(
            lx.ASSERT.search(rest)
            or re.search(r"^\s*(?:decision|decided|agreed|resolved|outcome)s?\b", heading, re.I)
            or re.match(r"^\s*(?:decision|decided|agreed|resolved|confirmed)\b", text, re.I)
        )
        change = bool(lx.CHANGE.search(rest))
        before = text[max(cl[0], a - 60) : a]
        firm = re.search(
            r"\b(?:agreed|confirmed|signed|set|fixed|moved|raised|increased|extended|renewed|decided)\b",
            text[max(0, a - 25) : a],
            re.I,
        )
        if (
            lx.HISTORIC.search(before)
            and not firm
            and (
                re.search(
                    r"(?:\bnot|instead of|rather than|in place of|replacing|no longer)\s*(?:the |a |at |of |by )*$", before, re.I
                )
                or re.search(
                    r"(?:up|down) from\s*$|previous|former|old|earlier|prior|original|used to|last (?:year|season)", before, re.I
                )
                or re.search(r"\(\s*(?:was|were|prev)", before, re.I)
            )
        ):  # "the fee was €48k" alone in minutes may simply be a report of today's fee
            return HISTORIC, change, agreed
        if lx.PAST_SENTENCE.search(clause[: max(0, a - cl[0])]) and not re.search(r"\bnow\b", clause, re.I):
            return HISTORIC, change, agreed
        if lx.REJECT.search(rest):
            return NEGATED, change, agreed
        if self.doc.kind in ("contract", "amendment"):
            return (PROPOSED if self.draft or spread else ASSERTED), change, True
        if self.draft or spread:
            return PROPOSED, change, agreed
        strong = re.search(
            r"\b(?:agreed|confirm(?:ed|ing)|signed|approved|decided|we have a deal|done deal|accepted)\b", rest, re.I
        )
        if not ifs:  # a cancellation fee is always written with an "if"
            rest = re.sub(
                r"\b(?:if|should|unless|in case)\b|\b(?:may|can|could)\b(?= (?:\w+ )?(?:end|terminate|cancel|walk|give|leave|stop|quit|withdraw)\b)",
                "",
                rest,
                flags=re.I,
            )
        rest = re.sub(
            r"\bif (?:they|we|you|either (?:side|party)|the client|it is|it) (?:cancel|terminat|withdraw|pull|stop)\w*",
            "",
            rest,
            flags=re.I,
        )
        soft = re.search(
            r"\b(?:(?:not|nothing|never|no)(?: yet| been| is| was| has| to| anything){0,3} (?:agreed|confirmed|signed|final|approved|decided|decision|agreement)|undecided|unconfirmed|to be (?:confirmed|agreed)|tbc|tbd|if)\b",
            rest,
            re.I,
        )
        if soft or lx.QUESTION.search(text) or (lx.HEDGE.search(rest) and not strong):
            return PROPOSED, change, agreed
        loose = r"\b(?:proposal|offers?|ideas?|parking lot|open (?:points|questions|items)|to discuss|for discussion|options|wish ?list|asks)\b"
        if re.search(loose, heading, re.I) and not strong:
            return PROPOSED, change, agreed
        return ASSERTED, change, agreed

    # ── claims ──
    def claims(self) -> list[Claim]:
        out: list[Claim] = []
        for i, s in enumerate(self.doc.statements):
            out += self._statement(i, s)
        if self.doc.kind == "email":
            _promote_quoted(self.doc, out)
        return out

    def _make(
        self,
        i: int,
        s: Statement,
        off: int,
        a: int,
        b: int,
        attr: str,
        value: v.Value,
        mode: str,
        change: bool,
        agreed: bool,
        score: float,
    ) -> Claim:
        scope, how = self.subject(i, off + a)
        ra, rb = s.piece.raw_span(off + a, off + b)
        when = s.when or self.row_when.get(s.row) or self.doc.when
        if mode == ASSERTED and self.doc.role == "source" and attr not in ("decided_on", "decided_by"):
            why = modality.why_not(s.text, off + a, off + b, attr, self.doc.kind in ("contract", "amendment"))
            if why or (self.doc.kind in ("email", "meeting", "note") and self._taken_back(s)):
                mode = NEGATED if why in ("denied", "struck out", "") else HISTORIC if why == "called past" else PROPOSED
                change = agreed = False
        auth = 3 if agreed and self.doc.kind in ("email", "meeting") else AUTHORITY[self.doc.kind]
        if attr == "signed" and (
            self.doc.kind == "amendment" or re.search(r"\b(?:change|amendment|extension|addendum|side letter)\b", s.text, re.I)
        ):
            attr = "other:amended"  # the date of the amendment, not of the contract
        return Claim(
            self.doc.path, s.line, ra, rb, attr, value, scope, how, mode, when, auth, change, agreed, score,
            lx.qualifiers(s.label + " " + s.text), s.text, s.text[off + a : off + b], s.quoted, s.block,
            undated=self.doc.kind == "crm" and s.row not in self.row_when,
        )  # fmt: skip

    def _taken_back(self, s: Statement) -> bool:
        """A line soon after says that what stands here is an error."""
        if self._later is None:
            self._later = [(n, x) for n, x in enumerate(self.doc.raw.split("\n"), start=1) if x.strip()]
            self._fixes = any(modality.taken_back([x]) for _, x in self._later)
        return self._fixes and modality.taken_back([x for n, x in self._later if s.line < n <= s.line + 6])

    def _statement(self, i: int, s: Statement) -> list[Claim]:
        if s.heading and (dec := self.reg.heading_entity.get((self.doc.path, s.text))) is not None:
            found = v.find_dates(s.text, self.doc.when or EPOCH, self.day_first)
            if not found:
                return []
            c = self._make(i, s, 0, found[0].start, found[0].end, "decided_on", found[0].value, ASSERTED, False, True, 1.2)
            c.scope, c.how, c.labelled = (dec,), "named", True
            return [c]
        if s.label:
            return self._cell(i, s, s.label, 0)
        if i and len(s.text) <= 90:  # "**Status.** In delivery."
            p = self.doc.statements[i - 1]
            head = re.fullmatch(r"([A-Z][a-z]+(?: [a-z]+){0,2})[.:]", p.text)
            if head and p.block == s.block and not p.label and lx.label_attr(head.group(1)):
                return self._cell(i, s, head.group(1), 0)
        for rx in (_NAMED_KV, _KV_DASH):  # "Fee: €48k", "Northgate fee: €48k", "Owner - Ana"
            m = rx.match(s.text)
            if m is None or (rx is _KV_DASH and len(m.group("v")) > 80):
                continue
            rest = self._unnamed(m.group("l"))
            if not rest or re.fullmatch(r"account|client|who", rest, re.I):
                got = self._name_kv(i, s, m)
                if got:
                    return got
            if rest and len(rest.split()) <= 5 and (lx.label_attr(rest) or _count_label(rest)) and not v.find_all(rest, EPOCH):
                return self._cell(i, s, rest, m.start("v"))
        return self._prose(i, s)

    def _name_kv(self, i: int, s: Statement, m: re.Match[str]) -> list[Claim]:
        """'Lena: Head of Audio' is a role; 'Pellegrin: Sandrine Cole' and 'Account: Marcus' are people for a client."""
        left, text, off = self.reg.mentions(m.group("l")), m.group("v"), m.start("v")
        if left and left[0].kind == "person" and 1 <= len(text.strip(" .").split()) <= 6 and not v.find_all(text, EPOCH):
            role = lx.ROLE.search(text)
            if role is not None and role.start() <= 2:
                c = self._cellclaim(
                    i, s, off, 0, len(text.rstrip(" .")), "role", v.Text(text.strip(" ."), lx.role_norm(text), "role"), "role"
                )
                c.scope, c.how = (sorted({self.reg.rep(x) for x in left[0].ids})[0],), "named"
                return [c]
        right = self.reg.mentions(text)
        alone = bool(right) and re.fullmatch(r"\s*(?:[,(].{0,60})?[.]?\s*", text[right[0].end :]) is not None
        if alone and right[0].kind == "person" and right[0].start <= 1 and not (left and left[0].kind == "person"):
            attr = "owner" if self._staff(right[0]) else "contact"
            out = [self._cellclaim(i, s, off, right[0].start, right[0].end, attr, self.person(right[0], text), attr)]
            title = self._role(i, s, Ref(off + right[0].start, off + right[0].end, right[0].ids, "person"), s.text)
            return out + ([title] if title is not None else [])
        return []

    def _unnamed(self, label: str) -> str:
        """A label without the names in it: 'Northgate fee' -> 'fee'."""
        for r in reversed(self.reg.mentions(label)):
            label = label[: r.start] + " " + label[r.end :]
        return re.sub(r"^['’]s\b", "", label.strip(" -–—,()")).strip()

    # a field, a table cell, "Label: value"
    def _cell(self, i: int, s: Statement, label: str, off: int) -> list[Claim]:
        text = s.text[off:]
        label = re.sub(r"[*_]", "", label).strip()
        attr = lx.label_attr(label)
        if self.subject(i, off)[0][:1] and self.subject(i, off)[0][0].startswith("decision:"):
            attr = _decision_attr(label) or attr
        if (
            re.fullmatch(r"(?:job )?title|position|role|function", label, re.I)
            and self.subject(i, off)[0][:1]
            and self.subject(i, off)[0][0].startswith("person:")
        ):
            attr = "role"
        if attr is None:
            if lx.SKIP_LABELS.match(label):
                free = re.fullmatch(r"notes?|comments?|summary|description|status note|next step", label, re.I)
                return self._prose(i, s) if free else []
            unit = _count_label(label)
            if unit is not None:
                lead = re.match(
                    r"\s*(?P<n>\d[\d.,' ]*\d|\d|[a-z-]+)(?=\s*(?:$|[x×(,.;]|per\b|each\b|in total|total|pcs))", text, re.I
                )
                n = v.any_number(lead.group("n")) if lead else None
                if lead and n is not None:
                    return [self._cellclaim(i, s, off, lead.start("n"), lead.end("n"), f"count:{unit}", v.Count(n, unit), label)]
            return self._prose(i, s, extra=label)
        kind = LABELLED[attr]
        mode, change, agreed = self.mode(s, (0, len(s.text)), off, off, False)
        if mode == PROPOSED and not lx.HEDGE.search(text) and not lx.QUESTION.search(text) and not self.draft:
            mode = ASSERTED
        ref = s.when or self.row_when.get(s.row) or self.doc.when or EPOCH
        if kind == "status" and not lx.QUESTION.search(text):
            mode = ASSERTED
        made = self._labelled(i, s, off, text, label, attr, kind, ref)
        if not made:
            return self._prose(i, s, extra=label) if len(text) > 4 else []
        for c in made:
            c.mode = mode if c.mode == ASSERTED else c.mode
            c.change, c.agreed = change, agreed
        # a cell may say more than its header: "48,000 EUR per year, 30 days net"
        spans = [(c.start, c.end) for c in made]
        have = {c.attr for c in made}
        if len(text) > 24:
            for c in self._prose(i, s, extra=label):
                if not any(c.start < b and a < c.end for a, b in spans) and not c.attr.startswith("other") and c.attr not in have:
                    made.append(c)
        return made

    def _labelled(self, i: int, s: Statement, off: int, text: str, label: str, attr: str, kind: str, ref: date) -> list[Claim]:
        def one(a: int, b: int, value: v.Value) -> list[Claim]:
            return [self._cellclaim(i, s, off, a, b, attr, value, label)]

        whole = len(text.rstrip())
        if kind == "person":
            for r in self.reg.mentions(text):
                if r.kind == "person" and len({self.reg.rep(x) for x in r.ids}) == 1:
                    if attr == "contact" and self._staff(r):  # "Contact at Northern Relay: Sunniva"
                        return [self._cellclaim(i, s, off, r.start, r.end, "owner", self.person(r, text), label)]
                    return one(r.start, r.end, self.person(r, text))
            m = re.match(r"\s*([A-ZÀ-Ž][\w.'’-]+(?:\s+[A-ZÀ-Ž][\w.'’-]+){1,2})\s*(?:$|[,(;])", text)
            if m and not self.reg.mentions(m.group(1)) and " ".join(core(m.group(1))) not in self.reg.company:
                return one(m.start(1), m.end(1), v.Text(m.group(1), " ".join(tokens(m.group(1))), "person"))
            return []
        if kind == "status":
            g = lx.status_of(text)
            return one(0, whole, v.Text(text.strip(), g, "status")) if g else []
        if kind == "exclusivity":
            e = _exclusivity_cell(text)
            return one(0, whole, v.Text(text.strip(), e)) if e else []
        if kind == "territory":
            t = lx.regions(text)
            return one(t[0], t[1], v.Text(text[t[0] : t[1]], t[2])) if t else []
        if kind == "role":
            if 1 <= len(text.split()) <= 6 and not re.search(r"[.;,(]", text.strip()):
                return one(0, whole, v.Text(text.strip(), lx.role_norm(text), "role"))
            m2 = lx.ROLE.search(text)
            return one(m2.start(), m2.end(), v.Text(m2.group(0), lx.role_norm(m2.group(0)), "role")) if m2 else []
        found = [m3 for m3 in v.find_all(text, ref, self.day_first) if m3.value.kind == kind]
        if attr == "term":  # "Term: 1 July 2025 to 30 June 2026, two months' notice"
            found = [m5 for m5 in found if not re.match(r"['’]?\s*(?:written |prior )*notice", text[m5.end :], re.I)]
        if not found:
            found = _bare(text, label, attr, kind)
        if found:
            return self._pairs(i, s, off, text, found, attr, label)
        if attr == "term":  # "Duration: 1 July 2025 to 30 June 2028"
            dates = [m4 for m4 in v.find_all(text, ref, self.day_first) if m4.value.kind == "date"]
            return self._pairs(i, s, off, text, dates, "end", label) if len(dates) >= 2 else []
        if attr == "notice_by":
            d = v.find_durations(text)
            return [self._cellclaim(i, s, off, d[0].start, d[0].end, "notice", d[0].value, label)] if d else []
        return []

    def _cellclaim(self, i: int, s: Statement, off: int, a: int, b: int, attr: str, value: v.Value, label: str) -> Claim:
        if isinstance(value, v.Money):
            attr, value = _money(attr, value, f"{label} {self.basis.get(s.row, '')}")
        c = self._make(i, s, off, a, b, attr, value, ASSERTED, False, False, 1.2)
        c.labelled = True
        return c

    def _pairs(self, i: int, s: Statement, off: int, text: str, found: list[v.Mention], attr: str, label: str) -> list[Claim]:
        """One labelled value, or 'old -> new', or 'start - end'."""
        if attr in ("start", "term", "end") and len(found) >= 2 and found[0].value.kind == "date":
            x, y = found[0], found[1]
            if re.fullmatch(r"\s*(?:-|–|—|to|until|through|till|/)\s*", text[x.end : y.start]):
                return [
                    self._cellclaim(i, s, off, x.start, x.end, "start", x.value, label),
                    self._cellclaim(i, s, off, y.start, y.end, "end", y.value, label),
                ]
        pairs = _old_new(text, found)
        first = pairs[-1][0] if pairs else found[0]
        old = [o for _, o in pairs if o is not first]
        c = self._cellclaim(i, s, off, first.start, first.end, attr, first.value, label)
        c.old = [o.value for o in old]
        if first.spread:
            c.mode = PROPOSED
        out = [c]
        for o in old:
            h = self._cellclaim(i, s, off, o.start, o.end, attr, o.value, label)
            h.mode = HISTORIC
            out.append(h)
        return out

    def person(self, r: Ref, text: str) -> v.Text:
        ids = sorted({self.reg.rep(x) for x in r.ids})
        return v.Text(text[r.start : r.end], ids[0], "person")

    # running text
    def _prose(self, i: int, s: Statement, extra: str = "") -> list[Claim]:
        text = s.text
        ref = s.when or self.row_when.get(s.row) or self.doc.when or EPOCH
        roll = r"\b(?:attendees|present|apologies|participants)\b"
        if (s.headings and re.search(roll, s.headings[-1], re.I)) or re.match(
            r"(?:attendees|present|participants|apologies|cc)\b", text, re.I
        ):
            return []
        found = v.find_all(text, ref, self.day_first)[:MAX_VALUES]
        if _ABSENT.search(text):  # "I am off from tomorrow until January" is nobody's contract
            found = [m for m in found if m.value.kind != "date"]
        persons = [r for r in self.refs[i][:MAX_VALUES] if r.kind == "person" and len({self.reg.rep(x) for x in r.ids}) == 1]
        spans = [(m.start, m.end, m.value.kind) for m in found] + [(r.start, r.end, "person") for r in persons]
        cl = clauses(text)
        names = [(r.start, r.end) for r in self.refs[i] if r.kind in ("deal", "org")]
        out: list[Claim] = []
        others_here = any(m.value.kind in ("money", "percent") for m in found) or bool(persons)
        effective = False
        for kind in ("money", "percent", "duration", "date", "count"):
            group = [m for m in found if m.value.kind == kind]
            if not group:
                continue
            pairs = _old_new(text, group)
            old = [o for _, o in pairs]
            new = [n for n, _ in pairs if n not in old]
            by_mention: list[tuple[v.Mention, Claim]] = []
            ranged: set[int] = set()
            for m in group:
                span = clause_at(cl, m.start)
                if span[0] and text[: span[0]].rstrip().endswith(":"):  # "New launch date: 6 Sep, agreed"
                    span = (clause_at(cl, max(0, span[0] - 3))[0], span[1])
                mode, change, agreed = self.mode(s, span, m.start, m.end, m.spread)
                value = m.value
                if isinstance(value, v.Count):
                    unit = lx.unit_key(value.unit)
                    if (
                        unit not in lx.COUNTABLE
                        and self.doc.role == "page"
                        and (not text[m.start].isdigit() or (s.row < 0 and not extra and value.n < 3))
                    ):
                        continue
                    if unit == "copy" and value.n < 5:
                        continue  # "in two copies", at the end of every contract
                    attr, score = f"count:{unit}", 0.8
                elif kind == "date":
                    attr, score = self._date_attr(text, m, group, spans, span, others_here, ranged, old, new, names)
                    if attr == "@effective":
                        effective = True
                    if attr == "skip" and (m in old or m in new):
                        attr, score = "?", 0.0  # the other end of the change may say what it is
                    if attr in ("skip", "@effective"):
                        continue
                else:
                    attr, score = attribute(text, m.start, m.end, spans, span, kind, names)
                    if not attr:  # the cue may stand in the clause before: "The fee stays; it is €48k"
                        attr, score = attribute(text, m.start, m.end, spans, (0, len(text)), kind, names)
                        score = round(score * 0.7, 3)
                    if not attr and extra and (lab := lx.label_attr(extra)) and LABELLED.get(lab) == kind:
                        attr, score = lab, 0.9
                if (
                    attr == ""
                    and isinstance(value, v.Money)
                    and value.period in ("year", "quarter", "month", "season", "total")
                    and (s.row < 0 or not extra)
                ):
                    attr, score = "value", 0.55  # a yearly or monthly amount about a client, with nothing else said
                if (
                    attr in ("", "other")
                    and isinstance(value, v.Money)
                    and value.period not in WHOLE_PERIODS
                    and value.period not in ("day", "person")
                ):
                    attr, score = "rate", 0.6
                if attr in CONDITIONAL and mode == PROPOSED:
                    mode, change, agreed = self.mode(s, span, m.start, m.end, m.spread, ifs=False)
                if attr in ("", "other"):
                    score = 0.5 if attr else 0.3
                    attr = _other(text, m.start, m.end, *span)
                if isinstance(value, v.Money):
                    attr, value = _money(attr, value, extra)
                    if attr == "value" and score <= 0.5 and not _MONEY_CONTEXT.search(text[span[0] : span[1]]):
                        attr, score = _other(text, m.start, m.end, *span), 0.3
                if m in old:
                    mode = HISTORIC
                elif m in new:
                    change = True
                    mode = ASSERTED if mode == HISTORIC else mode
                c = self._make(i, s, 0, m.start, m.end, attr, value, mode, change, agreed, score)
                if (
                    len(group) > 1 and m not in new and m not in old
                ):  # each value has its own qualifier: "rough cut on A, final delivery B"
                    k = group.index(m)
                    c.quals = lx.qualifiers(text[group[k - 1].end if k else 0 : m.start]) or lx.qualifiers(extra)
                if m in new:
                    c.old = [o.value for o in old]
                by_mention.append((m, c))
                out.append(c)
            for n, o in pairs:  # both ends of a change are the same fact: the clearer reading wins
                ends = [c for m, c in by_mention if m is n or m is o]
                if len(ends) == 2 and ends[0].attr != ends[1].attr:
                    top = max(ends, key=lambda c: c.score)
                    for c in ends:
                        c.attr, c.score = top.attr, top.score
            out = [c for c in out if c.attr != "?"]
        if effective:  # "as of 1 June the fee is €52k": the date says from when the other values hold
            for c in out:
                if c.attr not in ("end", "start", "signed") and c.mode == ASSERTED:
                    c.change = True
        out += self._persons(i, s, persons, spans, cl)
        out += self._words(i, s, cl)
        return out

    def _date_attr(
        self, text: str, m: v.Mention, group: list[v.Mention], spans: list[tuple[int, int, str]], span: tuple[int, int],
        others_here: bool, ranged: set[int], old: list[v.Mention], new: list[v.Mention],
        names: list[tuple[int, int]],
    ) -> tuple[str, float]:  # fmt: skip
        k = group.index(m)
        if m.start in ranged:
            return "end", 1.0
        if k + 1 < len(group) and m not in old:
            gap = text[m.end : group[k + 1].start].strip()
            before = text[max(span[0], m.start - 40) : m.start]
            joins = re.fullmatch(r"(?:-|–|—|>|→|->|to|until|through|till|up to|and)(?:\sthe)?", gap)
            opens = re.search(
                r"\b(?:from|between|runs?|period|term|starts?|starting|beginning|effective|commencing|on)\s*(?:the\s)?\(?$",
                before,
                re.I,
            )
            moved = re.search(
                r"\b(?:mov|push|shift|slip|chang|extend|brought|postpon|delay)\w*\b[^.;]{0,40}\bfrom\s*$", before, re.I
            )
            if joins and not moved and (gap not in ("to", "and") or opens):
                ranged.add(group[k + 1].start)
                return "start", 1.0
        changing = m in old or m in new
        read = re.sub(r"\b(?:from|to|until|till|through|since|up)\b", lambda x: " " * len(x.group(0)), text) if changing else text
        attr, score = attribute(read, m.start, m.end, spans, (0, len(text)) if changing else span, "date", names)
        if changing and not attr:
            attr, score = attribute(text, m.start, m.end, spans, (0, len(text)), "date", names)
        before = text[max(0, m.start - 22) : m.start]
        eff = re.search(
            r"(?:\bas (?:of|from)|\beffective(?: from| as of)?|\bwith effect from|\bfrom|\bstarting|\bsince)\s*(?:the\s)?$",
            before,
            re.I,
        )
        plain = text
        for a, b in names:
            plain = plain[:a] + " " * (b - a) + plain[b:]
        about_term = re.search(
            r"\b(?:contract|agreement|deal|term|engagement|campaign|season|runs?|live|partnership)\b[^.;]{0,30}$",
            plain[span[0] : m.start],
            re.I,
        )
        as_of = eff and re.match(r"as (?:of|from)|with effect", eff.group(0), re.I)
        moving = bool(lx.CHANGE.search(plain)) or changing
        if (
            attr == "start"
            and eff
            and ((others_here and moving) or as_of or lx.prose_status(text))
            and not about_term
            and not changing
        ):
            return "@effective", 1.0
        bare = re.search(
            r"(?:\b(?:from|since|until|till|til|through|thru|to|up to|by|as (?:of|from)|end(?:s|ed)?(?: of)?)|^)\s*(?:the\s)?$",
            before,
            re.I,
        )
        strong = re.search(_STRONG[attr], plain[span[0] : m.start], re.I) if attr in _STRONG else True
        dated = bool(re.search(r"\d{4}|[./' -]\d{2}$", text[m.start : m.end]))
        if (
            attr in ("start", "end")
            and bare
            and not (dated and self.base)
            and not changing
            and not strong
            and not about_term
            and not (self.doc.kind in ("contract", "amendment") or _TERM_WORD.search(plain))
        ):
            return "skip", 0.0  # "the edit suite is busy until Friday"
        if attr in ("", "other"):  # a bare date says when the sentence was written, or is about a meeting
            return "skip", 0.0
        return attr, score

    def _persons(
        self, i: int, s: Statement, persons: list[Ref], spans: list[tuple[int, int, str]], cl: list[tuple[int, int]]
    ) -> list[Claim]:
        text = s.text
        out: list[Claim] = []
        gone: set[int] = set()
        for a, b in pairwise(persons):  # X takes over from Y; Y hands over to X; X replaces Y
            gap = text[a.end : b.start]
            if _SECOND_GOES.search(gap):
                gone.add(b.start)
            elif _FIRST_GOES.search(gap):
                gone.add(a.start)
        for r in persons:
            span = clause_at(cl, r.start)
            attr, score = self._person_attr(text, r, spans, span)
            listed = re.fullmatch(r"\s*,\s*(.{3,60}?)\.?\s*", text[r.end :]) if r.start == 0 else None
            if attr and listed and lx.ROLE.fullmatch(listed.group(1)):
                attr = ""  # "Tomas Riha, Producer" in a list of people is a job title
            mode, change, agreed = self.mode(s, span, r.start, r.end, False)
            if _LEFT.match(text[r.end : r.end + 45]):
                mode = NEGATED
                if not attr and not re.search(r"\b(?:meeting|room|call|office today)\b", text, re.I):
                    attr, score = (
                        "owner" if self._staff(r) else "contact" if any(self.reg.entities[x].org for x in r.ids) else "",
                        0.8,
                    )
            if r.start in gone:
                mode = HISTORIC
            if not attr and gone:
                attr, score = "owner" if self._staff(r) else "contact", 0.8
            if attr in ("owner", "producer", "contact", "signatory", "decided_by"):
                c = self._make(i, s, 0, r.start, r.end, attr, self.person(r, text), mode, change or bool(gone), agreed, score)
                out.append(c)
            role = self._role(i, s, r, text)
            if role is not None:
                out.append(role)
        if (
            not persons and i and (bare := lx.ROLE.match(text)) and text[0].isupper()
        ):  # "Lena: promoted! Director of Audio as of 1 July."
            p = self.doc.statements[i - 1]
            who1 = {r.ids for r in self.refs[i - 1] if r.kind == "person"}
            if (
                p.block == s.block
                and len(who1) == 1
                and re.search(r"promot|appoint|new (?:job|role|title)|steps? up", p.text, re.I)
            ):
                c0 = self._make(
                    i,
                    s,
                    0,
                    bare.start(),
                    bare.end(),
                    "role",
                    v.Text(bare.group(0), lx.role_norm(bare.group(0)), "role"),
                    ASSERTED,
                    True,
                    True,
                    0.8,
                )
                c0.scope, c0.how = (sorted({self.reg.rep(x) for x in next(iter(who1))})[0],), "named"
                out.append(c0)
        if not persons and (he := re.match(r"(?:He|She|They)\s+(?:is|was|becomes|became|has been|will be)\b", text)) and i:
            for j in range(i - 1, max(-1, i - 4), -1):  # "**Aron** - probation is over. He is now an Editor"
                if self.doc.statements[j].block != s.block:
                    break
                who = {r.ids for r in self.refs[j] if r.kind == "person"}
                if len(who) == 1:
                    role = self._role(i, s, Ref(0, he.start() + len(he.group(0).split()[0]), next(iter(who)), "person"), text)
                    out += [role] if role is not None else []
                    break
        out += self._unknown_persons(i, s, persons, spans, cl) + self._first_person(i, s)
        for attr in ("owner", "producer"):  # one sentence, two owners: keep the clearer one
            same = [c for c in out if c.attr == attr and c.mode == ASSERTED]
            if len(same) > 1:
                top = max(same, key=lambda c: c.score)
                out = [c for c in out if c is top or not any(c is x for x in same)]
        hist = [c.value for c in out if c.mode == HISTORIC]
        for c in out:
            if c.mode == ASSERTED and c.value.kind == "person":
                c.old = [h for h in hist if h != c.value]
        return out

    def _unknown_persons(
        self, i: int, s: Statement, persons: list[Ref], spans: list[tuple[int, int, str]], cl: list[tuple[int, int]]
    ) -> list[Claim]:
        """A name nobody else mentions, right next to 'our contact is' or 'owner'."""
        out = []
        for m in _NAME.finditer(s.text):
            if any(r.start < m.end() and m.start() < r.end for r in self.refs[i]) or _NOT_NAME.search(m.group(0)):
                continue
            attr, score = attribute(s.text, m.start(), m.end(), spans, clause_at(cl, m.start()), "person")
            if " ".join(core(m.group(0))) in self.reg.company or lx.ROLE.fullmatch(m.group(0)):
                continue
            if attr in ("owner", "contact", "producer") and score >= 0.93:
                mode, change, agreed = self.mode(s, clause_at(cl, m.start()), m.start(), m.end(), False)
                value = v.Text(m.group(0), " ".join(tokens(m.group(0))), "person")
                out.append(self._make(i, s, 0, m.start(), m.end(), attr, value, mode, change, agreed, score))
        return out

    def _first_person(self, i: int, s: Statement) -> list[Claim]:
        """'I will be your account manager', 'the contact for this will be me': the writer of the e-mail."""
        m = (_I_AM.search(s.text) or _I_LEAVE.search(s.text)) if self.doc.kind == "email" and s.author else None
        if m is None:
            return []
        who = self.reg.find("person", s.author)
        if who is None:
            return []
        attr = "owner" if who.staff else "contact"
        me = v.Text(who.name, self.reg.rep(who.id), "person")
        if _I_LEAVE.search(s.text):
            c = self._make(i, s, 0, m.start(), m.end(), attr, me, NEGATED, True, True, 0.8)
        else:
            mode, change, agreed = self.mode(s, (0, len(s.text)), m.start(), m.end(), False)
            mode = ASSERTED if mode == PROPOSED and not lx.QUESTION.search(s.text) else mode
            c = self._make(i, s, 0, m.start(), m.end(), attr, me, mode, change, agreed, 0.8)
        c.change = c.change or bool(re.search(r"from now on|from today|going forward|take over|taking over", s.text, re.I))
        c.shown = who.name  # the text says "I"; a page is given the name
        return [c]

    def _staff(self, r: Ref) -> bool:
        return any(self.reg.entities[x].staff for x in r.ids)

    def _person_attr(self, text: str, r: Ref, spans: list[tuple[int, int, str]], span: tuple[int, int]) -> tuple[str, float]:
        attr, score = attribute(text, r.start, r.end, spans, span, "person")
        if not attr:
            return "", 0.0
        staff, org = self._staff(r), any(self.reg.entities[x].org for x in r.ids)
        if attr == "contact" and staff and not org:
            return ("owner" if re.search(r"\bon our side\b", text, re.I) else ""), score
        if attr in ("owner", "producer") and org and not staff:
            return "contact", round(score * 0.9, 3)
        return attr, score

    def _role(self, i: int, s: Statement, r: Ref, text: str) -> Claim | None:
        ends = [x.start for x in self.refs[i] if x.kind == "person" and x.start >= r.end] if text == s.text else []
        tail = text[r.end : min([r.end + 110, *ends])]  # a title after the next name is not this person's
        m = lx.ROLE.search(tail)
        lead = tail[: m.start()] if m else ""
        if m and (pron := re.search(r"[:,;]\s[^.;]{0,25}?\b(?:she|he|they)\b(?=[^.;]{0,20}$)", lead, re.I)):
            lead = lead[pron.end() :]  # "Lotte is leaving production: from June she is our Head of Operations"
        ahead = _ROLE_AHEAD.search(text[max(0, r.start - 60) : r.start])
        if ahead and ahead.group("h")[0].isupper() and (not m or not lx.ROLE_CUE.search(lead)):  # "Brand Director Sandrine Cole"
            a = max(0, r.start - 60) + ahead.start("h")
            b = max(0, r.start - 60) + ahead.end("h")
            c = self._make(i, s, 0, a, b, "role", v.Text(text[a:b], lx.role_norm(text[a:b]), "role"), ASSERTED, False, False, 0.7)
            c.scope, c.how = (sorted({self.reg.rep(x) for x in r.ids})[0],), "named"
            return c
        if not m or not lx.ROLE_CUE.search(lead) or len(lead) > 45 or re.search(r"[.;]", lead):
            return None
        if not self._staff(r) and not any(self.reg.entities[x].org for x in r.ids):
            return None
        if lead.endswith("(") and re.match(r" [A-Z]", tail[m.end() :]):
            return None  # "(Lead Camera)": only part of the title was understood
        plain = re.match(
            r"(?:(?:new|key|main|client) )?(?:account )?(?:manager|lead|owner|producer|contact|executive|director)(?:\s+(?:for|of)\b|\s*$)",
            m.group("r").strip(),
            re.I,
        )
        if plain and re.search(r"\b(?:for|of)\b", m.group("r")):
            return None
        if (
            plain
            and not (r.start == 0 and is_team(self.doc))
            and (re.match(r"\s+(?:for|of|on|at)\b", tail[m.end() :]) or not re.search(r"promot|appoint|join|becom", lead, re.I))
        ):
            return None  # "Ana, account manager" is about the account, not a job title
        mode, change, agreed = self.mode(s, (0, len(text)), r.end + m.start(), r.end + m.end(), False)
        value = v.Text(m.group("r"), lx.role_norm(m.group("r")), "role")
        c = self._make(i, s, 0, r.end + m.start(), r.end + m.end(), "role", value, mode, change, agreed, 0.9)
        c.scope, c.how = (sorted({self.reg.rep(x) for x in r.ids})[0],), "named"
        return c

    def _words(self, i: int, s: Statement, cl: list[tuple[int, int]]) -> list[Claim]:
        """Facts that are words: status, exclusivity, territory."""
        text, out = s.text, []
        st = lx.prose_status(text)
        scope, how = self.subject(i, st[0] if st else 0)
        if not scope or scope[0].startswith("person:"):
            return []
        if st is None:  # "Northgate terminated the docuseries": the verb acts on a named deal
            for r in self.refs[i]:
                m = _ACTS_ON.search(text[: r.start]) if r.kind in ("deal", "org") else None
                if m:
                    g = lx.status_of(m.group("v")) or {"p": "paused", "s": "paused"}.get(m.group("v")[0].lower(), "ended")
                    if g:
                        st = (m.start("v"), m.end("v"), g)
                        break
        own_page = self.doc.path in self.reg.page_entity and len(text.split()) <= 8
        if st and (_DEAL_WORD.search(text) or how == "named" or own_page) and self.doc.kind not in ("contract", "amendment"):
            mode, change, agreed = self.mode(s, clause_at(cl, st[0]), st[0], st[1], False)
            if mode == NEGATED and st[2] in ("lost", "ended"):
                mode = ASSERTED
            if st[2] in lx.PIPELINE and mode == PROPOSED and not lx.QUESTION.search(text):
                mode = ASSERTED
            value = v.Text(text[st[0] : st[1]], st[2], "status")
            out.append(
                self._make(
                    i, s, 0, st[0], st[1], "status", value, mode, change or st[2] in ("ended", "paused", "lost"), agreed, 0.75
                )
            )
        bare_word = text.strip(" .!")
        if (
            st is None
            and own_page
            and self.doc.role == "page"
            and len(bare_word.split()) <= 3
            and (state := lx.status_of(bare_word))
            and not v.find_all(text, EPOCH)
        ):
            out.append(
                self._make(
                    i, s, 0, 0, len(text.rstrip(" .!")), "status", v.Text(bare_word, state, "status"), ASSERTED, False, False, 0.7
                )
            )
        ne = lx.NONEXCLUSIVE.search(text)
        ex = ne or lx.EXCLUSIVE.search(text)
        if ex:
            mode, change, agreed = self.mode(s, clause_at(cl, ex.start()), ex.start(), ex.end(), False)
            out.append(
                self._make(
                    i,
                    s,
                    0,
                    ex.start(),
                    ex.end(),
                    "exclusivity",
                    v.Text(ex.group(0), "no" if ne else "yes"),
                    mode,
                    change,
                    agreed,
                    0.8,
                )
            )
        cue = lx.TERRITORY_CUE.search(text)
        if cue and (t := lx.regions(text[cue.end() :])) and t[0] <= 60:
            a, b = cue.end() + t[0], cue.end() + t[1]
            mode, change, agreed = self.mode(s, clause_at(cl, a), a, b, False)
            out.append(self._make(i, s, 0, a, b, "territory", v.Text(text[a:b], t[2]), mode, change, agreed, 0.7))
        return out


_ROLE_AHEAD = re.compile(rf"(?:^|[ ,(])(?P<h>{lx.ROLE.pattern}) +$", re.I)
_STRONG = {
    "start": r"\b(?:start\w*|begin\w*|began|commenc\w+|effective|kick\w*[- ]?off|in force|onboard\w*)\b",
    "end": r"\b(?:expir\w+|ends?\b(?! of)|ended|ending|runs?|valid|lapses?|terminat\w+|finish\w*|wraps?|conclud\w+|extend\w*|last day|term)\b",
}
_TERM_WORD = re.compile(
    r"\b(?:contract|agreement|deal|term|engagement|campaign|partnership|retainer|extension|licen[cs]e|sponsorship|signed|under contract|work with)\b",
    re.I,
)
_NAME = re.compile(r"\b[A-ZÀ-Ž][a-zà-ž]+(?:[ -][A-ZÀ-Ž][a-zà-ž'’]+){1,2}\b")
_NOT_NAME = re.compile(
    r"\b(?:The|Our|We|They|Their|Main|Client|Contact|Account|Owner|Status|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|January|February|March|April|May|"
    r"June|July|August|September|October|November|December|Head|Director|Manager|Team|Ltd|Please|For|And|With|From|New|Project|Deal|Agreement)\b"
)
_I_AM = re.compile(
    r"\bI(?:['’]ll| will| would|['’]m| am)(?: now)?(?: be)? (?:your|the|their) (?:new )?(?:account (?:manager|lead|director)|(?:main )?contact|point of contact|lead|producer)\b|"
    r"\b(?:contact|account manager|lead)\b[^.;]{0,30}\b(?:is|will be|would be) me\b|"
    r"\bI(?:['’]ll| will|['’]m| am)? (?:now )?(?:look(?:ing)? after|tak(?:e|ing) (?:care of|over)|handl(?:e|ing)|cover(?:ing)?|be responsible for) [^.;?]{2,60}?\b(?:from now on|from today|from here|going forward|as of|from (?:the )?\d|from [A-Z]\w+day)",
    re.I,
)
_I_LEAVE = re.compile(
    r"\bmy last (?:day|week)\b|\bI(?:['’]m| am| will be)? leav(?:e|ing) (?:the )?(?:company|team|\w+)|\bI have left\b|\btaking my place\b",
    re.I,
)
_SECOND_GOES = re.compile(
    r"\btak(?:es|ing|en)(?: \w+){0,4}? over(?: \w+){0,6}? from|took(?: \w+){0,4}? over(?: \w+){0,6}? from|replac(?:e|es|ed|ing)(?! by)|succeeds?|"
    r"instead of|rather than|steps in for|in place of|inherits(?: \w+){0,4} from|picks (?:\w+ ){0,3}up from|,? not\b",
    re.I,
)
_FIRST_GOES = re.compile(
    r"\bhand(?:s|ed|ing)?(?: \w+){0,5}? (?:over )?(?:\w+ ){0,4}?to\b|(?:moves?|moved|passe[sd]|goes|went|switch\w*|transfer\w*)(?: \w+){0,5}? to\b|"
    r"^\s*(?:->|→|to)\s*$|is replaced by|\bleaves?\b|\bleft\b|steps? (?:back|down|away)|^\s*(?:->|→)",
    re.I,
)
_ABSENT = re.compile(
    r"\b(?:I am|I['’]m|I will be|I['’]ll be|is|are|will be|s?he['’]s) (?:off|away|out of (?:the )?office|out)\b(?! (?:air|track))|\bon (?:\w+ )?(?:leave|holiday|vacation)\b|\b(?:parental|maternity|paternity|sick) leave\b",
    re.I,
)
_LEFT = re.compile(
    r"(?:'s)?\s*(?:(?:has |is )?retir(?:ed|es|ing)|has left|have left|left|is leaving|leaves|is no longer|no longer|has moved|moved (?:on|to|over)|will not|won['’]t|moves on|is off|has gone|stepped (?:down|back|away)|"
    r"is on (?:maternity|paternity|parental) leave|who has left|who left)",
    re.I,
)
_ACTS_ON = re.compile(
    r"\b(?P<v>terminat(?:ed?|es)|cancell?ed|cancels?|paused?|suspend(?:ed|s)?|stop(?:ped|s)?|renewed|discontinued|resumed)\s+(?:the\s+)?$",
    re.I,
)
_DEAL_WORD = re.compile(
    r"\b(?:deal|contract|agreement|account|project|campaign|partnership|engagement|series|podcast|production|sponsorship|client|docuseries|"
    r"we|they|it|retainer)\b",
    re.I,
)
_MONEY_CONTEXT = re.compile(
    r"\b(?:fee|deal|contract|agree\w*|sign\w*|pay\w*|price\w*|retainer|value|worth|sponsor\w*|licen[cs]e|renew\w*|per|year|annual\w*|month\w*|season|episode|"
    r"package|rate|charge\w*|bill\w*|closed|settled|landed|offer\w*|propos\w*|number|figure|we'?re at|now at|vat|raised|increase\w*|ex|all[- ]in|flat)\b",
    re.I,
)
_LABEL_PERIOD = re.compile(
    r"(?:per|/|a|each)\s*(year|annum|yr|month|mo|quarter|episode|ep|event|match|post|video|day|season)\b|"
    r"\b(annual|yearly|monthly|quarterly|total|acv|tcv|mrr|arr)\b|\b(p\.?a\.?)(?!\w)",
    re.I,
)
_SHORT_PERIOD = {
    "acv": "year",
    "arr": "year",
    "tcv": "total",
    "mrr": "month",
    "pa": "year",
    "p.a.": "year",
    "p.a": "year",
    "pa.": "year",
}


def _money(attr: str, m: v.Money, label: str) -> tuple[str, v.Money]:
    """Take the period from the label when the cell does not give one; a price per episode is not the contract value."""
    if not m.period and (p := _LABEL_PERIOD.search(label)):
        key = (p.group(1) or p.group(2) or p.group(3)).lower()
        m = replace(m, period=_SHORT_PERIOD.get(key) or v.PERIODS.get(key))
    if attr in ("value", "rate"):
        attr = "value" if m.period in WHOLE_PERIODS else "rate"
    return attr, m


def _bare(text: str, label: str, attr: str, kind: str) -> list[v.Mention]:
    """A number alone under a label that says what it is: 'Fee (EUR)' 48000, 'Payment terms (days)' 30."""
    if kind == "money" and re.match(r"\s*[\d€$£]", text):
        n = v.any_number(re.sub(r"[^\d.,'’kKmM\s]", "", text).strip())
        if n is None:
            return []
        cur = next((c for rx, c in (("€|eur", "EUR"), ("£|gbp", "GBP"), (r"\$|usd", "USD")) if re.search(rx, label, re.I)), None)
        if (
            re.search(r"\bk\s?(?:€|eur|\$|£|usd|gbp)|(?:€|eur|\$|£|usd|gbp)\s?k\b|\(k\)|thousand|[’']000", label, re.I)
            and n < 10_000
        ):
            n *= 1000
        return [v.Mention(0, len(text.rstrip()), v.Money(n, cur))]
    m = re.match(r"\s*(\d{1,3}(?:[.,]\d+)?)\s*$", text)
    if m is None:
        return []
    num = v.parse_number(m.group(1))
    if num is None:
        return []
    if kind == "percent":
        return [v.Mention(m.start(1), m.end(1), v.Percent(num))]
    if kind == "duration" and (attr == "payment_terms" or re.search(r"day|month|week|year|mth", label, re.I)):
        unit = (
            "month"
            if re.search(r"month|mth", label, re.I)
            else "year"
            if re.search("year", label, re.I)
            else "week"
            if re.search("week", label, re.I)
            else "day"
        )
        return [v.Mention(m.start(1), m.end(1), v.Duration(num, unit))]
    return []


def _decision_attr(label: str) -> str | None:
    """In a decision log "Date" and "Who" are about the decision."""
    if re.fullmatch(r"date|when|(?:decided|agreed|resolved)(?: on)?|date decided|day", label, re.I):
        return "decided_on"
    return (
        "decided_by"
        if re.fullmatch(r"who|by|owner|responsible|decided by|decision by|made by|approved by|lead", label, re.I)
        else None
    )


def _count_label(label: str) -> str | None:
    label = re.sub(
        r"\b(?:per|a|each|/)\s*(?:month|week|year|season|quarter|edition|episode)\b|\bmonthly\b|\bweekly\b|\bat .*$",
        " ",
        label,
        flags=re.I,
    )
    s = re.sub(
        r"\b(?:no\.?|number|nr|count|qty|quantity|total|of|per season|planned|agreed|contracted|in scope)\b|[#()]",
        " ",
        label,
        flags=re.I,
    )
    words = re.findall(r"[a-z]+", s.lower())
    if not words or len(words) > 3:
        return None
    unit = lx.unit_key(v.lemma(words[-1]))
    return unit if unit in lx.COUNTABLE else None


def _exclusivity_cell(text: str) -> str | None:
    if re.match(r"\s*no other\b", text, re.I):
        return "yes"
    if lx.NONEXCLUSIVE.search(text) or re.match(r"\s*(?:no|none|non)\b", text, re.I):
        return "no"
    return "yes" if lx.EXCLUSIVE.search(text) or re.match(r"\s*(?:yes|full|y)\b", text, re.I) else None


_ARROW = re.compile(
    r"^[\s,]*(?:so )?(?:it |this |that )?(?:->|→|=>|➜|to|(?:is |are |shall be |hereby |be )*(?:deleted and )?replaced (?:by|with)|becomes|became|changes to|goes to|moves to|"
    r"increased to|raised to|reduced to|lowered to|extended to|up to|down to|and is now|,? now)\s*[\"“”'(]*\s*(?:a |an |the |\w+ )?"
    r"(?:(?:of|fee of|sum of)\s)?[\"“”']*$",
    re.I,
)
_BACK = re.compile(
    r"(?:^[\s,(–—-]*(?:from|not|was|were|old(?: fee| rate| price)?:?|before(?: that)?:?|vs\.?|versus|had been)"
    r"|(?:^|[\s,(–—-])(?:instead of|rather than|and not|,\s*not|[(,;]\s*(?:it )?(?:was|were)|we had|before(?: that)?(?: it was| was|:)|previously|formerly|prev\.?|up from|down from|"
    r"replac(?:es|ing)|in place of|as opposed to|originally|used to be))\s*"
    r"(?:the |a |an |at |of |on |until |previous |old |earlier |original |current |fee |price |\w+ of )*[\"“”']*$",
    re.I,
)
_FROM = re.compile(
    r"\b(?:from|of|is|at|was|were|has been|had been)\s*(?:the |a |an |previous |old |current |original )*[\"“”']*$", re.I
)
_RATE_WORDS = re.compile(
    r"^\s*(?:per|a|an|/|each)\s*(?:year|annum|month|quarter|episode|season|event|match|post|week)\b|"
    r"^\s*(?:p\.a\.?|pa|annually|monthly|yearly|net|days|in total|total|all[- ]in|overall|ex vat|excl\.? vat)(?!\w)",
    re.I,
)
_MOVES = re.compile(r"\b(?:mov|push|shift|slip|chang|extend|postpon|delay|brought|bring|revis|updat)\w*\b", re.I)
_RAISES = re.compile(r"\b(?:rais|increas|reduc|lower|bump|cut|mov|chang|revis|lift|upp?ed|extend)\w*\b", re.I)


def _old_new(text: str, group: list[v.Mention]) -> list[tuple[v.Mention, v.Mention]]:
    """Values of one kind in one sentence: [(new, old)] where one replaces the other."""
    pairs: list[tuple[v.Mention, v.Mention]] = []
    for a, b in pairwise(group):
        gap = text[a.end : b.start]
        if len(gap) > 90:
            continue
        short = re.sub(r"^\s*[\"“”')]+\s*", "", _RATE_WORDS.sub("", gap))  # "per year" may stand before the arrow
        before = text[max(0, a.start - 45) : a.start]
        if _BACK.search(short):
            pairs.append((a, b))
        elif len(gap) <= 70 and _ARROW.match(short):
            to = short.strip().lower().startswith("to")
            if to and a.value.kind == "date" and not _MOVES.search(text[: a.start]):
                continue  # a period, not a change
            if to and not (_FROM.search(before) or _RAISES.search(text[: a.start])):
                continue
            pairs.append((b, a))
        elif len(gap) <= 90 and re.search(r"\bwould have (?:ended|expired|run)\b[^.]*$", before, re.I):
            pairs.append((b, a))
    return pairs


def _promote_quoted(doc: Doc, claims: list[Claim]) -> None:
    """'Agreed, go ahead' above a quoted offer turns the quoted offer into an agreed fact, dated by the reply."""
    own = [s for s in doc.statements if not s.quoted]
    quoted = [c for c in claims if c.quoted and c.mode == PROPOSED]
    if not own or not quoted or not affirms(" ".join(s.text for s in own)):
        return
    _accept(doc, quoted, {c.attr for c in claims if not c.quoted}, claims)


def _accept(reply: Doc, offered: list[Claim], stated: set[str], into: list[Claim]) -> None:
    """Offered terms become agreed ones, and an accepted price means the deal is on."""
    taken = [c for c in offered if c.attr not in stated]
    for c in taken:
        c.mode, c.when, c.authority, c.agreed, c.change = ASSERTED, reply.when or c.when, 3, True, True
    price = next((c for c in taken if c.attr in ("value", "rate") and c.scope), None)
    if price is not None and "status" not in stated:
        first = next((s for s in reply.statements if not s.quoted), None)
        if first is not None:
            a, b = first.piece.raw_span(0, len(first.text))
            value = v.Text("accepted", "active", "status")
            into.append(
                replace(
                    price,
                    doc=reply.path,
                    line=first.line,
                    start=a,
                    end=b,
                    attr="status",
                    value=value,
                    quote=first.text,
                    shown=first.text[:60],
                    score=0.6,
                )
            )


def affirms(text: str) -> bool:
    head = text[:400]
    return bool(lx.AFFIRM.search(head)) and not lx.REFUSE.search(head)


def promote_threads(docs: dict[str, Doc], claims: dict[str, list[Claim]]) -> None:
    """The same for a thread whose messages are separate files and quote nothing."""
    mails = sorted((d for d in docs.values() if d.kind == "email" and d.when), key=lambda d: (d.when or EPOCH, d.path))
    for d in mails:
        if not d.reply or any(s.quoted for s in d.statements) or not affirms(" ".join(s.text for s in d.statements)):
            continue
        key = " ".join(tokens(d.title))
        sender = {a for _, a in d.people[:1]}
        earlier = [
            m for m in mails
            if m.path != d.path and (m.when or EPOCH) <= (d.when or EPOCH) and " ".join(tokens(m.title)) == key and {a for _, a in m.people[:1]} != sender
        ]  # fmt: skip
        if not earlier:
            continue
        offered = [c for c in claims[earlier[-1].path] if c.mode == PROPOSED and not c.quoted]
        _accept(d, offered, {c.attr for c in claims[d.path]}, claims[d.path])


# ── decisions ──────────────────────────────────────────────────────────────────────────────────

_DECIDE = re.compile(
    r"\b(?:decid(?:e|ed|es)|decision|agreed (?:to|that|on)|resolved|we (?:will|are going to|go with)|signed off|approved|made the call|[’']s call|from now on|we (?:stop|start|buy|hire|use|drop|switch|move|keep|no longer)|going (?:ahead )?with|"
    r"conclusion|settled on)\b",
    re.I,
)
_REVERSE = re.compile(
    r"\b(?:revers(?:e|ed|ing)|overturn(?:ed)?|undo(?:ne|ing)?|rescind(?:ed)?|scrap(?:ped|ping)?|drop(?:ped|ping)|no longer (?:going|doing|applies|valid)|"
    r"call(?:ed)? off|abandon(?:ed)?|go(?:ing)? back on|superseded?|revok\w+|stop(?:ped)? doing|not going ahead)\b",
    re.I,
)


_APPROVES = re.compile(
    r"\s*(?:(?:has|have) (?:\w+ ){1,5}and )?(?:has |have )?(?:decided|approved|signed off|made the call|took the decision|gave the ok)|['’]s (?:call|decision)\b",
    re.I,
)


def overlap(a: set[str], b: set[str]) -> float:
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def decision_claims(reg: Registry, doc: Doc, reader: Reader) -> list[Claim]:
    """Where a source talks about a decision the pages list: when, by whom, and whether it was reversed."""
    out: list[Claim] = []
    decisions = [(e, stems(e.name)) for e in reg.entities.values() if e.kind == "decision"]
    if not decisions:
        return out
    by_row: dict[int, str] = {}
    for s in doc.statements:
        if s.row >= 0:
            by_row[s.row] = by_row.get(s.row, "") + " " + s.text
    for i, s in enumerate(doc.statements):
        text = s.text
        if len(text) < 12:
            continue
        under = bool(s.headings and re.search(r"decision|decided|agreed|resolved|outcome", s.headings[-1], re.I))
        ids = set(re.findall(r"\b[A-Z]{1,6}-\d{1,4}(?:-\d{1,4})*\b", text + by_row.get(s.row, "")))
        st = stems(text)
        best, score = None, 0.0
        for e, es in decisions:
            o = 1.0 if e.ids & ids else overlap(es, st) if len(es & st) >= max(2, min(3, len(es))) else 0.0
            if o > score:
                best, score = e, o
        if best is None or score < 0.6:
            continue
        rev = _REVERSE.search(text)
        if rev and _REVERSE.search(best.name) and not best.ids & ids:
            rev = None  # the decision itself is to stop something
        if not (_DECIDE.search(text) or under or rev or re.fullmatch(r"decision|resolution|outcome", s.label.strip(), re.I)):
            continue
        if lx.HEDGE.search(text) and not _DECIDE.search(text):
            continue
        when = s.when or reader.row_when.get(s.row) or doc.when
        ref = when or EPOCH

        def claim(
            a: int,
            b: int,
            attr: str,
            value: v.Value,
            s: Statement = s,
            e_id: str = best.id,
            when: date | None = when,
            rev: bool = bool(rev),
        ) -> Claim:
            ra, rb = s.piece.raw_span(a, b)
            return Claim(
                doc.path, s.line, ra, rb, attr, value, (e_id,), "named", ASSERTED, when, 3, rev, True,
                quote=s.text, shown=s.text[a:b][:60], block=s.block,
            )  # fmt: skip

        if rev:
            out.append(claim(rev.start(), rev.end(), "status", v.Text(rev.group(0), "ended", "status")))
            continue
        said = r"(?:decided|decision|agreed|approved|signed off)(?: \w+){0,2}\s*(?:on|:)?\s*$"
        dates = [m for m in v.find_dates(text, ref) if re.search(said, text[: m.start], re.I)]
        d = dates[0].value if dates else v.DateRange(ref, ref) if when else None
        if d is not None:
            out.append(claim(0, len(text), "decided_on", d))
        out.append(claim(0, len(text), "status", v.Text("decided", "active", "status")))
        named = False
        for r in reader.refs[i]:
            if r.kind != "person" or len({reg.rep(x) for x in r.ids}) != 1:
                continue
            tail, head = text[r.end : r.end + 70], text[max(0, r.start - 30) : r.start]
            if _APPROVES.match(tail) or re.search(r"\b(?:by|decided by|approved by|call by|owner:?)\s*$|\(\s*$", head, re.I):
                out.append(claim(r.start, r.end, "decided_by", reader.person(r, text)))
                named = True
        for j in range(i + 1, min(i + 3, len(doc.statements))):  # "... in one calendar. Mara approved."
            nxt = doc.statements[j]
            if named or nxt.block != s.block:
                break
            for r in reader.refs[j]:
                if r.kind == "person" and len({reg.rep(x) for x in r.ids}) == 1 and _APPROVES.match(nxt.text[r.end :]):
                    out.append(claim(r.start, r.end, "decided_by", reader.person(r, nxt.text), s=nxt))
                    named = True
    return out


def same_name(a: str, b: str) -> bool:
    """Two people's names as written: equal, or a surname with an initial or a first name alone."""
    x, y = core(a), core(b)
    if not x or not y:
        return False
    if x == y:
        return True
    short, long = (x, y) if len(x) < len(y) else (y, x)
    if len(short) == 1:
        return short[0] in (long[0], long[-1])
    return short[-1] == long[-1] and short[0][0] == long[0][0] and (len(short[0]) == 1 or len(long[0]) == 1)
