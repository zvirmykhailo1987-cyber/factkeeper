# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Typed values found in running text: money, dates, durations, percentages and counts.

People write the same fact in many ways ("€48k p.a.", "EUR 48.000,00 per year", "four thousand euros a
month"), so values are compared as values, with the precision the writer gave them, never as strings.
Everything here is deterministic, uses ``Decimal`` and ``date`` only, and never raises on odd input.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from itertools import pairwise

# ── numbers ────────────────────────────────────────────────────────────────────────────────────

_UNITS = {
    w: i
    for i, w in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
        ]
    )
}
_TENS = {w: 10 * i for i, w in enumerate(["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], start=2)}
_SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000, "grand": 1000}
_WORD = "|".join(sorted([*_UNITS, *_TENS, *_SCALES], key=len, reverse=True))
WORD_NUMBER = rf"(?:\b(?:a|an|{_WORD})(?:[\s-]+(?:and[\s-]+)?(?:{_WORD})\b){{0,10}})"
_PLAIN = r"\d{1,3}(?:[.,'’   ]\d{3})+(?:[.,]\d{1,2})?(?!\d)|\d+(?:[.,]\d+)?"
_MULT = {
    "k": 1000, "thousand": 1000, "grand": 1000, "tsd": 1000,
    "m": 1_000_000, "mn": 1_000_000, "mm": 1_000_000, "mio": 1_000_000, "mil": 1_000_000, "million": 1_000_000,
    "bn": 1_000_000_000, "billion": 1_000_000_000,
}  # fmt: skip


def parse_number(text: str, mult: str | None = None) -> Decimal | None:
    """'48.000,00' -> 48000, '1,5' -> 1.5, '48 000' -> 48000. A lone separator before exactly three digits groups
    thousands, unless a scale word follows ('1.250m' is 1.25 million)."""
    s = re.sub(r"[\s'’  ]", "", text)
    if not re.fullmatch(r"[0-9]{1,15}(?:[.,][0-9]{1,15})*", s):
        return None
    dots, commas = s.count("."), s.count(",")
    if dots and commas:
        dec = "." if s.rfind(".") > s.rfind(",") else ","
        s = s.replace("," if dec == "." else ".", "")
        if s.count(dec) > 1:
            return None
        s = s.replace(dec, ".")
    elif dots + commas > 1:
        s = s.replace(".", "").replace(",", "")
    elif dots + commas == 1:
        sep = "." if dots else ","
        left, right = s.split(sep)
        grouped = len(right) == 3 and len(left) <= 3 and left != "0"
        if mult and (sep == "." or _MULT.get(mult, 1) >= 1_000_000):
            grouped = False
        s = left + right if grouped else f"{left}.{right}"
    try:
        return Decimal(s)
    except InvalidOperation:  # pragma: no cover - the pattern above admits only digits and one point
        return None


def parse_words(text: str) -> Decimal | None:
    """'forty-eight thousand' -> 48000, 'a hundred and twenty' -> 120."""
    total = current = 0
    seen = False
    for w in re.split(r"[\s-]+", text.lower().strip()):
        if w in ("and", ""):
            continue
        if w in ("a", "an"):
            current, seen = current or 1, True
        elif w in _UNITS:
            current, seen = current + _UNITS[w], True
        elif w in _TENS:
            current, seen = current + _TENS[w], True
        elif w == "hundred":
            current, seen = (current or 1) * 100, True
        elif w in _SCALES:
            total, current, seen = total + (current or 1) * _SCALES[w], 0, True
        else:
            return None
    return Decimal(total + current) if seen else None


def any_number(text: str) -> Decimal | None:
    """A whole string as a number: digits or words ('12', 'twelve', 'a dozen')."""
    t = text.strip().lower()
    if t in ("a dozen", "dozen", "one dozen"):
        return Decimal(12)
    if t in ("half a dozen", "half dozen"):
        return Decimal(6)
    if t in ("a", "an"):
        return None
    m = re.fullmatch(rf"({_PLAIN})\s*(k|m)?", t)
    if m:
        n = parse_number(m.group(1), m.group(2))
        return n * _MULT[m.group(2)] if n is not None and m.group(2) else n
    return parse_words(t)


# ── value types ────────────────────────────────────────────────────────────────────────────────

PERIOD_MONTHS = {"month": 1, "quarter": 3, "year": 12}


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str | None = None
    period: str | None = None  # year, quarter, month, week, episode, event, total ... or None when the text does not say
    tol: Decimal = Decimal(0)  # half the last digit the writer gave ("48k" -> 500), wider after "about"
    taxed: str | None = None  # "incl" / "excl" when the text says VAT is included or not
    part: bool = False  # only a part of the whole: "for Phase 1 only", "a first instalment of"

    kind = "money"

    def shown(self) -> str:
        sign = {"EUR": "€", "USD": "$", "GBP": "£"}.get(self.currency or "", "")
        n = f"{self.amount:,.2f}".removesuffix(".00")
        out = f"{sign}{n}" if sign else f"{self.currency or ''} {n}".strip()
        per = " in total" if self.period == "total" else f" per {self.period}" if self.period else ""
        return out + per


@dataclass(frozen=True)
class DateRange:
    """A date as precisely as it was written: a day, a month, a quarter ..."""

    lo: date
    hi: date
    guess: bool = False  # no year was written: "before 30 September"

    kind = "date"

    def shown(self) -> str:
        if self.lo == self.hi:
            return f"{self.lo.day} {self.lo:%B %Y}"
        if self.lo.day == 1 and self.hi == month_end(self.lo.year, self.lo.month):
            return f"{self.lo:%B %Y}"
        return f"{self.lo.day} {self.lo:%b %Y} - {self.hi.day} {self.hi:%b %Y}"


@dataclass(frozen=True)
class Duration:
    n: Decimal
    unit: str  # day, week, month, year
    basis: str = ""  # business, working, calendar: what kind of day; "" when the text does not say

    kind = "duration"

    @property
    def days(self) -> Decimal:
        return self.n * {"day": Decimal(1), "week": Decimal(7), "month": Decimal("30.44"), "year": Decimal("365.25")}[self.unit]

    def shown(self) -> str:
        return f"{self.n.normalize():f} {self.unit}{'' if self.n == 1 else 's'}"


@dataclass(frozen=True)
class Percent:
    n: Decimal

    kind = "percent"

    def shown(self) -> str:
        return f"{self.n.normalize():f}%"


@dataclass(frozen=True)
class Count:
    n: Decimal
    unit: str = ""  # lemma of the counted noun; "" when the number stands alone in a labelled cell
    tol: Decimal = Decimal(0)

    kind = "count"

    def shown(self) -> str:
        n = f"{self.n:,.0f}" if self.n == self.n.to_integral_value() else f"{self.n.normalize():f}"
        return f"{n} {self.unit}".strip()


@dataclass(frozen=True)
class Text:
    """Anything that is not a number: a person, a status, a territory. ``norm`` is what is compared."""

    text: str
    norm: str
    of: str = "text"  # person, status, text

    @property
    def kind(self) -> str:
        return self.of

    def shown(self) -> str:
        return self.text


Value = Money | DateRange | Duration | Percent | Count | Text


@dataclass(frozen=True)
class Mention:
    start: int
    end: int
    value: Value
    approx: bool = False  # "about", "roughly", "up to"
    spread: bool = False  # one end of a range: "40-50k"


# ── money ──────────────────────────────────────────────────────────────────────────────────────

_CUR = {
    "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR", "$": "USD", "us$": "USD", "usd": "USD", "dollar": "USD",
    "dollars": "USD", "£": "GBP", "gbp": "GBP", "pound": "GBP", "pounds": "GBP", "quid": "GBP", "sterling": "GBP",
    "chf": "CHF", "francs": "CHF", "sek": "SEK", "nok": "NOK", "dkk": "DKK", "pln": "PLN", "cad": "CAD", "aud": "AUD",
}  # fmt: skip
_CUR_RX = r"(?:€|us\$|\$|£|\b(?:eur(?:os?)?|usd|gbp|chf|sek|nok|dkk|pln|cad|aud|dollars?|pounds?|quid|sterling|francs)\b)"
_MULT_RX = r"(?:k|m|mn|mm|mio|mil|bn|tsd|thousand|grand|million|billion)"
_MONEY = re.compile(
    rf"(?P<c1>€|us\$|\$|£|\b(?:eur|usd|gbp|chf|sek|nok|dkk|pln|cad|aud)\b)\s?(?P<n1>{_PLAIN})(?:\s?(?P<m1>{_MULT_RX})\b\.?)?(?:[.,][-–—])?"
    rf"|(?<![\w.,/-])(?P<n2>{_PLAIN})\s?(?:(?P<m2>{_MULT_RX})\b\.?\s?)?(?P<c2>{_CUR_RX})"
    rf"|(?<![\w-])(?P<w3>(?!(?:a|an)\s+{_CUR_RX}){WORD_NUMBER})\s+(?P<c3>{_CUR_RX})"
    rf"|(?<![\w.,/-])(?P<n8>{_PLAIN})\s?(?P<t8>[tk](?:eur|€))(?!\w)"
    rf"|(?<![\w.,/-])(?P<n9>\d{{1,3}}(?:[.,]\d{{3}})+)(?=\s+(?:instead of|rather than|up from|down from)\s+\d{{1,3}}[.,]\d{{3}})"
    rf"|(?<![\w-])(?P<w5>{_WORD}) and a half (?P<m5>thousand|grand|million)(?:\s+(?P<c5>{_CUR_RX}))?"
    r"|(?<![\w.,/:-])(?P<n6>\d{1,3}(?:[.,]\d{3})+)(?=\s+(?:in all|in total|altogether|all in)\b)"
    rf"|(?<![\w.,/:-])(?P<n7>{_PLAIN})(?=\s?(?:a|per|/|each)\s?(?:month|year|annum|quarter|season|episode|mo\b|yr\b)|\s+(?:p\.a\.|monthly|annually|yearly)(?!\w))"
    rf"|(?<![\w.,/:-])(?P<n4>{_PLAIN})\s?(?P<m4>k|grand|thousand|m|million)\b(?![\w-])(?!/(?!mo|yr|year|month|ep|m\b|y\b|a\b|q))",
    re.I,
)
_PER = re.compile(
    r"^[\s,)]*(?:(?:net|gross|ex vat|excl\.? vat|plus vat)\s+)?(?:(?:\(?\s*)?(?:per\b|a\b|an\b|(?:for )?each\b|(?:for )?every\b|for the(?= season| edition)|/|p\.?(?=\s?(?:a|m)\b))\s*(?:contract |calendar |financial |full |playing |racing )?(?P<u>calendar month|annum|years?|yr|y|months?|mth|"
    r"mo|m|quarters?|qtr|weeks?|wk|episodes?|eps?|events?|match(?:\s?day)?|posts?|videos?|editions?|issues?|shows?|games?|races?|tournaments?|copy|copies|days?|seasons?|a)\b\.?"
    r"|(?P<adv>apiece|each(?=[,.;)]|$)|annually|yearly|monthly|quarterly|weekly|pa|pcm|p\.a\.?|p\.m\.?)(?!\w)"
    r"|(?P<tot>in total|in all|altogether|total|overall|all[- ]in|lump sum|flat|for the (?:whole|full|entire) (?:term|season|year|contract)))",
    re.I,
)
_PER_NOUN = re.compile(r"^\s*(?:per|for each|for every)\s+([a-z]{3,})\b", re.I)
_PER_BEFORE = re.compile(
    r"(?P<p>annual|yearly|monthly|quarterly|weekly|per[- ](?:episode|event|match|post|month|year|season|quarter)|"
    r"episodic|total|overall|lump[- ]sum|one[- ]off)\b[^.;:!?\n|€$£]{0,45}$",
    re.I,
)
PERIODS = {
    "annum": "year", "year": "year", "years": "year", "yr": "year", "y": "year", "annually": "year", "apiece": "piece", "each": "piece", "yearly": "year", "pa": "year",
    "p.a": "year", "p.a.": "year", "a": "year", "annual": "year", "month": "month", "months": "month", "mth": "month",
    "mo": "month", "m": "month", "calendar month": "month", "monthly": "month", "pcm": "month", "p.m": "month",
    "p.m.": "month", "quarter": "quarter", "quarters": "quarter", "qtr": "quarter", "quarterly": "quarter", "week": "week",
    "weeks": "week", "wk": "week", "weekly": "week", "episode": "episode", "episodes": "episode", "ep": "episode",
    "eps": "episode", "episodic": "episode", "event": "event", "events": "event", "match": "match", "matchday": "match",
    "match day": "match", "post": "post", "posts": "post", "video": "video", "videos": "video", "day": "day", "days": "day",
    "season": "season", "seasons": "season", "total": "total", "overall": "total", "lump sum": "total", "lump-sum": "total",
    "one-off": "total", "one off": "total", "edition": "edition", "editions": "edition", "issue": "issue", "issues": "issue", "show": "show",
    "shows": "show", "game": "game", "games": "game", "race": "race", "races": "race", "tournament": "tournament", "copy": "copy",
}  # fmt: skip
_APPROX = re.compile(
    r"(?:\b(?:about|around|approx(?:imately)?\.?|circa|ca\.?|roughly|nearly|almost|some|close to|"
    r"(?:just |a bit |slightly )?(?:over|under|above|below|north of)|up to|at least|max(?:imum)?(?: of)?|more than|less than|"
    r"in the region of|somewhere near|order of)|\bc\.|~|≈|>|<)\s*$",
    re.I,
)
_TAX = re.compile(
    r"^[^.;\n]{0,30}?(?:(?P<ex>\+\s*vat|\bplus vat|\bex(?:cl(?:uding|usive of|\.)?)?\s*(?:of\s+)?vat|\bnet of vat|\bbefore vat)"
    r"|(?P<inc>\binc(?:l(?:uding|usive of|\.)?)?\s*(?:of\s+)?vat|\bwith vat|\bgross of vat|\bvat included))",
    re.I,
)
_COUNT_AFTER = re.compile(
    r"^\s*(?:\w+\s+)?(?:followers|subscribers|subs|views|fans|listeners|users|people|impressions|downloads|members|seats|"
    r"spectators|viewers|copies|km|kg|runners|plays|streams)\b",
    re.I,
)
_RACE = re.compile(r"\s*(?:run|sprint|race|x\b|\d|hurdles|freestyle|track|wide|long|high|deep)", re.I)


_PART_AFTER = re.compile(
    r"^[^.;\n]{0,40}?\b(?:only\b|for (?:the )?(?:phase|part|stage|step|first|second|third|pilot|episode \d|season \d)|(?:as|for) (?:a |the )?(?:deposit|down payment|advance|first payment|instalment|installment|tranche|milestone))",
    re.I,
)
_PART_BEFORE = re.compile(
    r"\b(?:first|second|third|final|last|initial|partial|part|phase \d|stage \d)\s+(?:instalment|installment|payment|tranche|milestone|part|deposit)s?\b[^.;\n]{0,20}$|\b(?:deposit|down payment|advance|retainer for phase \d)\b[^.;\n]{0,15}$",
    re.I,
)


def _tol(num: str, scale: Decimal) -> Decimal:
    """Half of the last digit shown, for an abbreviated amount ('48.5k' -> 50)."""
    s = re.sub(r"[\s'’  ]", "", num)
    m = re.search(r"[.,](\d+)$", s)
    return scale / (Decimal(10) ** len(m.group(1)) if m else 1) / 2


def find_money(text: str) -> list[Mention]:
    out: list[Mention] = []
    for m in _MONEY.finditer(text):
        raw = m.group("n1") or m.group("n2") or m.group("n4") or m.group("n6") or m.group("n7") or m.group("n8") or m.group("n9")
        mult = (m.group("m1") or m.group("m2") or m.group("m4") or "").lower()
        cur = (m.group("c1") or m.group("c2") or m.group("c3") or m.group("c5") or "").lower()
        if m.group("t8"):
            mult, cur = "k", "eur"
        tol = Decimal(0)
        if m.group("w5"):  # "seven and a half thousand euros"
            whole = parse_words(m.group("w5"))
            if whole is None:
                continue
            n = (whole + Decimal("0.5")) * _MULT[m.group("m5").lower()]
        elif raw is not None:
            got = parse_number(raw, mult or None)
            if got is None:
                continue
            n = got
            if mult:
                scale = Decimal(_MULT[mult])
                tol = _tol(raw, scale)
                n *= scale
        else:
            spelled = parse_words(m.group("w3"))
            if spelled is None or spelled == 1:
                continue
            n = spelled
        if not cur and _COUNT_AFTER.match(text[m.end() :]):
            continue
        if not cur and mult == "m" and (_RACE.match(text[m.end() :]) or text[m.end() - 2 : m.end() - 1] == " " or n >= 10**8):
            continue  # "800m run", "400 m": a distance
        after, before = text[m.end() : m.end() + 80], text[max(0, m.start() - 90) : m.start()]
        if not cur and m.group("n7") and (n < 50 or (1990 <= n <= 2100 and "," not in m.group("n7"))):
            continue
        period: str | None = None
        if p := _PER.match(after):
            key = (p.group("u") or p.group("adv") or "").lower().strip()
            period = "total" if p.group("tot") else PERIODS.get(key) or PERIODS.get(key.rstrip("."))
        elif p := _PER_NOUN.match(after):
            period = lemma(p.group(1))
        elif p := _PER_BEFORE.search(before):
            key = p.group("p").lower()
            period = PERIODS.get(key) or PERIODS.get(re.sub(r"^per[- ]", "", key))
        approx = bool(_APPROX.search(before))
        if approx:
            tol = max(tol, n * Decimal("0.05"))
        tax = _TAX.match(after)
        taxed = ("excl" if tax.group("ex") else "incl") if tax else None
        part = bool(_PART_AFTER.match(after) or _PART_BEFORE.search(before))
        out.append(Mention(m.start(), m.end(), Money(n, _CUR.get(cur) if cur else None, period, tol, taxed, part), approx))
    for m2 in _OTHER_AMOUNT.finditer(text) if out else ():
        if not any(o.start < m2.end(1) and m2.start(1) < o.end for o in out):
            near = min(out, key=lambda o: abs(o.start - m2.start(1)))
            got = parse_number(m2.group(1))
            assert isinstance(near.value, Money)
            if (
                got is not None
                and abs(near.start - m2.start(1)) <= 70
                and near.value.amount / 20 <= got <= near.value.amount * 20
            ):
                out.append(Mention(m2.start(1), m2.end(1), replace(near.value, amount=got, tol=Decimal(0))))
    return _ranges(text, sorted(out, key=lambda o: o.start))


_OTHER_AMOUNT = re.compile(
    rf"\b(?:instead of|rather than|up from|down from|from|was|not|previously|before:?|it was)\s+(?P<o>{_PLAIN})(?=\s*(?:$|[.,;)]|and\b|to\b|a\b|per\b))",
    re.I,
)
_DASH = re.compile(r"^\s*(?:-|–|—|to|and|or)\s*$", re.I)


def _ranges(text: str, found: list[Mention]) -> list[Mention]:
    """'€40-50k' and 'between 40k and 50k': both ends are marked as a spread, not as a fact."""
    out = list(found)
    for i, m in enumerate(found):
        before = text[max(0, m.start - 30) : m.start]
        if (
            re.search(r"\d(?:k|m)?\s?(?:-|–|—)\s?$", before, re.I)
            or re.search(r"\bbetween\s+(?:€|\$|£)?\s?[\d.,]+k?\s+and\s*$", before, re.I)
            or re.search(r"(?:€|\$|£|eur|usd|gbp)\s?[\d.,]+\s?(?:-|–|—|to)\s?$", before, re.I)
        ):
            out[i] = replace(m, spread=True)
        if re.match(r"\s?(?:-|–|—)\s?(?:€|\$|£)?\s?\d", text[m.end : m.end + 6]) and not re.match(
            r"\s?[-–—]\s?\d{4}\b", text[m.end :]
        ):
            out[i] = replace(out[i], spread=True)
        if i + 1 < len(found):
            nxt = found[i + 1]
            gap = text[m.end : nxt.start]
            if _DASH.match(gap) and (gap.strip() in "-–—" or re.search(r"\b(?:between|range of)\s*$", before, re.I)):
                out[i] = replace(out[i], spread=True)
                out[i + 1] = replace(nxt, spread=True)
                found = [*found[: i + 1], out[i + 1], *found[i + 2 :]]
    return out


# ── dates ──────────────────────────────────────────────────────────────────────────────────────

_MONTHS: dict[str, int] = {}
for _i, _names in enumerate(
    [
        "january jan",
        "february feb",
        "march mar",
        "april apr",
        "may",
        "june jun",
        "july jul",
        "august aug",
        "september sept sep",
        "october oct",
        "november nov",
        "december dec",
    ],
    start=1,
):
    for _n in _names.split():
        _MONTHS[_n] = _i
_MON = r"(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_WD = {
    n: i
    for i, names in enumerate(
        ["monday mon", "tuesday tues tue", "wednesday wed", "thursday thurs thu", "friday fri", "saturday sat", "sunday sun"]
    )
    for n in names.split()
}
_WDRX = r"(?:" + "|".join(sorted(_WD, key=len, reverse=True)) + r")"


def month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    if not 1 <= y <= 9998:
        return d
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def _mk(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _year(s: str | None) -> int | None:
    if not s:
        return None
    n = int(re.sub(r"\D", "", s))
    return 2000 + n if n < 100 else n


def _nearest(m: int, d: int, ref: date) -> date | None:
    """No year written: the one nearest the document's date, leaning forward (plans are ahead, notes are behind)."""
    options = [x for y in (ref.year - 1, ref.year, ref.year + 1) if (x := _mk(y, m, d))]
    if not options:
        return None
    return min(options, key=lambda x: (x - ref).days if x >= ref else (ref - x).days * 1.6)


_D = r"(?P<d>\d{1,2})(?:st|nd|rd|th)?"
_Y = r"(?P<y>\d{4}|'\d{2}|\d{2}(?![\d:%]))"
_DATE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("iso", re.compile(r"(?<![\w-])(?P<y>(?:19|20)\d{2})-(?P<m>\d{1,2})-(?P<d>\d{1,2})(?!\d)")),
    ("iso", re.compile(r"\b(?P<y>(?:19|20)\d{2})[./](?P<m>\d{1,2})[./](?P<d>\d{1,2})(?!\d)")),
    ("num", re.compile(r"(?<![\w.,/€$£-])(?P<a>\d{1,2})(?P<s>[./-])(?P<b>\d{1,2})(?P=s)(?P<y>\d{4}|\d{2})(?![\d/])")),
    ("dmy", re.compile(
        rf"(?<![\w.,/-])(?:the\s+)?{_D}(?:\s+(?:day\s+)?of)?[\s.-]+(?P<mon>{_MON})(?![a-z])(?:[\s,.-]+(?:of\s+)?{_Y})?(?!\w)", re.I)),
    ("mdy", re.compile(rf"\b(?P<mon>{_MON})\s+(?:the\s+)?{_D}(?![\d.,]\d)(?:,?\s+(?P<y>\d{{4}}|'\d{{2}}))?(?![\w%])", re.I)),
    ("eom", re.compile(rf"\b(?P<w>end|beginning|start|middle|close) of (?:(?:the )?month of )?(?P<mon>{_MON})(?:,?\s+{_Y})?(?!\w)", re.I)),
    ("eom", re.compile(rf"\b(?P<w>early|mid|late)[\s-]+(?P<mon>{_MON})(?:,?\s+{_Y})?(?!\w)", re.I)),
    ("my", re.compile(rf"\b(?P<mon>{_MON})[\s,]+(?P<y>(?:19|20)\d{{2}}|'\d{{2}})(?!\d)", re.I)),
    ("my", re.compile(rf"\b(?P<mon>{_MON})[-/](?P<y>(?:20)?\d{{2}})(?![\d-])", re.I)),
    ("mslash", re.compile(r"(?<![\d./-])(?P<m>0[1-9]|1[0-2])/(?P<y>20\d{2})(?!\d)")),
    ("ym", re.compile(r"(?<![\w./-])(?P<y>20\d{2})-(?P<m>0[1-9]|1[0-2])(?![\d-])")),
    ("q", re.compile(r"\b(?:(?P<w>end|start|beginning) of )?(?P<h>[QH])(?P<q>[1-4])(?:[\s/]*(?P<y>20\d{2}|'\d{2}))?(?!\w)", re.I)),
    ("eoyear", re.compile(r"\b(?P<w>end|close|start|beginning) of (?:the )?(?:calendar )?(?:year\s+)?(?P<y>20\d{2})\b", re.I)),
    ("rel", re.compile(
        rf"\b(?:(?P<today>today|tonight)|(?P<tom>tomorrow)|(?P<yes>yesterday)|(?P<dir>next|last|this|coming|past)\s+(?P<unit>week|month|quarter|year|{_WDRX})"
        rf"|(?P<eo>end|close) of (?:the |this )?(?P<eod>last |next )?(?P<eou>week|month|quarter|year)|(?P<eox>eom|eoy|eoq|eow)"
        rf"|(?:(?P<on>on|by|until|till|before|from)\s+)(?P<wd>{_WDRX})"
        rf"|in (?P<n>\d+|a|an|{_WORD})\s+(?P<nu>days?|weeks?|months?|years?)(?:'?\s*time)?"
        rf"|(?P<ago>\d+|a|an|{_WORD})\s+(?P<au>days?|weeks?|months?|years?) ago"
        rf"|(?:the\s+)?(?P<od>\d{{1,2}})(?:st|nd|rd|th) of (?P<om>next|this) month"
        rf"|(?:the\s+)?(?P<ow>first|last)(?: day)? of (?P<owm>next|this) month)(?!\w)", re.I)),
    ("ordinal", re.compile(r"\b(?:on|by|until|from|before|the)\s+(?:the\s+)?(?P<d>\d{1,2})(?:st|nd|rd|th)\b(?!\s+(?:of|[a-z]))", re.I)),
    ("mon", re.compile(rf"\b(?:in|by|until|till|from|since|before|through|for|during|of|end|to|last|next|this)\s+(?P<mon>{_MON})(?!\w)(?!\s+\d)", re.I)),
]  # fmt: skip


def _amount(s: str) -> int:
    s = s.lower()
    if s in ("a", "an"):
        return 1
    if s.isdigit():
        return int(s[:4])
    n = parse_words(s)
    return int(n) if n is not None else 1


def _relative(m: re.Match[str], ref: date) -> DateRange | None:
    g = m.groupdict()
    if g["today"]:
        return DateRange(ref, ref)
    if g["tom"]:
        return DateRange(ref + timedelta(1), ref + timedelta(1))
    if g["yes"]:
        return DateRange(ref - timedelta(1), ref - timedelta(1))
    if g["dir"]:
        sign = {"next": 1, "coming": 1, "last": -1, "past": -1, "this": 0}[g["dir"].lower()]
        unit = g["unit"].lower()
        if unit == "week":
            mon = ref - timedelta(ref.weekday()) + timedelta(7 * sign)
            return DateRange(mon, mon + timedelta(6))
        if unit == "month":
            x = add_months(ref.replace(day=1), sign)
            return DateRange(x, month_end(x.year, x.month))
        if unit == "quarter":
            x = add_months(date(ref.year, (ref.month - 1) // 3 * 3 + 1, 1), 3 * sign)
            return DateRange(x, month_end(x.year, x.month + 2))
        if unit == "year":
            return DateRange(date(ref.year + sign, 1, 1), date(ref.year + sign, 12, 31))
        wd = _WD[unit]
        if sign >= 0:
            x = ref + timedelta((wd - ref.weekday() - 1) % 7 + 1)
            # "next Friday" said on a Monday may mean this week's or the following one: both are kept
            return DateRange(x, x + timedelta(7) if g["dir"].lower() == "next" and (x - ref).days < 6 else x)
        x = ref - timedelta((ref.weekday() - wd - 1) % 7 + 1)
        return DateRange(x, x)
    if g["eo"] or g["eox"]:
        unit = (g["eou"] or {"eom": "month", "eoy": "year", "eoq": "quarter", "eow": "week"}[g["eox"].lower()]).lower()
        if g["eod"]:
            ref = add_months(
                ref, {"month": 1, "quarter": 3, "year": 12, "week": 0}[unit] * (1 if g["eod"].strip().lower() == "next" else -1)
            )
        if unit == "week":
            fri = ref - timedelta(ref.weekday()) + timedelta(4)
            return DateRange(fri, fri + timedelta(2))
        if unit == "month":
            e = month_end(ref.year, ref.month)
        elif unit == "quarter":
            e = month_end(ref.year, (ref.month - 1) // 3 * 3 + 3)
        else:
            e = date(ref.year, 12, 31)
        return DateRange(e, e)
    if g["wd"]:
        x = ref + timedelta((_WD[g["wd"].lower()] - ref.weekday() - 1) % 7 + 1)
        return DateRange(x, x)
    if g["n"] or g["ago"]:
        n = _amount(g["n"] or g["ago"]) * (1 if g["n"] else -1)
        unit = (g["nu"] or g["au"]).lower().rstrip("s")
        if abs(n) > 400:
            return None
        if unit in ("day", "week"):
            x = ref + timedelta(n * (7 if unit == "week" else 1))
            slack = timedelta(0 if unit == "day" else 2)
        else:
            x = add_months(ref, n * (12 if unit == "year" else 1))
            slack = timedelta(7 if unit == "month" else 45)
        return DateRange(x - slack, x + slack)
    base = add_months(ref.replace(day=1), 1 if (g["om"] or g["owm"]).lower() == "next" else 0)
    last = month_end(base.year, base.month).day
    y = _mk(base.year, base.month, int(g["od"]) if not g["ow"] else 1 if g["ow"].lower() == "first" else last)
    return DateRange(y, y) if y else None


def _read_date(kind: str, m: re.Match[str], ref: date, day_first: bool) -> DateRange | None:
    g = m.groupdict()
    if kind == "rel":
        return _relative(m, ref)
    if kind == "iso":
        d = _mk(int(g["y"]), int(g["m"]), int(g["d"]))
        return DateRange(d, d) if d else None
    if kind == "num":
        a, b, y = int(g["a"]), int(g["b"]), _year(g["y"]) or ref.year
        dd, mm = (a, b) if day_first else (b, a)
        d = _mk(y, mm, dd) or _mk(y, dd, mm)  # 05/27/2026 can only be read one way
        return DateRange(d, d) if d else None
    if kind == "ordinal":
        for k in (0, 1):
            x = add_months(ref.replace(day=1), k)
            d = _mk(x.year, x.month, int(g["d"]))
            if d and d >= ref:
                return DateRange(d, d)
        return None
    if kind in ("mslash", "ym"):
        y, mth = int(g["y"]), int(g["m"])
        return DateRange(date(y, mth, 1), month_end(y, mth))
    if kind == "q":
        y, n = _year(g["y"]) or ref.year, int(g["q"])
        if g["h"].upper() == "H":
            if n > 2:
                return None
            lo, hi = date(y, 6 * n - 5, 1), month_end(y, 6 * n)
        else:
            lo, hi = date(y, 3 * n - 2, 1), month_end(y, 3 * n)
        w = (g["w"] or "").lower()
        return DateRange(hi - timedelta(7), hi) if w == "end" else DateRange(lo, lo + timedelta(7)) if w else DateRange(lo, hi)
    if kind == "eoyear":
        y = int(g["y"])
        return (
            DateRange(date(y, 12, 24), date(y, 12, 31))
            if g["w"].lower() in ("end", "close")
            else DateRange(date(y, 1, 1), date(y, 1, 8))
        )
    mon = _MONTHS[g["mon"].lower().rstrip(".")]
    if kind in ("dmy", "mdy"):
        yr = _year(g["y"])
        day = _mk(yr, mon, int(g["d"])) if yr else _nearest(mon, int(g["d"]), ref)
        return DateRange(day, day, not yr) if day else None
    yr = _year(g.get("y"))
    if not yr:
        first = _nearest(mon, 1, ref)
        yr = first.year if first else ref.year
    lo, hi = date(yr, mon, 1), month_end(yr, mon)
    if kind == "eom":
        w = g["w"].lower()
        if w in ("end", "close"):
            return DateRange(hi, hi)
        if w == "late":
            return DateRange(hi - timedelta(9), hi)
        if w in ("beginning", "start"):
            return DateRange(lo, lo + timedelta(6))
        return DateRange(lo, lo + timedelta(9)) if w == "early" else DateRange(lo + timedelta(9), lo + timedelta(19))
    return DateRange(lo, hi)


def find_dates(text: str, ref: date, day_first: bool = True) -> list[Mention]:
    out: list[Mention] = []
    for kind, rx in _DATE_PATTERNS:
        for m in rx.finditer(text):
            if any(m.start() < o.end and o.start < m.end() for o in out):
                continue
            if kind in ("dmy", "mdy", "mon", "my") and m.group("mon") == "may" and kind != "dmy":
                continue  # the verb
            if kind == "mon" and m.group("mon").lower() in ("mar", "sep", "dec", "jan") and m.group("mon").islower():
                continue
            if kind == "mdy" and not m.group("y") and re.match(r"\s*(?:%|k\b|percent|per cent|[x×]\b)", text[m.end() :]):
                continue
            got = _read_date(kind, m, ref, day_first)
            if got is None or not 1990 <= got.lo.year <= 2100:
                continue
            s = m.start()
            if kind == "mon":  # the preposition is context, not part of the date
                s = m.start("mon")
            elif kind == "rel" and m.group("wd"):
                s = m.start("wd")
            elif kind == "ordinal" or kind == "dmy":
                s = m.start("d")
            e = m.end()
            while e > s and text[e - 1] in " .,":
                e -= 1
            out.append(Mention(s, e, got))
    out.sort(key=lambda x: x.start)
    for k, (a, b) in enumerate(pairwise(out)):  # "between 2 February and 13 December 2026": one year for both
        x, y = a.value, b.value
        if (
            isinstance(x, DateRange) and isinstance(y, DateRange) and x.guess and not y.guess and re.search(r"\d{4}", text[b.start : b.end])
            and re.fullmatch(r"\s*(?:and|to|until|till|through|-|–|—)\s*(?:the\s)?", text[a.end : b.start])
        ):  # fmt: skip
            year = y.lo.year - ((x.lo.month, x.lo.day) > (y.lo.month, y.lo.day))
            if (lo := _mk(year, x.lo.month, x.lo.day)) and x.lo == x.hi:
                out[k] = replace(a, value=DateRange(lo, lo))
    return out


# ── durations, percentages, counts ─────────────────────────────────────────────────────────────

_DUR = re.compile(
    rf"(?<![\w.,/€$£-])(?:(?P<n>{_PLAIN})|(?P<w>{WORD_NUMBER}))(?:\s*\(\s*(?P<p>\d+)\s*\))?[\s-]*(?:(?P<b>calendar|business|working|banking|full|consecutive|clear) )?(?P<u>days?|weeks?|wks?|months?|mths?|years?|yrs?)\b"
    r"|\b(?P<f>fortnight)\b|\b(?:net|N)[\s-]?(?P<net>\d{1,3})\b(?!\s*(?:%|k|days))|(?<![\w.])(?P<nd>\d{1,3})\s?d\b(?=\s*(?:net|from|after|eom|$))",
    re.I,
)
_PCT = re.compile(
    rf"(?<![\w.,-])(?:(?P<n>{_PLAIN})\s?(?:%|percent\b|per cent\b|pct\b)|(?P<w>{WORD_NUMBER})\s+(?:percent|per cent)\b)", re.I
)
_AFTER_MONEY = re.compile(r"(?:[\d€$£]|\bk|euros?|eur|usd|gbp|pounds|dollars)[\s.]*$", re.I)


def find_durations(text: str) -> list[Mention]:
    out = []
    for m in _DUR.finditer(text):
        if m.group("f"):
            out.append(Mention(m.start(), m.end(), Duration(Decimal(2), "week")))
            continue
        if m.group("net") or m.group("nd"):
            out.append(Mention(m.start(), m.end(), Duration(Decimal(m.group("net") or m.group("nd")), "day")))
            continue
        raw, word = m.group("n"), (m.group("w") or "").lower()
        n = parse_number(raw) if raw else Decimal(1) if word in ("a", "an") else parse_words(word)
        if n is None or n == 0 or n > 5000 or re.match(r"\s*(?:ago|later|old|earlier)\b", text[m.end() :], re.I):
            continue
        if word in ("a", "an") and (
            _AFTER_MONEY.search(text[: m.start()])
            or not re.search(r"-|\b(?:for|of|lasts?|is)\s*$", text[max(0, m.start() - 8) : m.end()])
        ):
            continue  # "4k a month" is a rate, "twice a week" is a frequency
        u = m.group("u").lower()
        unit = "day" if u.startswith("d") else "week" if u.startswith("w") else "month" if u.startswith("m") else "year"
        basis = (m.group("b") or "").lower()
        basis = (
            "business"
            if basis in ("business", "working", "banking")
            else "calendar"
            if basis in ("calendar", "consecutive", "clear")
            else ""
        )
        out.append(Mention(m.start(), m.end(), Duration(n, unit, basis)))
    return out


def find_percents(text: str) -> list[Mention]:
    out = []
    for m in _PCT.finditer(text):
        n = parse_number(m.group("n")) if m.group("n") else parse_words(m.group("w"))
        if n is not None and n <= 1000:
            out.append(Mention(m.start(), m.end(), Percent(n), bool(_APPROX.search(text[max(0, m.start() - 40) : m.start()]))))
    return out


_NOT_UNITS = {
    "o'clock", "day", "days", "week", "weeks", "month", "months", "year", "years", "hour", "hours", "minute", "minutes", "min",
    "mins", "euros", "euro", "pounds", "dollars", "percent", "times", "points", "thousand", "million", "quarters", "seconds",
    "cents", "is", "was", "has", "as", "this", "its", "us", "yes", "plus", "versus", "vs", "less", "address", "process",
    "business", "access", "across", "always", "unless", "perhaps", "does", "goes", "working", "calendar", "sides", "ways",
    "reasons", "things", "options", "parties", "originals", "counterparts", "kinds", "sorts", "instalments",
    "installments", "invoices", "fortnights", "terms", "pages", "lines", "runs", "starts", "ends", "covers", "remains", "stays",
    "comes", "signs", "expires", "lapses", "thanks", "sources", "because", "towards", "questions", "pieces", "series",
}  # fmt: skip
_COUNT = re.compile(
    rf"(?<![\w.,:/€$£#-])(?P<n>{_PLAIN}|(?:half )?a dozen|\b(?:{_WORD})(?:[\s-](?:{_WORD})\b){{0,6}})(?P<k>k\b|m\b)?(?P<par>\s*\(\s*\d+\s*\))?"
    r"(?P<x>\s?[x×])?(?=[\s-])",
    re.I,
)
_NOUN = re.compile(r"[\s-]+((?:\d+-[a-z]+|\d+[a-z'’]*|[a-z][a-z'’]*)(?:-[a-z]+)*)", re.I)
_STOP_MOD = re.compile(
    r"(?:of|the|to|and|or|for|in|on|at|by|from|with|is|are|was|were|will|we|they|it|that|per|a|an|but|if|as|not|than|until|"
    r"before|after|our|their|days?|weeks?|months?|years?|eur|euros?|percent|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|"
    r"january|february|march|april|june|july|august|september|october|november|december|has|have|had|must|should|can|he|she|who|which)",
    re.I,
)
_PLURALISH = re.compile(r"(?:s|people|crew|staff)$", re.I)


def lemma(noun: str) -> str:
    n = noun.lower()
    if n in ("people", "person"):
        return "person"
    if n.endswith("ies") and len(n) > 4 and n != "series":
        return n[:-3] + "y"
    if n.endswith(("ches", "shes", "sses", "xes")):
        return n[:-2]
    return n[:-1] if n.endswith("s") and not n.endswith(("ss", "us", "is", "series")) else n


_CREW = re.compile(
    r"\b(?P<u>crew|team|staff|cast|squad)\s+(?:of|is|are|has|counts|:)\s+(?P<n>\d{1,3})\b(?:\s+(?:people|persons|strong))?", re.I
)


def find_counts(text: str) -> list[Mention]:
    """A number and the thing it counts: '8 episodes', 'an eight-episode series', '6 x 30-minute films'."""
    out: list[Mention] = [
        Mention(x.start(), x.end(), Count(Decimal(x.group("n")), x.group("u").lower())) for x in _CREW.finditer(text)
    ]
    pos = 0
    while m := _COUNT.search(text, pos):
        pos = m.end()
        if any(m.start() < o.end and o.start < m.end() for o in out):
            continue
        n = any_number(m.group("n"))
        if n is None or n == 0:
            continue
        at, unit = m.end(), ""
        for step in range(4):
            w = _NOUN.match(text, at)
            if not w:
                break
            word = w.group(1).lower()
            hyphen = step == 0 and text[m.end("n") : m.end("n") + 1] == "-"
            if _STOP_MOD.fullmatch(word) or (word in _NOT_UNITS and step == 0):
                break
            at = w.end()
            if hyphen and word.isalpha():
                unit = word.split("-")[0]
                break
            if _PLURALISH.search(word) and word not in _NOT_UNITS and not word[0].isdigit():
                unit = word.split("-")[-1]
                break
        if not unit or unit in _NOT_UNITS or unit.endswith("ing"):
            continue
        tol = Decimal(0)
        if m.group("k"):
            scale = Decimal(_MULT[m.group("k").lower()])
            n, tol = n * scale, _tol(m.group("n"), scale)
        approx = bool(_APPROX.search(text[max(0, m.start() - 40) : m.start()]))
        out.append(Mention(m.start(), at, Count(n, lemma(unit), tol), approx))
        pos = at
    return out


_NOISE = re.compile(
    r"(?-i:\b[A-Z]{1,6}-\d{2,4}(?:-\d{1,4})*\b)|\b\d{1,2}[:h]\d{2}\b|https?://\S+|\S+@\S+\.\w+|\bv\d+(?:\.\d+)*\b"
    r"|\b(?:clause|section|article|annex|schedule|page|version|room|appendix|amendment|addendum)\s+(?:no\.?\s*)?\d+(?:\.\d+)*\b"
    r"|\+\d[\d\s()-]{6,}",
    re.I,
)


def find_all(text: str, ref: date, day_first: bool = True) -> list[Mention]:
    """Every typed value in ``text``, without overlaps. Identifiers, clock times, addresses and clause numbers are
    not values."""
    noise = [m.span() for m in _NOISE.finditer(text)]
    out: list[Mention] = []

    def add(found: list[Mention]) -> None:
        for m in found:
            if any(a <= m.start < b for a, b in noise) or any(m.start < o.end and o.start < m.end for o in out):
                continue
            out.append(m)

    add(find_dates(text, ref, day_first))
    add(find_percents(text))
    add(find_money(text))
    add(find_durations(text))
    add(find_counts(text))
    return sorted(out, key=lambda m: m.start)


# ── comparing ──────────────────────────────────────────────────────────────────────────────────


def _yearly(m: Money) -> Decimal | None:
    return m.amount * 12 / PERIOD_MONTHS[m.period] if m.period in PERIOD_MONTHS else None


def same_money(a: Money, b: Money, term_months: int | None = None) -> bool | None:
    """True / False, or None when the two cannot be compared (a per-episode price against a yearly fee)."""
    if a.currency and b.currency and a.currency != b.currency:
        return False
    if a.taxed and b.taxed and a.taxed != b.taxed:
        return None
    tol = a.tol + b.tol
    if a.part != b.part:
        return None  # a part of the whole against the whole, or against nothing said: a person has to look
    whole = {None, "total"}
    per_thing = {a.period, b.period} - {None, "total", "season", *PERIOD_MONTHS}
    if abs(a.amount - b.amount) <= tol and (
        a.period == b.period
        or {a.period, b.period} <= whole
        or ("piece" in per_thing and len(per_thing) == len({a.period, b.period}))
    ):
        return True  # the same period, both a whole, or "each" against a price per one thing
    if abs(a.amount - b.amount) <= tol and (a.period in whole) != (b.period in whole):
        return None  # the same figure, once for a period and once in all or for nothing said: never the same by itself
    if a.period == b.period:
        return False
    if "piece" in (a.period, b.period) and not {a.period, b.period} & {*PERIOD_MONTHS, "total", "season", None}:
        return False  # "€3,100 each" against "€2,900 per guide"
    if a.period and b.period:
        ya, yb = _yearly(a), _yearly(b)
        if ya is not None and yb is not None:
            wide = (a.tol * ya / a.amount if a.amount else 0) + (b.tol * yb / b.amount if b.amount else 0) + 12
            return abs(ya - yb) <= wide
        per, tot = (b, a) if a.period == "total" else (a, b)
        if tot.period == "total" and per.period == "season":
            return False  # a season is the whole job unless the text says otherwise
        if tot.period == "total" and per.period in PERIOD_MONTHS and term_months:
            factor = Decimal(term_months) / PERIOD_MONTHS[per.period]
            return abs(per.amount * factor - tot.amount) <= tot.tol + per.tol * factor + 12
        return None
    known, other = (a, b) if a.period else (b, a)  # one text does not say the period: equal once annualised is equal
    if known.period in PERIOD_MONTHS:
        months = [12, *([term_months] if term_months else [])]
        for n in months:
            factor = Decimal(n) / PERIOD_MONTHS[known.period]
            if abs(known.amount * factor - other.amount) <= other.tol + known.tol * factor + 12:
                return None  # a monthly fee that makes the figure in a year: likely, and still a period on one side only
    return False


def same_date(a: DateRange, b: DateRange) -> bool:
    if a.lo <= b.hi and b.lo <= a.hi:
        return True
    if a.guess and b.guess and abs((a.lo - b.lo).days) < 400:  # the year was guessed: the same day of the year is the same day
        return (a.lo.month, a.lo.day) == (b.lo.month, b.lo.day)
    return False


def same_duration(a: Duration, b: Duration) -> bool | None:
    if "business" in (a.basis, b.basis) and a.basis != b.basis:
        return None  # sixty business days and sixty days are not the same, nor certainly different
    return abs(a.days - b.days) <= max(a.days, b.days) * Decimal("0.03")


def same_count(a: Count, b: Count) -> bool:
    return abs(a.n - b.n) <= a.tol + b.tol
