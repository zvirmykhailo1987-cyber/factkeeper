# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Code decides how much of a model's reading is believed.

A model says: these words on the page, this kind of fact, this verdict, these lines of these sources, this value. Each
part is checked against the files:

- the words must stand in the statement they are said to be in, whole: not "8,000" out of "48,000";
- every quote must stand on the line it names, in a passage the model was shown; a quote that does not is thrown away;
- the value the sources give must be a whole value of a quote that stood the test, with its unit, currency and period,
  and a value that can be parsed is compared by the same code that compares values for the rules;
- the LINE must be about the same subject, not only the passage: the nearest name before the value, the label of the
  line, the heading above it;
- a value that the line denies, makes depend on something, only bounds, only quotes or calls past settles nothing, and
  neither does one in a file that calls itself a draft, or before a line that takes it back (``modality``);
- where code can tell what kind of fact it is, the model's word for it does not count;
- which source is newer, and which outranks which, comes from the files: dates, kinds, and the words that make a change.

What fails becomes a question for a person or is dropped, with the reason kept. A reading never removes or weakens what
the rules found (``reading.merge``). Nothing here calls a model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from factkeeper import lexicon as lx
from factkeeper import modality
from factkeeper import values as v
from factkeeper.check import PEOPLE_ATTRS, STAGE, Analysis, Evidence, Finding, Question, same, told, was
from factkeeper.documents import Doc
from factkeeper.entities import core, tokens
from factkeeper.extract import ASSERTED, AUTHORITY, EPOCH, HISTORIC, PROPOSED, Claim, Reader, same_name, stems
from factkeeper.passages import Batch, Library, Unit, kinds

VERDICTS = ("supported", "contradicted", "stale", "unsupported", "not_a_fact", "unclear")
KIN = (
    {"value", "rate"}, {"value", "budget"}, {"start", "signed"}, {"end", "renewal"}, {"delivery", "end"}, {"end", "notice_by"}, {"renewal", "notice_by"},
    {"owner", "producer"}, {"delivery", "launch"}, {"owner", "contact"}, {"end", "term"}, {"start", "term"}, {"decided_by", "owner"},
)  # fmt: skip
TYPED = {
    "money": v.Money,
    "date": v.DateRange,
    "duration": v.Duration,
    "percent": v.Percent,
    "count": v.Count,
}


@dataclass
class Quote:
    """A quotation that stands where it was said to stand."""

    doc: str
    line: int
    text: str  # as quoted
    sentence: str  # the whole line
    when: date | None
    authority: int
    changes: bool  # words of a change or an agreement around it
    offer: bool  # a question, an offer, a draft: it settles nothing
    value: v.Value | None = None
    shown: str = ""
    start: int = 0
    end: int = 0
    weak: str = ""  # why it settles nothing
    row: str = ""  # the cell or the line it was judged in


@dataclass
class Reading:
    """One statement as a model read it and as far as code confirms it."""

    unit: Unit
    words: str
    kind: str
    verdict: str  # supported, contradicted, stale, unsupported, question
    start: int
    end: int
    why: str
    quotes: list[Quote] = field(default_factory=list)
    value: v.Value | None = None  # on the page
    correct: v.Value | None = None
    correct_shown: str = ""
    entity: str = ""
    current: Quote | None = None


@dataclass
class Dropped:
    page: str
    unit: str
    why: str


# ── comparing texts ────────────────────────────────────────────────────────────────────────────

_SAME = str.maketrans({"“": '"', "”": '"', "„": '"', "’": "'", "‘": "'", "–": "-", "—": "-", " ": " ", " ": " "})


def flat(text: str) -> str:
    """The same words, whatever the typographic quotes, dashes, spaces and Markdown marks."""
    return " ".join(re.sub(r"[*_`]+|^\s*(?:>\s*)+", " ", text.translate(_SAME)).split())


def plain(text: str) -> str:
    return flat(text).lower()


def whole(text: str, value: str) -> tuple[int, int] | None:
    """Where the value stands in the text as a whole: not inside a longer number or word. Both are made flat first."""
    t, want = flat(text), flat(value)
    if not re.search(r"\w", want):
        return None
    lead = r"(?<!\d[.,'])(?<!\w)" if re.match(r"\w", want) else ""
    if re.match(r"\d", want):
        lead += r"(?<!\d[ ](?=\d{3}\b))(?<!\d-)(?<!\d/)"
    tail = r"(?!\w)(?![.,']\d)" if re.search(r"\w$", want) else ""
    if re.search(r"\d$", want):
        tail += r"(?!\s?(?:k|m|mn|bn|million|thousand)\b)(?![ ]\d{3}\b)(?!-\d)(?!/\d)"
    m = re.search(lead + re.escape(want) + tail, t, re.I)
    return (m.start(), m.end()) if m else None


def digits(text: str) -> str:
    return re.sub(r"\D", "", text)


