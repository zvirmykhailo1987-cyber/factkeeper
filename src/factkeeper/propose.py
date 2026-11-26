# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Corrections as exact edits of the page file, written the way the page writes things.

A proposal never touches anything but the characters it is about, keeps the page's own format ('€48k' becomes
'€52k', '31.03.2027' becomes '30.09.2027') and is refused when it would copy a confidential source into a page more
people can read. Every proposal is read back before it is shown: the edited page must give exactly the proposed value
at that place, or there is no proposal. Nothing here writes: ``store`` does, and only after a person accepts.
"""

from __future__ import annotations

import difflib
import hashlib
import html
import posixpath
import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from factkeeper import documents
from factkeeper import lexicon as lx
from factkeeper import values as v
from factkeeper.check import RANK, Analysis, Finding, same
from factkeeper.documents import Doc
from factkeeper.entities import Registry
from factkeeper.extract import EPOCH, Claim, Reader

STATUS_WORD = {
    "active": "active",
    "paused": "on hold",
    "ended": "ended",
    "negotiating": "in negotiation",
    "lead": "lead",
    "lost": "lost",
}


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    new: str


@dataclass
class Proposal:
    id: str
    label: str
    path: str
    edits: list[Edit]
    note: str = ""
    quotes: list[str] = field(default_factory=list)
    told: set[str] = field(default_factory=set)  # files whose text, name or existence the new text gives away

    def digest(self, raw: str) -> str:
        """Of what would be on disk: what is accepted must be what was shown."""
        return hashlib.sha256(self.apply(raw).encode("utf-8", "surrogatepass")).hexdigest()

    def apply(self, raw: str) -> str:
        out = raw
        for e in sorted(self.edits, key=lambda e: -e.start):
            out = out[: e.start] + e.new + out[e.end :]
        return out

    def diff(self, raw: str, context: int = 2) -> list[tuple[str, str]]:
        """[(kind, line)] with kind ' ', '-', '+', '@'."""
        a, b = raw.split("\n"), self.apply(raw).split("\n")
        out: list[tuple[str, str]] = []
        for i, line in enumerate(difflib.unified_diff(a, b, lineterm="", n=context)):
            if i < 2:
                continue
            out.append(("@" if line.startswith("@@") else line[:1], line if line.startswith("@@") else line[1:].rstrip("\r")))
        return _shorten(out)


def _shorten(lines: list[tuple[str, str]], keep: int = 70) -> list[tuple[str, str]]:
    """An exported HTML page is one long line: show the part that changes."""
    out = list(lines)
    for i, (kind, text) in enumerate(lines):
        if len(text) <= 240:
            continue
        pair = next((t for k, t in lines[max(0, i - 2) : i + 3] if k in "+-" and k != kind), "") if kind in "+-" else ""
        if not pair:
            out[i] = (kind, text[: 2 * keep] + " …")
            continue
        a = 0
        while a < min(len(text), len(pair)) and text[a] == pair[a]:
            a += 1
        z = 0
        while z < min(len(text), len(pair)) - a and text[-1 - z] == pair[-1 - z]:
            z += 1
        s, e = max(0, a - keep), min(len(text), len(text) - z + keep)
        out[i] = (kind, ("… " if s else "") + text[s:e] + (" …" if e < len(text) else ""))
    return out


class Blocked(ValueError):
    """Why no correction is proposed."""


# ── writing a value in the page's own style ────────────────────────────────────────────────────


def like_money(old: str, was: v.Money, new: v.Money, source: str) -> str:
    amount = new.amount
    if was.period in v.PERIOD_MONTHS and new.period in v.PERIOD_MONTHS and was.period != new.period:
        amount = amount * v.PERIOD_MONTHS[was.period] / v.PERIOD_MONTHS[new.period]
    elif was.period and new.period and was.period != new.period:
        return source
    if was.currency and new.currency and was.currency != new.currency:
        return source
    m = re.search(r"\d[\d.,'’   ]*\d|\d", old)
    if m is None or amount != amount.quantize(Decimal("0.01")):
        return v.Money(amount, new.currency or was.currency).shown() if m is None else source
    num, tail = m.group(0), old[m.end() :]
    mult = re.match(r"\s?(?:(k|mn|mm|mio|mil|m|bn|tsd|thousand|grand|million|billion)\b|(k|t)(?=eur|€))", tail, re.I)
    if mult:
        scale = Decimal(v._MULT.get((mult.group(1) or "k").lower(), 1000))
        short = (amount / scale).normalize()
        if -short.as_tuple().exponent <= 2:  # type: ignore[operator]
            text = f"{short:f}"
            return old[: m.start()] + (text.replace(".", ",") if "," in num else text) + tail
        if mult.group(2):  # kEUR, TEUR
            return source
        tail = tail[mult.end() :]
        num = "1,000"
    cents = re.search(r"[.,]\d{2}$", num)
    body = num[: cents.start()] if cents else num
    sep = next((c for c in (",", ".", " ", " ", " ", "'", "’") if c in body), "")
    whole = int(amount)
    frac = f"{amount - whole:.2f}"[2:]
    text = f"{whole:,}".replace(",", sep) if sep else f"{whole}"
    if cents or frac != "00":
        dec = cents.group(0)[0] if cents else ("," if sep == "." else ".")
        text += dec + frac
    return old[: m.start()] + text + tail


_MON = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def like_date(old: str, new: v.DateRange, day_first: bool = True) -> str:
    if new.lo != new.hi:
        return new.shown()
    d = new.lo
    full = _MON[d.month - 1]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", old):
        return d.isoformat()
    if m := re.fullmatch(r"(\d{1,2})([./-])(\d{1,2})\2(\d{4}|\d{2})", old):
        pad = (
            len(m.group(1)) == 2
            and len(m.group(3)) == 2
            and (m.group(1)[0] == "0" or m.group(3)[0] == "0" or (int(m.group(1)) > 9 and int(m.group(3)) > 9))
        )
        y = str(d.year) if len(m.group(4)) == 4 else f"{d.year % 100:02d}"
        s, a, b = m.group(2), int(m.group(1)), int(m.group(3))
        one, two = (d.day, d.month) if a > 12 or (b <= 12 and day_first) else (d.month, d.day)  # in the order the page uses
        return f"{one:02d}{s}{two:02d}{s}{y}" if pad else f"{one}{s}{two}{s}{y}"
    short = bool(re.search(r"\b(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\b", old))
    mon = full[:3] if short else full
    y2 = re.search(r"\s(\d{2})$", old)
    year = f"{d.year % 100:02d}" if y2 and not re.search(r"\d{4}", old) else str(d.year)
    if re.match(r"[A-Z][a-z]+\.?\s+\d{1,2}", old):
        return f"{mon} {d.day}, {year}"
    if re.match(r"\d{1,2}(?:st|nd|rd|th)", old):
        suf = "th" if 10 <= d.day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(d.day % 10, "th")
        return f"{d.day}{suf} {'of ' if ' of ' in old else ''}{mon} {year}"
    return f"{d.day} {mon} {year}"


def like_number(old: str, n: Decimal) -> str:
    text = f"{n:,.0f}" if n == n.to_integral_value() and "," in old else f"{n.normalize():f}"
    m = re.search(r"\d[\d.,]*\d|\d", old)
    if m:
        return old[: m.start()] + text + old[m.end() :]
    w = re.match(v.WORD_NUMBER, old, re.I)
    return text + old[w.end() :] if w else text


def like_word(old: str, new: str) -> str:
    if old[:1].isupper():
        return new[:1].upper() + new[1:]
    return new[:1].lower() + new[1:] if old[:1].islower() and not re.search(r"[A-Z]", new[1:]) else new


def rendered(c: Claim, new: v.Value, shown: str, names: dict[str, str], day_first: bool = True) -> str:
    """``new`` in the style of what the page says now."""
    old, was = c.shown, c.value
    if isinstance(new, v.Money) and isinstance(was, v.Money):
        return like_money(old, was, new, shown)
    if isinstance(new, v.DateRange):
        return like_date(old.strip(), new, day_first)
    if isinstance(new, v.Duration):
        if isinstance(was, v.Duration) and re.match(r"\s*(?:net|N)", old):
            return re.sub(r"\d+", f"{new.days:.0f}", old, count=1)
        return (
            new.shown()
            if re.search(r"[A-Za-z]", old)
            else f"{(new.days if isinstance(was, v.Duration) and was.unit == 'day' else new.n):.0f}"
        )
    if isinstance(new, v.Percent | v.Count):
        return like_number(old, new.n)
    assert isinstance(new, v.Text)
    if new.of == "person":
        return names.get(new.norm, shown.strip())
    if new.of == "status":
        return like_word(old, STATUS_WORD.get(new.norm, shown))
    if c.attr == "exclusivity":
        return like_word(old, "exclusive" if new.norm == "yes" else "non-exclusive")
    if c.attr == "territory":
        return like_word(old, shown) if old[:1].islower() else shown
    return like_word(old, shown.strip(" ."))


def safe(doc: Doc, raw_at: int, text: str) -> str:
    """The text as it must be written at this place of this file, or Blocked."""
    if "\n" in text or "\r" in text:
        raise Blocked("The new value spans several lines: correct it by hand.")
    if doc.path.lower().endswith((".html", ".htm")):
        return html.escape(text, quote=False)
    if doc.path.lower().endswith(".csv"):
        if re.match(r"[=+\-@\t]", text) and not re.fullmatch(r"-?\d[\d.,]*", text):
            raise Blocked("The new value starts with a character a spreadsheet would read as a formula.")
        quoted = doc.raw[:raw_at].rfind('"') > doc.raw[:raw_at].rfind("\n") and doc.raw[raw_at - 1 : raw_at] == '"'
        if re.search(r'[,;"\t]', text) and not quoted:
            return '"' + text.replace('"', '""') + '"'
        return text.replace('"', '""') if quoted else text
    if re.search(r"[|]", text) and "|" in doc.raw[doc.raw.rfind("\n", 0, raw_at) + 1 : raw_at]:
        return text.replace("|", "\\|")
    return text


# ── proposals per class ────────────────────────────────────────────────────────────────────────


def _relative(target: str, page: str) -> str:
    return posixpath.relpath(target, posixpath.dirname(page) or ".")


def _names(a: Analysis) -> dict[str, str]:
    return {e.id: e.name for e in a.registry.entities.values()}


def _places(f: Finding) -> list[tuple[int, int, str]]:
    return [(f.start, f.end, f.shown)] + [
        (e.start, e.end, e.shown) for e in f.evidence if e.relation == "also here" and e.doc == f.page
    ]


def proposals(a: Analysis, f: Finding, today: date | None = None) -> tuple[list[Proposal], str]:
    """(the corrections a person can accept, why there is none)"""
    try:
        options = _proposals(a, f, today)
    except Blocked as exc:
        return [], str(exc)
    out, why = [], ""
    for p in options:
        try:
            _keeps_secrets(a, p)
            reads_back(a, f, p)
            out.append(p)
        except Blocked as exc:
            why = why or str(exc)
    return out, "" if out else why


def _keeps_secrets(a: Analysis, p: Proposal) -> None:
    """Nothing is written into a page that more people may read than the file it comes from."""
    level = RANK[a.docs[p.path].access]
    if any(RANK[a.docs[x].access] > level for x in p.told if x in a.docs):
        raise Blocked(
            "The value comes from a confidential source or page and this page is open to more people. Whoever may read both should decide by hand."
        )


def exactly(a: v.Value, b: v.Value, reg: Registry) -> bool:
    """The same value to the last digit, whatever the notation."""
    if isinstance(a, v.Money) and isinstance(b, v.Money):
        x, y = replace(a, tol=Decimal(0)), replace(b, tol=Decimal(0))
        return v.same_money(x, y, None) is True and (x.amount == y.amount or x.period != y.period)
    if isinstance(a, v.DateRange) and isinstance(b, v.DateRange):
        return (a.lo, a.hi) == (b.lo, b.hi)
    if isinstance(a, v.Duration) and isinstance(b, v.Duration):
        return (a.n, a.unit) == (b.n, b.unit) or abs(a.days - b.days) < 1
    return same(reg, a, b) is True


def _said_again(raw: str, start: int, end: int, was: v.Value) -> bool:
    """The old value stands right next to the place once more, in figures or in words: "EUR 50,000 (fifty thousand)"."""
    old = was.amount if isinstance(was, v.Money) else was.n if isinstance(was, v.Duration | v.Percent | v.Count) else None
    if old is None:
        return False
    near = [m.group(1) for m in re.finditer(r"\(([^()\n]{1,60})\)", raw[end : end + 80]) if m.start() <= 14]
    near += [m.group(1) for m in re.finditer(r"\(([^()\n]{1,60})\)\s{0,2}$", raw[max(0, start - 70) : start])]
    for text in near:
        said = [v.any_number(w) for w in re.findall(r"\d[\d.,'’]*\d|\d", text)] + [
            v.parse_words(w.group(0)) for w in re.finditer(v.WORD_NUMBER, text, re.I)
        ]
        if old in said:
            return True
    return False


def reads_back(a: Analysis, f: Finding, p: Proposal) -> None:
    """Read the corrected page: the same reader must find exactly the proposed value where it was written."""
    old = a.docs[p.path]
    raw = p.apply(old.raw)
    try:
        doc = documents.parse(p.path, encoded(old, raw), old.role, old.access, True)
    except documents.Unreadable as exc:
        raise Blocked("The corrected page could not be read any more: correct it by hand.") from exc
    if f.cls not in ("contradicted", "stale", "pages_disagree", "missing_field"):
        return
    want = f.correct
    if f.cls == "pages_disagree":
        assert f.claim is not None and f.other is not None
        want = f.other.value if p.id == "take-other" else f.claim.value
    assert want is not None
    day_first = bool(getattr(a.cfg, "day_first", True))
    claims = Reader(a.registry, doc, day_first).claims()
    no = Blocked("What would be written does not read as exactly that value: correct it by hand.")
    if f.cls == "missing_field":
        if not any(c.attr == f.attr and exactly(c.value, want, a.registry) for c in claims):
            raise no
        return
    shift = 0
    for e in sorted(p.edits, key=lambda e: e.start):
        s = e.start + shift
        z = s + len(e.new)
        shift += len(e.new) - (e.end - e.start)
        was = (
            f.other.value
            if f.cls == "pages_disagree" and p.id != "take-other" and f.other
            else f.claim.value
            if f.claim
            else want
        )
        if _said_again(old.raw, e.start, e.end, was):
            raise Blocked("The value stands there twice, in figures and in words: correct it by hand.")
        here = [c for c in claims if c.start < z and s < c.end]
        mine = [c for c in here if c.attr == f.attr]
        if mine:
            ok = any(exactly(c.value, want, a.registry) for c in mine)
        else:  # the rules read nothing here (a model did): the words themselves have to give the value
            st = next((x for x in doc.statements if x.piece.pos and x.piece.pos[0] <= s <= x.piece.pos[-1]), None)
            ok = st is not None and _in_words(a, st, s, z, want, doc, day_first)
        if not ok:
            raise no


def _in_words(a: Analysis, st: documents.Statement, s: int, z: int, want: v.Value, doc: Doc, day_first: bool) -> bool:
    at = [k for k, p in enumerate(st.piece.pos) if s <= p < z]
    if not at:
        return False
    if isinstance(want, v.Text):
        return want.text.strip().lower() in st.text[max(0, at[0] - 60) : at[-1] + 61].lower() or bool(
            a.registry.mentions(st.text)
        )
    return any(
        m.start <= at[-1] and at[0] < m.end and exactly(m.value, want, a.registry)
        for m in v.find_all(st.text, doc.when or EPOCH, day_first)
    )


def encoded(doc: Doc, raw: str) -> bytes:
    """As ``documents.decode`` would read it again; what is on disk keeps its own encoding (``service.encode_like``)."""
    return raw.encode("utf-8", "surrogatepass")


def _proposals(a: Analysis, f: Finding, today: date | None) -> list[Proposal]:
    doc = a.docs[f.page]
    names = _names(a)
    quotes = [f"{e.doc}:{e.line}" for e in f.evidence if e.relation == "current"]
    told = {e.doc for e in f.evidence if e.relation != "also here"}
    day_first = bool(getattr(a.cfg, "day_first", True))
    if f.cls in ("contradicted", "stale"):
        if f.claim is None or f.correct is None:
            raise Blocked("No single value to write.")
        edits = []
        for s, e, shown in _places(f):
            c = f.claim if (s, e) == (f.start, f.end) else _with_shown(f.claim, shown)
            new = rendered(c, f.correct, f.correct_shown, names, day_first)
            if new.strip() == doc.raw[s:e].strip():
                raise Blocked("The correction would not change the text: read the source and correct it by hand.")
            edits.append(edit(doc, s, e, c.shown, new))
        label = f"Write {rendered(f.claim, f.correct, f.correct_shown, names, day_first)}"
        return [Proposal("fix", label, doc.path, edits, quotes=quotes, told=told)]
    if f.cls == "unsupported":
        if doc.kind == "sheet":
            raise Blocked("A remark in a cell would break the sheet: ask the owner for the source or clear the cell.")
        mark = f" (unverified{f', checked {today.isoformat()}' if today else ''})"
        return [
            Proposal(
                "mark",
                "Mark as unverified",
                doc.path,
                [Edit(e, e, mark) for _, e, _ in _places(f)],
                "Keeps the text and says that no source supports it yet.",
            )
        ]
    if f.cls == "pages_disagree":
        out = []
        assert f.claim is not None and f.other is not None
        for pid, wrong, right in (("take-other", f.claim, f.other), ("keep-this", f.other, f.claim)):
            d = a.docs[wrong.doc]
            new = rendered(wrong, right.value, right.shown, names, day_first)
            out.append(
                Proposal(
                    pid,
                    f"Write {new} on {d.title}",
                    d.path,
                    [edit(d, wrong.start, wrong.end, wrong.shown, new)],
                    "Nothing proves either page right: choose only if you know.",
                    [f"{right.doc}:{right.line}"],
                    {right.doc},
                )
            )
        return out
    if f.cls == "missing_field":
        if f.correct is None or f.other is None:
            raise Blocked("No source gives the value: ask the page's owner.")
        text = (
            names.get(f.correct.norm, f.correct_shown)
            if isinstance(f.correct, v.Text) and f.correct.of == "person"
            else f.correct_shown
        )
        if isinstance(f.correct, v.Text) and f.correct.of == "status":
            text = STATUS_WORD.get(f.correct.norm, text)
        if isinstance(f.correct, v.Money | v.DateRange):
            text = f.correct.shown()
        return [replace(_add_field(doc, f.attr, text, quotes), told=told)]
    if f.cls == "duplicate_entity":
        if doc.role != "page":
            raise Blocked("The two records are in the CRM: merge them there.")
        p = _add_field(
            doc,
            "duplicate_of",
            _relative(f.related[0], f.page),
            [],
            f"Points to {a.docs[f.related[0]].title}; checks then skip this page.",
        )
        return [replace(p, told=set(f.related))]
    return [replace(_link(a, f, doc), told={f.page})]


def edit(doc: Doc, s: int, e: int, shown: str, new: str) -> Edit:
    """The smallest edit that turns the text people see into the new one; formatting inside the value stays where it is."""
    raw = doc.raw[s:e]
    if " ".join(raw.split()) == " ".join(shown.split()):
        return Edit(s, e, safe(doc, s, new))
    a = 0
    while a < min(len(shown), len(new)) and shown[a] == new[a]:
        a += 1
    z = 0
    while z < min(len(shown), len(new)) - a and shown[-1 - z] == new[-1 - z]:
        z += 1
    was, now = shown[a : len(shown) - z], new[a : len(new) - z]
    if not was.strip() or raw.count(was) != 1 or re.search(r"[<>&*_`\[\]]", was + now):
        raise Blocked("The value is written with formatting or codes inside it: correct it by hand.")
    k = s + raw.index(was)
    return Edit(k, k + len(was), safe(doc, k, now))


def _with_shown(c: Claim, shown: str) -> Claim:
    return replace(c, shown=shown)


def _add_field(doc: Doc, attr: str, text: str, quotes: list[str], note: str = "") -> Proposal:
    label = attr if attr == "duplicate_of" else lx.name_of(attr)
    if attr in ("start", "end", "value", "owner", "contact", "status", "role"):
        label = attr
    raw = doc.raw
    if doc.kind == "sheet":
        raise Blocked("Add the column in the sheet itself.")
    if doc.path.lower().endswith((".html", ".htm")):
        m = re.search(r"</h1\s*>", raw, re.I) or re.search(r"<body[^>]*>", raw, re.I)
        if m is None:
            raise Blocked("The page has no heading to put the field under.")
        return Proposal(
            "add",
            f"Add {label}: {text}",
            doc.path,
            [Edit(m.end(), m.end(), f"<p>{html.escape(label.capitalize())}: {html.escape(text, quote=False)}</p>")],
            note,
            quotes,
        )
    safe(doc, 0, text)
    nl = "\r\n" if "\r\n" in raw[:200] else "\n"
    fm = re.match(r"---[ \t]*\r?\n(?:.*?\r?\n)?(?=---[ \t]*(?:\r?\n|$))", raw, re.S)
    if fm:
        return Proposal("add", f"Add {label}: {text}", doc.path, [Edit(fm.end(), fm.end(), f"{label}: {text}{nl}")], note, quotes)
    h = re.search(r"^# .*$", raw, re.M)
    at = h.end() if h else 0
    line = f"{nl}{nl}{label.capitalize()}: {text}" if h else f"{label.capitalize()}: {text}{nl}{nl}"
    if attr == "duplicate_of":
        return Proposal(
            "add", f"Add {label}: {text}", doc.path, [Edit(0, 0, f"---{nl}duplicate_of: {text}{nl}---{nl}")], note, quotes
        )
    return Proposal("add", f"Add {label}: {text}", doc.path, [Edit(at, at, line)], note, quotes)


def _link(a: Analysis, f: Finding, doc: Doc) -> Proposal:
    if not f.related:
        raise Blocked("There is no index page to link it from.")
    root = a.docs[f.related[0]]
    if RANK[doc.access] > RANK[root.access]:
        raise Blocked("The index is open to more people than this page: link it from a page as closed as this one.")
    href = _relative(doc.path, root.path)
    title = re.sub(r"[\[\]\n|]", " ", doc.title).strip()
    raw = root.raw
    if root.path.lower().endswith((".html", ".htm")):
        m = re.search(r"</body\s*>", raw, re.I)
        at = m.start() if m else len(raw)
        new = f'<p><a href="{html.escape(href)}">{html.escape(title)}</a></p>'
    else:
        at, new = len(raw), ("" if raw.endswith("\n") else "\n") + f"- [{title}]({href})\n"
    return Proposal("link", f"Link it from {root.title}", root.path, [Edit(at, at, new)])