class Checker:
    def __init__(self, a: Analysis, lib: Library) -> None:
        self.a, self.lib, self.reg = a, lib, a.registry
        self.day_first = bool(getattr(a.cfg, "day_first", True))
        self.readers: dict[str, Reader] = {}
        self._common: set[str] | None = None
        self._void: dict[str, bool] = {}

    # ── parts ──
    def quote(self, batch: Batch, names: dict[str, str], raw: Any) -> Quote | None:
        if not isinstance(raw, dict):
            return None
        doc, line, text = names.get(str(raw.get("source"))), raw.get("line"), str(raw.get("text", ""))
        if doc is None or not isinstance(line, int) or isinstance(line, bool):
            return None
        shown = [t for p in batch.passages if p.doc == doc for n, t in p.lines if n == line]
        want = plain(text)
        if len(want) < 3 or not re.search(r"\w", want):
            return None
        hit = next((t for t in shown if want in plain(t)), None)
        if hit is None or (len(want) < 8 and want != plain(hit) and not _cell(hit, want)):
            return None
        d = self.a.docs[doc]
        when, auth, offer = d.when, AUTHORITY[d.kind], False
        for s in d.statements:
            if s.line == line and (s.text in hit or want in plain(s.text) or plain(s.text) in want):
                when = s.when or self.reader(d).row_when.get(s.row) or d.when
                break
        if lx.ASSERT.search(hit) and d.kind in ("email", "meeting"):
            auth = 3
        p = next((p for p in batch.passages if p.doc == doc and any(n == line for n, _ in p.lines)), None)
        changes = bool(lx.CHANGE.search(hit) or (p is not None and lx.CHANGE.search(p.title)))
        return Quote(doc, line, text, hit, when, auth, changes, offer)

    def settle(self, r: Reading, q: Quote, value: str) -> str:
        """Why the line does not settle the value; '' when it does. Judged in the line, never in the passage."""
        d = self.a.docs[q.doc]
        line = flat(q.sentence)
        place = whole(line, value)
        if place is None or whole(q.text, value) is None:
            return "the value cannot be read from the quotes"
        cell = line
        if "; " in line and d.kind == "crm":  # a row: judge the cell
            a = line.rfind("; ", 0, place[0]) + 2 if "; " in line[: place[0]] else 0
            z = line.find("; ", place[1])
            cell = line[a : z if z >= 0 else len(line)]
            place = (place[0] - a, place[1] - a)
        q.row = cell
        paper = d.kind in ("contract", "amendment")
        if why := self.about(r, q, line):
            return why
        if self._voided(d):
            return "the quoted file calls itself a draft or not agreed"
        if not paper and modality.taken_back([x for n, x in self._lines(d) if q.line < n <= q.line + 6]):
            return "a line soon after takes the quoted line back"
        why = modality.why_not(cell, *place, r.kind, paper)
        if why:
            return f"in the quoted line the value is {why}"
        for m in v.find_all(cell, q.when or d.when or EPOCH, self.day_first):
            if m.start < place[1] and place[0] < m.end and m.spread:
                return "in the quoted line the value is one end of a range"
            if m.start <= place[0] and place[1] <= m.end and digits(cell[m.start : m.end]) != digits(value):
                return "the value is only part of a longer one"
        read = [c for c in self.a.claims.get(q.doc, []) if c.line == q.line and _same_words(c.shown, value)]
        st = next((s for s in d.statements if s.line == q.line and value and whole(s.text, value)), None)
        if st is not None and st.quoted and not any(c.mode == ASSERTED for c in read):
            return "the quoted line is itself quoted from an older mail"
        if read and not any(c.mode == ASSERTED for c in read):
            q.offer = all(c.mode == PROPOSED for c in read)
            return (
                "the quoted line is an offer or a question, not a fact"
                if q.offer
                else "the rules read the quoted value as denied or past"
            )
        if read:
            q.when = max((c.when for c in read if c.mode == ASSERTED and c.when), default=q.when)
        elif not paper and d.kind != "crm":
            a, z = modality.clause(cell, *place, commas=False)
            part = cell[a : z + 1]
            if lx.QUESTION.search(part.strip()) or (lx.HEDGE.search(part) and not lx.ASSERT.search(part)):
                q.offer = True
                return "the quoted line is an offer or a question, not a fact"
        if paper and self.reader(d).draft:
            return "the quoted line is an offer or a question, not a fact"
        return ""

    def _lines(self, d: Doc) -> list[tuple[int, str]]:
        return [(n, x) for n, x in enumerate(d.raw.split("\n"), start=1) if x.strip()]

    def _voided(self, d: Doc) -> bool:
        if d.path not in self._void:
            head = "" if d.kind == "crm" else d.raw[:300] if d.kind != "email" else ""
            self._void[d.path] = modality.void(d.title if d.kind != "crm" else "", head)
        return self._void[d.path]

    # ── whose line is it? ──
    def _names(self, text: str) -> list[tuple[int, int, frozenset[str], frozenset[str]]]:
        """(start, end, families, deals) of the clients and deals a text names."""
        out = []
        for x in self.reg.mentions(text):
            if x.kind not in ("org", "deal"):
                continue
            reps = {self.reg.rep(i) for i in x.ids}
            fams = frozenset(self.reg.family(i) if i in self.reg.entities else i for i in reps)
            out.append(
                (x.start, x.end, fams, frozenset(i for i in reps if i.startswith("deal:")) if len(reps) == 1 else frozenset())
            )
        return sorted(out, key=lambda t: t[0])

    def _generic(self, label: str) -> bool:
        """A label of ordinary words: each is written in lower case somewhere, or the lexicon knows it."""
        if self._common is None:
            self._common = {w for d in self.a.docs.values() for w in re.findall(r"(?<![.\w])[a-z]{3,}\b", d.raw)}
        if lx.label_attr(label) or lx.SKIP_LABELS.match(label):
            return True
        return all(w.lower() in self._common or len(w) < 3 for w in re.findall(r"[^\W\d_]+", label))

    def about(self, r: Reading, q: Quote, line: str) -> str:
        """'' when the line is about what the statement is about; otherwise why not."""
        other = "the quoted line is about something else"
        p = next((p for p in self.lib.passages if p.doc == q.doc and any(n == q.line for n, _ in p.lines)), None)
        if p is None:
            return other
        ours = r.unit.subjects | r.unit.named
        if not ours:  # a rule or a decision: the words of the line itself have to do
            mine = stems(r.unit.text)
            near = " ".join([*(t for n, t in p.lines if q.line - 2 <= n <= q.line)])
            return (
                "" if len(mine & stems(near)) >= max(2, min(3, len(mine) // 2)) else "the quoted passage is about something else"
            )
        firms = {x for x in ours if not x.startswith("person:")}
        if not ((firms or ours) & p.links):
            return "the quoted passage is about something else"
        if not firms:
            return self._about_person(r, q, p, line, {x for x in ours if x.startswith("person:")})
        mine_deals = self._deals(r)
        place = whole(line, q.shown or q.text) or (0, len(line))
        names = self._names(line)

        def fits(n: tuple[int, int, frozenset[str], frozenset[str]]) -> bool:
            return bool(n[2] & firms) and not (n[3] and mine_deals and not n[3] & mine_deals)

        if names and not any(fits(n) for n in names):
            return other
        a, z = modality.clause(line, *place, commas=False) if p.kind != "crm" else (0, len(line))
        here = [n for n in names if a <= n[0] < z]
        if here:
            before = [n for n in here if n[0] <= place[0]]
            after = [n for n in here if n[0] > place[0]]
            if before and not fits(before[-1]) and p.kind != "crm":
                return other
            if not before and after and not fits(after[0]):
                return other
            if p.kind == "crm" and not any(fits(n) for n in here):
                return other
            if (
                after
                and re.match(r"\W{0,2}(?:of|from|at|for|by|with)\W+$", line[place[1] : after[0][0]], re.I)
                and not fits(after[0])
            ):
                return other  # "Paul Reed of Badger Trophy", "75,000 for Badger"
            return ""
        earlier = [n for n in names if n[0] < a]
        if earlier:
            return "" if fits(earlier[-1]) else other
        label = re.match(r"\W{0,6}(?:\d[\d./-]*\W+)?([A-ZÀ-Ž][\w&'.-]*(?:[ ][A-ZÀ-Ž&][\w&'.-]*){1,5})\s*(?::|\s[-–—])\s", line)
        if (
            label
            and not self.reg.mentions(label.group(1))
            and not self._generic(label.group(1))
            and not stems(label.group(1)) <= stems(r.unit.text)  # 'Substantial Completion:' is the page's own label, no party
        ):
            return "the quoted line is headed by a name that is not the subject's"
        for n, t in sorted(p.lines, reverse=True):  # the nearest line above that names somebody
            if n >= q.line:
                continue
            above = self._names(flat(t))
            if above:
                return "" if any(fits(x) for x in above) else other
            head = re.match(r"\s*(?:#{1,6}\s+|\*\*)([A-ZÀ-Ž][\w&'.-]*(?:[ ][A-ZÀ-Ž&][\w&'.-]*){1,5})\W*$", t)
            if head and not self._generic(head.group(1)):
                return "the quoted line stands under a name that is not the subject's"
        return ""

    def _about_person(self, r: Reading, q: Quote, p: Any, line: str, people: set[str]) -> str:
        """A fact about a person: the line, or the nearest one above that names anybody, names this person."""
        for _, t in [(q.line, line), *sorted(((n, t) for n, t in p.lines if n < q.line), reverse=True)]:
            got = {self.reg.rep(i) for x in self.reg.mentions(t) if x.kind == "person" for i in x.ids}
            if got:
                return "" if got & people else "the quoted line is about somebody else"
        return "" if people & p.links else "the quoted line is about somebody else"

    def _deals(self, r: Reading) -> frozenset[str]:
        deals = {d for *_, ds in self._names(flat(r.unit.text)) for d in ds}
        if not deals:
            e = self.reg.page_entity.get(r.unit.page, "")
            deals = {self.reg.rep(e)} if e.startswith("deal:") else set()
        return frozenset(deals)

    def _role(self, r: Reading, q: Quote) -> str:
        """A name in a line is not yet the owner or the contact."""
        if r.kind not in PEOPLE_ATTRS or (r.value is None and not q.text):
            return ""
        if any(c.line == q.line and c.attr == r.kind for c in self.a.claims.get(q.doc, [])):
            return ""
        return (
            ""
            if _CUES[r.kind if r.kind in _CUES else "owner"].search(q.row or q.sentence)
            else "the quoted line does not say what the person is there"
        )

    def reader(self, d: Doc) -> Reader:
        if d.path not in self.readers:
            self.readers[d.path] = Reader(self.reg, d)
        return self.readers[d.path]

    def typed(self, kind: str, text: str, ref: date | None, whole: str = "") -> v.Value | None:
        """The text as a value of that kind, or None when code cannot tell."""
        text = text.strip(" .,;:")
        form = "count" if kind.startswith("count") else lx.LABEL_KIND.get(kind, "")
        if form == "person":
            for r in self.reg.mentions(text):
                ids = {self.reg.rep(x) for x in r.ids}
                if r.kind == "person" and len(ids) == 1:
                    return v.Text(text, ids.pop(), "person")
            return (
                v.Text(text, " ".join(tokens(text)), "person") if re.match(r"[A-ZÀ-Ž]", text) and len(text.split()) <= 4 else None
            )
        if form == "status":
            said = lx.prose_status(text)
            g = said[2] if said else lx.status_of(text)
            return v.Text(text, g, "status") if g else None
        if form == "role":
            return v.Text(text, lx.role_norm(text), "role") if 1 <= len(text.split()) <= 7 else None
        if form == "territory":
            t = lx.regions(text)
            return v.Text(text, t[2]) if t else None
        if form == "exclusivity":
            if lx.NONEXCLUSIVE.search(text) or re.match(r"(?:no|none)\b", text, re.I):
                return v.Text(text, "no")
            return v.Text(text, "yes") if lx.EXCLUSIVE.search(text) or re.match(r"yes\b", text, re.I) else None
        found = v.find_all(text, ref or EPOCH)
        if not form and not found:
            who = [r for r in self.reg.mentions(text) if r.kind == "person" and len({self.reg.rep(x) for x in r.ids}) == 1]
            if who:
                return v.Text(text, self.reg.rep(who[0].ids[0]), "person")
        if form == "count" and not any(m.value.kind == "count" for m in found):
            lead = re.match(r"(\w+(?:[-\s]\w+)?|\d[\d.,]*)\b", text)
            for w in [lead.group(1), lead.group(1).split()[0]] if lead else []:
                n = v.any_number(w)
                if n is not None:
                    return v.Count(n, " ".join(sorted(stems(text[len(w) :]))))
        mine = [m.value for m in found if not form or m.value.kind == form]
        if len({str(x) for x in mine}) == 1:
            return mine[0]
        if not mine and whole and form:  # "57000" in a column called "Price (EUR)"
            near = [m.value for m in v.find_all(whole, ref or EPOCH) if m.value.kind == form and text in whole[m.start : m.end]]
            if len(near) == 1:
                return near[0]
        if not mine and form in ("money", "duration", "percent", "count"):
            n = v.any_number(re.sub(r"[^\d.,'’kKmM ]", "", text).strip())
            unit = re.search(r"\b(day|week|month|year)s?\b", whole, re.I)
            if form == "duration" and unit is None:
                return None
            if n is not None:
                return {
                    "money": v.Money(n, None),
                    "duration": v.Duration(n, unit.group(1).lower() if unit else "day"),
                    "percent": v.Percent(n),
                    "count": v.Count(n, ""),
                }[form]  # type: ignore[return-value]
        return None

    def at(self, doc: str, start: int, end: int) -> Claim | None:
        """What the rules read at this place, if anything."""
        hits = [c for c in self.a.claims.get(doc, []) if c.start < end and start < c.end]
        return max(hits, key=lambda c: c.score, default=None)

    def place(self, doc: str, line: int, text: str) -> tuple[int, int]:
        d = self.a.docs[doc]
        want = text.strip()
        for s in d.statements:
            if s.line == line and (k := s.text.find(want)) >= 0:
                return s.piece.raw_span(k, k + len(want))
        base = sum(len(x) + 1 for x in d.raw.split("\n")[: line - 1])
        k = d.line_text(line).find(want)
        return (base + k, base + k + len(want)) if k >= 0 else (base, base + len(d.line_text(line)))

    # ── one answer ──
    def judge(self, batch: Batch, names: dict[str, str], raw: Any) -> Reading | Dropped | None:
        """None: nothing to say (not a fact). Dropped: the answer does not hold."""
        if not isinstance(raw, dict):
            return Dropped(batch.page, "", "an answer is not an object")
        unit = next((u for u in batch.units if u.id == raw.get("id")), None)
        if unit is None:
            return Dropped(batch.page, str(raw.get("id"))[:20], "there is no such statement")
        verdict, kind = raw.get("verdict"), str(raw.get("kind", "other"))
        if verdict not in VERDICTS:
            return Dropped(batch.page, unit.id, "no valid verdict")
        if verdict == "not_a_fact":
            return None
        if kind not in kinds():
            kind = "other"
        words = str(raw.get("words", "")).strip()
        span = unit.span(words)
        if span is None:
            return Dropped(batch.page, unit.id, "the words are not in the statement")
        doc = self.a.docs[batch.page]
        if whole(unit.text, words) is None:
            return Dropped(batch.page, unit.id, "the words are only part of a longer value")
        mine = self.at(batch.page, *span)
        kind = self._kind(kind, unit, mine, span)
        page_value = self._page_value(kind, words, unit, doc, mine)
        quotes = [q for q in (self.quote(batch, names, x) for x in _list(raw.get("quotes"))[:8]) if q is not None]
        lost = len(_list(raw.get("quotes"))) - len(quotes)
        r = Reading(
            unit, words, kind, "question", span[0], span[1], "", quotes, page_value, entity=self._entity(unit, mine, batch.page)
        )
        if verdict == "unclear":
            r.why = "the model is not sure either"
            return r
        if quotes or verdict in ("unsupported", "supported"):
            if verdict != "supported" and (
                (mine is not None and mine.mode != ASSERTED) or (mine is None and lx.HEDGE.search(self._sentence(unit, span[0])))
            ):
                return None  # the page itself calls it an offer, a plan or the past
            if mine is not None and (wrong := _other_kind(mine, kind)):
                r.why = f"the rules read it as the {wrong} of the page"
                return r
        if not quotes and verdict != "unsupported":
            return Dropped(batch.page, unit.id, "no quote stands where it was said to stand" if lost else "no quote")
        if verdict == "unsupported":
            return self._unsupported(r, batch)
        value = str(raw.get("value", "")).strip()
        if verdict == "supported":
            return self._supported(r, value)
        return self._opposed(r, value, str(verdict))

    def _kind(self, kind: str, unit: Unit, mine: Claim | None, span: tuple[int, int]) -> str:
        """What kind of fact it is, from code where code can tell."""
        told = ""
        if mine is not None and (mine.labelled or mine.score >= 0.8) and not mine.attr.startswith(("other", "@")):
            told = mine.attr.split(":")[0]
        else:
            part = next((s for s in unit.parts if s.piece.pos and s.piece.pos[0] <= span[0] <= s.piece.pos[-1]), None)
            told = (lx.label_attr(part.label) or "").split(":")[0] if part is not None and part.label else ""
        return told if kind == "other" and told in kinds() else kind

    def _sentence(self, unit: Unit, start: int) -> str:
        return next((s.text for s in unit.parts if s.piece.pos and s.piece.pos[0] <= start <= s.piece.pos[-1]), unit.text)

    def _page_value(self, kind: str, words: str, unit: Unit, doc: Doc, mine: Claim | None) -> v.Value | None:
        form = "count" if kind == "count" else lx.LABEL_KIND.get(kind, "")
        if mine is not None and (mine.value.kind == form or _form(mine.value) == form) and digits(mine.shown) == digits(words):
            return mine.value  # with the period and unit of its column
        return self._mention(unit.text, words, form, doc.when) or self.typed(kind, words, doc.when, unit.text)

    def _mention(self, text: str, value: str, form: str, ref: date | None) -> v.Value | None:
        """The value as the whole text gives it: "48,000" in "48,000 USD a month" is dollars, and a month."""
        t = flat(text)
        place = whole(t, value)
        if place is None:
            return None
        got = [
            m.value
            for m in v.find_all(t, ref or EPOCH, self.day_first)
            if m.start < place[1]
            and place[0] < m.end
            and digits(t[m.start : m.end]) == digits(value)
            and (not form or m.value.kind == form)
        ]
        return got[0] if len(got) == 1 else None

    def _entity(self, unit: Unit, mine: Claim | None, page: str) -> str:
        if mine is not None and mine.scope:
            return mine.scope[0]
        named = sorted(unit.named)
        return named[0] if len(named) == 1 else self.reg.page_entity.get(page, "") or (sorted(unit.subjects) or [""])[0]

    def _source_value(self, r: Reading, q: Quote, value: str) -> v.Value | None:
        d = self.a.docs[q.doc]
        mine = [c for c in self.a.claims.get(q.doc, []) if c.line == q.line and value and _same_words(c.shown, value)]
        form = "count" if r.kind == "count" else lx.LABEL_KIND.get(r.kind, "")
        for c in mine:
            if c.value.kind == form or _form(c.value) == form:
                return c.value
        return self._mention(q.row or q.sentence, value, form, q.when or d.when) or self.typed(
            r.kind, value, q.when or d.when, q.row or q.sentence
        )

    def _differs(self, r: Reading, x: v.Value | None) -> bool | None:
        """True: certainly another value. False: the same. None: code cannot tell."""
        if r.value is None or x is None:
            return None
        if isinstance(r.value, v.Count) and isinstance(x, v.Count):
            a, b = set(r.value.unit.split()), set(x.unit.split())
            if not a or not b or stems(r.value.unit) & stems(x.unit) or a & b:
                return r.value.n != x.n
            return None if r.value.n != x.n else False
        if isinstance(r.value, v.Money) and isinstance(x, v.Money) and r.value.period != x.period:
            whole_ = {None, "total"}
            if not {r.value.period, x.period} <= whole_ and r.value.amount == x.amount:
                return None  # the same figure, for a month and in all
        eq = same(self.reg, r.value, x)
        return None if eq is None else not eq

    def _wrong_kind(self, r: Reading, q: Quote, value: str) -> str:
        """The rules clearly read another fact out of the quoted value."""
        for c in self.a.claims.get(q.doc, []):
            if c.line != q.line or not value or not _same_words(c.shown, value):
                continue
            if wrong := _other_kind(c, r.kind, True):
                return f"the quoted line gives this as its {wrong}"
        if isinstance(q.value or self._source_value(r, q, value), v.DateRange) and r.kind not in ("signed", "decided_on"):
            d = self.a.docs[q.doc]
            if _STAMP.match(q.sentence) or (d.statements and any(s.heading and s.line == q.line for s in d.statements)):
                return "the quoted date is only the date of the document"
        return ""

    def _read(self, r: Reading, value: str) -> list[Quote]:
        """The quotes that contain the value, about this subject, not merely offered, with the value parsed."""
        out = []
        for q in r.quotes:
            said = value if value and whole(q.text, value) is not None else self._same_person(r, q.text, value)
            if not said:
                continue
            q.shown = said
            if why := self.settle(r, q, said) or self._wrong_kind(r, q, said) or self._role(r, q):
                q.weak = why
                r.why = r.why or why
                continue
            q.value = self._source_value(r, q, said) or (self._source_value(r, q, value) if said != value else None)
            q.start, q.end = self.place(q.doc, q.line, said)
            out.append(q)
        if not out and not r.why:
            r.why = "the value cannot be read from the quotes"
        return out

    def _same_person(self, r: Reading, text: str, value: str) -> str:
        """The words in the line that name the person the value names, when the line says less ("Pia" for "Lena Brandt"):
        only for people, only when both resolve to one and the same person, and nobody else of that name is known."""
        if r.kind not in PEOPLE_ATTRS or not value:
            return ""
        want = {self.reg.rep(i) for x in self.reg.mentions(value) if x.kind == "person" for i in x.ids}
        if len(want) != 1:
            return ""
        for x in self.reg.mentions(text):
            if x.kind == "person" and {self.reg.rep(i) for i in x.ids} == want:
                return text[x.start : x.end]
        return ""

    def _supported(self, r: Reading, value: str) -> Reading:
        good = self._read(r, value or r.words)
        if not good:
            good = [q for q in self._read(replace(r, why=""), r.words)]
        good = [
            q
            for q in good
            if self._differs(r, q.value) is False or (r.value is None and q.value is None and whole(q.text, r.words))
        ]
        if good:
            newer = self._opposing_claim(r, max(q.when or EPOCH for q in good))
            if newer is None:
                r.verdict, r.why, r.current = "supported", "a source gives the same value", good[0]
                return r
            r.why = "a newer source gives another value"
            return r
        r.why = r.why or "the quotes do not contain the page's value"
        return r

    def _opposing_claim(self, r: Reading, after: date) -> Claim | None:
        """A claim the rules read, newer than the evidence, that gives another value for the same fact."""
        if not r.entity or r.kind == "other" or r.value is None:
            return None
        f = self._fact(r)
        if f is None or f.current is None or (f.current.when or EPOCH) <= after or f.disputed:
            return None
        return f.current if self._differs(r, f.current.value) else None

    def _fact(self, r: Reading) -> Any:
        facts = self.a.facts
        for e in (r.entity, self.reg.family(r.entity) if r.entity in self.reg.entities else r.entity):
            deals = self.reg.deals_of(e) if e.startswith("org:") else []
            for k in (e, *(deals if len(deals) == 1 else [])):
                if (k, r.kind) in facts:
                    return facts[k, r.kind]
        return None

    def _opposed(self, r: Reading, value: str, raw_verdict: str) -> Reading:
        good = self._read(r, value)
        r.correct_shown = value
        opposing = [q for q in good if self._differs(r, q.value) is True]
        if not opposing:
            if any(self._differs(r, q.value) is False for q in good):
                r.why = "the value is the page's own"
            elif good and r.kind != "other" and plain(value) != plain(r.words):
                r.why = "a source words it differently; code cannot compare the two"
            elif good:
                r.why = "the two texts differ, but code cannot compare them"
            return r
        cur = max(opposing, key=lambda q: (q.when or EPOCH, q.authority))
        if (
            isinstance(r.value, v.Money)
            and isinstance(cur.value, v.Money)
            and r.value.amount == cur.value.amount
            and r.value.currency in (None, cur.value.currency)
        ):
            r.why = "the same amount, said for another period"
            return r
        support = [q for q in r.quotes if q is not cur and self._gives(r, q)]
        if r.kind == "other" and not _same_thing(r, cur, 1 if support else 2):
            r.why = "the two values may be about different things"
            return r
        claims = self._claims_for(r)
        older = [(q.when, q.authority) for q in support] + [
            (c.when, c.authority) for c in claims if c.doc != cur.doc or c.line != cur.line
        ]
        older += self._older(r, cur, raw_verdict)
        replaced = self._replaces(r, cur) or any(c.doc == cur.doc and c.line == cur.line for c in claims)
        if any(w is not None and cur.when is not None and w > cur.when and a >= min(3, cur.authority) for w, a in older):
            r.why = "a newer source agrees with the page"
            return r
        late = self._opposing_claim(r, cur.when or EPOCH)
        if late is not None and late.doc != cur.doc and cur.value is not None and same(self.reg, late.value, cur.value) is False:
            r.why = "a newer source gives a third value"
            return r
        r.current, r.correct = cur, cur.value
        if older:
            top = max(a for _, a in older)
            moving = cur.changes or replaced or r.kind in PEOPLE_ATTRS or r.kind in ("status", "role")
            if cur.authority < 3 and cur.authority < top and not moving:
                r.why = "a remark in passing differs from a source that outranks it"
                return r
            undated = any(w is None for w, _ in older) and not moving
            if cur.when is None or undated or any(w is not None and w >= cur.when for w, _ in older):
                r.why = "the sources disagree and their dates do not settle it"
                return r
            r.verdict, r.why = "stale", "an older source agrees with the page, a newer one changes it"
            return r
        if replaced:
            r.verdict, r.why = "stale", "the source itself says that it replaces the page's value"
            return r
        if _earlier_stage(r):
            r.verdict, r.why = "stale", "it has moved on since: an earlier stage"
            return r
        r.verdict, r.why = "contradicted", "a source gives another value, none gives the page's"
        return r

    def _gives(self, r: Reading, q: Quote) -> bool:
        """The line gives, or once gave, the page's own value for this subject."""
        line = flat(q.sentence)
        for m in v.find_all(line, q.when or EPOCH, self.day_first):
            if r.value is None or isinstance(r.value, v.Text) or same(self.reg, r.value, m.value) is not True:
                continue
            q.shown = line[m.start : m.end]
            why = self.about(r, q, line) or modality.why_not(
                line, m.start, m.end, r.kind, self.a.docs[q.doc].kind in ("contract", "amendment")
            )
            if why in ("", "called past") and not self._voided(self.a.docs[q.doc]):
                return True
        if r.value is None or isinstance(r.value, v.Text):
            at = whole(line, r.words)
            if at and whole(q.text, r.words):
                q.shown = r.words
                return not self.about(r, q, line) and modality.why_not(line, *at, r.kind) in ("", "called past")
        return False

    def _older(self, r: Reading, cur: Quote, raw_verdict: str) -> list[tuple[date | None, int]]:
        """The model says stale but quotes no older line: code looks for one about the subject that gives the page's value.
        The words around it have to be about the same thing, or the rules have to read the same fact there."""
        out: list[tuple[date | None, int]] = []
        if raw_verdict != "stale" or cur.when is None:
            return out
        names = {t for x in r.unit.subjects for t in tokens(x.split(":", 1)[-1])}
        mine = {x for x in stems(r.unit.text) if x not in names}
        for i in sorted(self.lib.about(r.unit.subjects)):
            p = self.lib.passages[i]
            d = self.a.docs[p.doc]
            if p.when is None or p.when >= cur.when or d.role != "source":
                continue
            for n, t in p.lines:
                if not self._occurs(r, t, p.when) or self.about(r, Quote(p.doc, n, t, t, p.when, 0, False, False), flat(t)):
                    continue
                read = [c for c in self.a.claims.get(p.doc, []) if c.line == n and self._differs(r, c.value) is False]
                same_fact = any(c.attr.split(":")[0] == r.kind.split(":")[0] and c.mode in (ASSERTED, HISTORIC) for c in read)
                named = [c for c in read if not c.attr.startswith("other")]
                if same_fact or (not named and mine & stems(t) and not lx.HEDGE.search(t) and not lx.QUESTION.search(t)):
                    out.append((p.when, AUTHORITY[d.kind]))
        return out

    def _replaces(self, r: Reading, q: Quote) -> bool:
        """'now 21k a year, up from 18.5k': the same line gives the page's value as the old one."""
        if r.value is None or not (lx.CHANGE.search(q.sentence) or _OLD.search(q.sentence)):
            return False
        if isinstance(r.value, v.Text):  # 'Head of Accounts from 1 November (so far client services lead)'
            line = flat(q.sentence)
            at = whole(line, r.words)
            return at is not None and bool(_OLD.search(line[max(0, at[0] - 30) : at[0]]))
        return any(
            same(self.reg, r.value, m.value) is True and q.value is not None and same(self.reg, q.value, m.value) is False
            for m in v.find_all(q.sentence, q.when or EPOCH)
        )

    def _claims_for(self, r: Reading) -> list[Claim]:
        """Claims the rules read in the sources that give the page's value for this fact."""
        f = self._fact(r)
        if f is None or r.value is None:
            return []
        out = [c for c in f.claims if c.mode in (ASSERTED, HISTORIC) and self._differs(r, c.value) is False and c.when]
        out += [
            c
            for c in f.claims
            if c.when and any(self._differs(r, o) is False or was(self.reg, r.value, o) is True for o in c.old)
        ]
        return out

    def _unsupported(self, r: Reading, batch: Batch) -> Reading:
        """A finding only when everything about the subject was shown, the value occurs nowhere, and the rules agree."""
        r.why = "no source was found for it"
        if r.kind == "other" or r.value is None:
            r.why = "no source was found, and code cannot tell what the value is"
            return r
        if not batch.covered.get(r.unit.id):
            r.why = "no source was found, but not every source about the subject could be read"
            return r
        mine = [x for x in self.a.verdicts if x.claim.doc == batch.page and x.claim.start < r.end and r.start < x.claim.end]
        if any(x.verdict in ("supported", "weak", "contradicted", "stale", "unsure") for x in mine):
            r.why = "the rules do find a source for it"
            return r
        if not mine and not isinstance(r.value, v.Text):
            r.why = "no source was found, and the rules could not read the statement"
            return r
        near = {i for _, i in self.lib.rank(f"{r.unit.under} {r.unit.text}", self.a.docs[batch.page].when, r.unit.subjects)[:10]}
        for i in near | self.lib.about(r.unit.subjects):
            p = self.lib.passages[i]
            if self._occurs(r, " ".join(t for _, t in p.lines), p.when):
                r.why = "the value does occur in a source about the subject"
                return r
        r.verdict, r.why = "unsupported", "every source about the subject was read and none gives it"
        return r

    def _occurs(self, r: Reading, text: str, when: date | None) -> bool:
        if whole(text, r.words):
            return True
        if isinstance(r.value, v.Text):
            if r.value.of == "person":
                return any(
                    same_name(r.words, text[m.start : m.end]) for m in self.reg.mentions(text) if m.kind == "person"
                ) or core(r.words)[-1] in tokens(text)
            return False
        return any(
            same(self.reg, r.value, m.value) is True for m in v.find_all(text[:2000], when or EPOCH) if r.value is not None
        )

    # ── as findings ──
    def result(self, r: Reading) -> Finding | Question | None:
        d = self.a.docs[r.unit.page]
        sentence = next(
            (s.text for s in r.unit.parts if s.piece.pos and s.piece.pos[0] <= r.start <= s.piece.pos[-1]), r.unit.text
        )
        attr = r.kind if not r.kind.startswith("count") else f"count:{r.value.unit}" if isinstance(r.value, v.Count) else "count:"
        ev = self._all(r)
        name = self.reg.entities[r.entity].name if r.entity in self.reg.entities else d.title
        if r.verdict == "supported":
            return None
        mine = Claim(
            d.path, d.line_of(r.start), r.start, r.end, attr, r.value or v.Text(r.words, plain(r.words), ""), (r.entity,) if r.entity else (), "read",
            ASSERTED, d.when, 0, score=0.6, quote=sentence, shown=r.words,
        )  # fmt: skip
        if r.verdict == "question":
            return Question(
                d.path,
                d.line_of(r.start),
                r.entity,
                attr,
                r.words,
                sentence,
                r.why,
                ev,
                self._access(d, ev),
                mine,
                "reading",
                "model",
            )
        if r.verdict == "unsupported":
            return Finding(
                "unsupported", d.path, mine.line, r.start, r.end, r.entity, attr, r.words, sentence, f"{name}: no source for {lx.name_of(attr)} {r.words}",
                "Every source about the subject was read by a model and searched by code; none gives it.", ev, [], 0.7, self._access(d, ev), None, "", mine, None, "rules and model",
            )  # fmt: skip
        cur = r.current
        if cur is None or r.correct is None:
            return None
        other = Claim(
            cur.doc, cur.line, cur.start, cur.end, attr, r.correct, mine.scope, "read", ASSERTED, cur.when, cur.authority, score=0.6, quote=cur.sentence, shown=cur.shown,
        )  # fmt: skip
        title = f"{name}: {lx.name_of(attr)} is {told(other)}, the page says {' '.join(r.words.split())[:70]}"
        detail = f"Read by a model; the quotes were found where it says and the values compared by code: {r.why}."
        return Finding(
            r.verdict, d.path, mine.line, r.start, r.end, r.entity, attr, r.words, sentence, title, detail, ev, [], 0.7, self._access(d, ev), r.correct, cur.shown, mine, other, "model, checked",
        )  # fmt: skip

    def _all(self, r: Reading) -> list[Evidence]:
        order = ([r.current] if r.current else []) + [q for q in r.quotes if q is not r.current]
        return [self.evidence(q, "current" if q is r.current else "proposed" if q.offer else "related") for q in order[:4]]

    def evidence(self, q: Quote, relation: str) -> Evidence:
        if q.end <= q.start:
            q.start, q.end = self.place(q.doc, q.line, q.text)
        kind = self.a.docs[q.doc].kind
        return Evidence(q.doc, q.line, q.sentence, q.shown or q.text, q.when, kind, relation, q.start, q.end, q.shown or q.text)

    def _access(self, d: Doc, ev: list[Evidence]) -> str:
        levels = [d.access, *[self.a.docs[e.doc].access for e in ev]]
        return "confidential" if "confidential" in levels else "internal" if "internal" in levels else "public"


def _form(x: v.Value) -> str:
    return {"person": "person", "status": "status", "role": "role"}.get(x.of, "") if isinstance(x, v.Text) else x.kind


_STAMP = re.compile(
    r"\W*(?:date|sent|from|to|subject|datum|updated|last \w+)\s*:|\W*(?:on|am|le)\b.{4,60}\b(?:wrote|schrieb|a écrit)\s*:?|#{1,6}\s|\W*(?:minutes|weekly|call|meeting|monday|notes?)\b[^.]{0,60}$",
    re.I,
)


def _other_kind(c: Claim, kind: str, strict: bool = False) -> str:
    """The rules clearly read another kind of fact here. ``strict``: a kind that nobody can name is another one too."""
    attr, kind = c.attr.split(":")[0], kind.split(":")[0]
    if attr in ("other", kind) or attr.startswith("@") or (kind == "other" and not strict):
        return ""
    if (c.score < 0.6 and not c.labelled) or any({attr, kind} <= k for k in KIN if "other" not in k):
        return ""
    return lx.name_of(c.attr)


def _same_words(a: str, b: str) -> bool:
    """One is the other, with or without its unit, but with the same figures."""
    x, y = plain(a), plain(b)
    return bool(x and y) and digits(x) == digits(y) and (whole(x, y) is not None or whole(y, x) is not None)


_CUES = {
    "owner": re.compile(
        r"\b(?:own(?:s|er|ed)?|lead(?:s|ing)?|manag\w+|handl\w+|look(?:s|ing)? after|run(?:s|ning)?|responsible|tak(?:e|es|ing|en) over|took over|hand(?:s|ed|ing)? (?:it |this )?(?:over|to)|in charge|account (?:director|manager|lead|handler)|on our side|for us|moves? to|passes? to|producer|partner)\b",
        re.I,
    ),
    "contact": re.compile(
        r"\b(?:contact\w*|speak|talk|write|reach|call|point of contact|account|their (?:side|end|new|main)|tak(?:e|es|ing|en) over|took over|replac\w+|succe\w+|responsible|lead|liaison|main person|day[- ]to[- ]day)\b",
        re.I,
    ),
    "producer": re.compile(r"\bproduc\w+|\bruns?\b|\btak(?:e|es|ing|en) over\b", re.I),
    "signatory": re.compile(r"\bsign\w*", re.I),
    "decided_by": re.compile(r"\b(?:decid\w+|decision|approv\w+|agreed|signed off|resolved)\b", re.I),
}


def _list(x: Any) -> list[Any]:
    return x if isinstance(x, list) else []


def _cell(line: str, want: str) -> bool:
    """A short quote is accepted when it is the whole content of a cell or field."""
    return any(plain(x.split(":", 1)[-1]) == want for x in re.split(r";\s", line))


def _same_thing(r: Reading, q: Quote, least: int) -> bool:
    """For a fact without a name: the words around the two values have something in common besides names and numbers."""
    names = {t for x in r.unit.subjects for t in tokens(x.split(":", 1)[-1])}
    a = {x for x in stems(r.unit.text) if x not in names}
    return len(a & stems(q.sentence)) >= least


def _earlier_stage(r: Reading) -> bool:
    return (
        r.kind == "status"
        and isinstance(r.value, v.Text)
        and isinstance(r.correct, v.Text)
        and STAGE.get(r.value.norm, 9) < STAGE.get(r.correct.norm, 0)
    )


_OLD = re.compile(
    r"\b(?:instead of|rather than|up from|down from|old one|was|were|formerly|previously|not|so far|until now|up to now|hitherto)\b",
    re.I,
)
