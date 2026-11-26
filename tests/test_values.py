# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
from __future__ import annotations

import itertools
from datetime import date, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from factkeeper import values as v

REF = date(2026, 3, 9)  # a Monday


def one(text: str, kind: str) -> v.Mention:
    got = [m for m in v.find_all(text, REF) if m.value.kind == kind]
    assert len(got) == 1, (text, got)
    return got[0]


@pytest.mark.parametrize(
    ("text", "amount", "cur", "period"),
    [
        ("a fee of EUR 48.000,00 per year", "48000", "EUR", "year"),
        ("€48k p.a.", "48000", "EUR", "year"),
        ("48 000 € a month", "48000", "EUR", "month"),
        ("forty-eight thousand euros", "48000", "EUR", None),
        ("one hundred and twelve thousand euros per year", "112000", "EUR", "year"),
        ("seven and a half thousand euros apiece", "7500", "EUR", "piece"),
        ("52 grand", "52000", None, None),
        ("1,5 Mio EUR", "1500000", "EUR", None),
        ("£1.25m", "1250000", "GBP", None),
        ("5k/mo", "5000", None, "month"),
        ("24 TEUR p.a.", "24000", "EUR", "year"),
        ("CHF 12'500 in total", "12500", "CHF", "total"),
        ("the annual fee is € 52,000.-", "52000", "EUR", "year"),
        ("SEK 9,500 per issue", "9500", "SEK", "issue"),
        ("1,400 a month", "1400", None, "month"),
        ("$ 30", "30", "USD", None),
        ("EUR 112.000 per contract year", "112000", "EUR", "year"),
        ("EUR 5,500 net per month", "5500", "EUR", "month"),
    ],
)
def test_money(text: str, amount: str, cur: str | None, period: str | None) -> None:
    m = one(text, "money").value
    assert isinstance(m, v.Money)
    assert (m.amount, m.currency, m.period) == (Decimal(amount), cur, period)


@pytest.mark.parametrize(
    "text", ["120k followers", "800m run", "TM-2026-014", "clause 12", "at 18:30", "the 400 m hurdles", "call +44 20 7946 0958"]
)
def test_not_money(text: str) -> None:
    assert not [m for m in v.find_all(text, REF) if m.value.kind == "money"]


def test_ranges_are_not_facts() -> None:
    for text in ("between €40k and €50k", "€40-50k", "somewhere between 30 and 40k"):
        got = [m for m in v.find_money(text)]
        assert got and all(m.spread for m in got), text
    assert not any(m.spread for m in v.find_money("from €40k to €50k"))


def test_a_changed_amount_without_currency_is_read_with_its_partner() -> None:
    got = v.find_money("they pay 1,400 a month instead of 1,250 and get more")
    assert [m.value.amount for m in got] == [Decimal(1400), Decimal(1250)]  # type: ignore[union-attr]


def test_precision_and_approximation() -> None:
    assert one("€48k", "money").value.tol == 500  # type: ignore[union-attr]
    assert one("€48.5k", "money").value.tol == 50  # type: ignore[union-attr]
    about = one("about €50,000", "money")
    assert about.approx and about.value.tol == 2500  # type: ignore[union-attr]
    assert one("€48,000 plus VAT", "money").value.taxed == "excl"  # type: ignore[union-attr]
    assert one("€48,000 incl. VAT", "money").value.taxed == "incl"  # type: ignore[union-attr]


def M(n: int, per: str | None = None, cur: str | None = "EUR", tol: int = 0, tax: str | None = None) -> v.Money:
    return v.Money(Decimal(n), cur, per, Decimal(tol), tax)


@pytest.mark.parametrize(
    ("a", "b", "term", "want"),
    [
        (M(48_000, "year"), M(4_000, "month"), None, True),
        (M(48_000, "year"), M(4_200, "month"), None, False),
        (M(12_000, "quarter"), M(48_000, "year"), None, True),
        (M(48_000), M(48_000, "year"), None, None),  # a period on one side only: a question (second audit)
        (M(48_000), M(4_000, "month"), None, None),
        (M(96_000, "total"), M(4_000, "month"), 24, True),
        (M(96_000, "total"), M(4_000, "month"), None, None),
        (M(48_000, cur="USD"), M(48_000), None, False),
        (M(48_000, tax="incl"), M(48_000, tax="excl"), None, None),
        (M(48_000, tol=500), M(48_300), None, True),
        (M(48_000, tol=500), M(48_600), None, False),
        (M(6_000, "episode"), M(48_000, "year"), None, None),
        (M(54_000, "total"), M(54_001, "season"), None, False),
        (M(48_000, cur=None), M(48_000), None, True),
    ],
)
def test_same_money(a: v.Money, b: v.Money, term: int | None, want: bool | None) -> None:
    assert v.same_money(a, b, term) is want
    assert v.same_money(b, a, term) is want


@pytest.mark.parametrize(
    ("text", "lo", "hi"),
    [
        ("until 31 March 2027", "2027-03-31", "2027-03-31"),
        ("March 3rd, 2026", "2026-03-03", "2026-03-03"),
        ("the 3rd day of April 2026", "2026-04-03", "2026-04-03"),
        ("03/04/2026", "2026-04-03", "2026-04-03"),
        ("05/27/2026", "2026-05-27", "2026-05-27"),
        ("4.5.26", "2026-05-04", "2026-05-04"),
        ("11 Mar 26", "2026-03-11", "2026-03-11"),
        ("in May 2026", "2026-05-01", "2026-05-31"),
        ("Mar-26", "2026-03-01", "2026-03-31"),
        ("end of March 2026", "2026-03-31", "2026-03-31"),
        ("mid-June 2026", "2026-06-10", "2026-06-20"),
        ("Q2 2026", "2026-04-01", "2026-06-30"),
        ("H2 2026", "2026-07-01", "2026-12-31"),
        ("end of 2027", "2027-12-24", "2027-12-31"),
        ("tomorrow", "2026-03-10", "2026-03-10"),
        ("yesterday", "2026-03-08", "2026-03-08"),
        ("next Friday", "2026-03-13", "2026-03-20"),
        ("last Friday", "2026-03-06", "2026-03-06"),
        ("by Friday", "2026-03-13", "2026-03-13"),
        ("in two weeks", "2026-03-21", "2026-03-25"),
        ("3 days ago", "2026-03-06", "2026-03-06"),
        ("end of last month", "2026-02-28", "2026-02-28"),
        ("end of the quarter", "2026-03-31", "2026-03-31"),
        ("the first of next month", "2026-04-01", "2026-04-01"),
        ("the 15th of next month", "2026-04-15", "2026-04-15"),
        ("by the 14th", "2026-03-14", "2026-03-14"),
        ("next year", "2027-01-01", "2027-12-31"),
        ("last month", "2026-02-01", "2026-02-28"),
        ("next quarter", "2026-04-01", "2026-06-30"),
        ("EOM", "2026-03-31", "2026-03-31"),
        ("this week", "2026-03-09", "2026-03-15"),
        ("on 2 January", "2026-01-02", "2026-01-02"),
        ("on 20 September", "2026-09-20", "2026-09-20"),
    ],
)
def test_dates(text: str, lo: str, hi: str) -> None:
    d = one(text, "date").value
    assert isinstance(d, v.DateRange)
    assert (d.lo.isoformat(), d.hi.isoformat()) == (lo, hi)


def test_dates_that_are_not() -> None:
    assert not v.find_dates("we may sign it", REF)
    assert not v.find_dates("31 February 2026", REF) or v.find_dates("31 February 2026", REF)[0].value.lo.month == 2  # type: ignore[union-attr]
    assert not v.find_dates("32/13/2026", REF)
    assert v.find_dates("03/04/2026", REF, day_first=False)[0].value.lo == date(2026, 3, 4)  # type: ignore[union-attr]


def test_same_date_by_precision_and_guessed_year() -> None:
    march = v.DateRange(date(2026, 3, 1), date(2026, 3, 31))
    assert v.same_date(march, v.DateRange(date(2026, 3, 14), date(2026, 3, 14)))
    assert not v.same_date(march, v.DateRange(date(2026, 4, 1), date(2026, 4, 1)))
    a, b = v.DateRange(date(2025, 9, 30), date(2025, 9, 30), True), v.DateRange(date(2026, 9, 30), date(2026, 9, 30), True)
    assert v.same_date(a, b)  # both years were guessed
    assert not v.same_date(a, v.DateRange(date(2026, 9, 30), date(2026, 9, 30)))  # one was written


@pytest.mark.parametrize(
    ("text", "days"),
    [
        ("net 30", 30),
        ("30 days net", 30),
        ("thirty (30) days", 30),
        ("two weeks", 14),
        ("a fortnight", 14),
        ("three months' notice", 91),
        ("a 24-month term", 730),
        ("N45", 45),
    ],
)
def test_durations(text: str, days: int) -> None:
    d = [m.value for m in v.find_all(text, REF) if m.value.kind == "duration"]
    assert len(d) == 1 and abs(d[0].days - days) < 2  # type: ignore[union-attr]


def test_duration_is_not_a_rate_or_an_age() -> None:
    assert (
        not v.find_durations("€4,000 a month") and not v.find_durations("two years ago") and not v.find_durations("twice a week")
    )
    assert v.same_duration(v.Duration(Decimal(30), "day"), v.Duration(Decimal(1), "month"))
    assert v.same_duration(v.Duration(Decimal(90), "day"), v.Duration(Decimal(3), "month"))
    assert not v.same_duration(v.Duration(Decimal(4), "week"), v.Duration(Decimal(1), "month"))


@pytest.mark.parametrize(
    ("text", "n"), [("12.5%", "12.5"), ("12 per cent", "12"), ("twelve percent", "12"), ("15 %", "15"), ("7,5 %", "7.5")]
)
def test_percent(text: str, n: str) -> None:
    assert one(text, "percent").value == v.Percent(Decimal(n))


@pytest.mark.parametrize(
    ("text", "n", "unit"),
    [("8 episodes of 45 minutes", 8, "episode"), ("an eight-episode series", 8, "episode"), ("12 short social clips", 12, "clip"), ("120k followers", 120_000, "follower"), ("6 x 30-minute episodes", 6, "episode"),
     ("10x reels", 10, "reel"), ("a dozen newsletters", 12, "newsletter"), ("twenty-six (26) episodes", 26, "episode"), ("crew of 9", 9, "crew"), ("4,000 copies", 4000, "copy"), ("nine matches", 9, "match")],
)  # fmt: skip
def test_counts(text: str, n: int, unit: str) -> None:
    c = one(text, "count").value
    assert (c.n, c.unit) == (Decimal(n), unit)  # type: ignore[union-attr]


def test_shown() -> None:
    assert (
        M(48_000, "year").shown() == "€48,000 per year"
        and v.Money(Decimal("9.5"), "SEK").shown() == "SEK 9.50"
        and M(5, "total").shown() == "€5 in total"
    )
    assert v.DateRange(date(2026, 3, 1), date(2026, 3, 31)).shown() == "March 2026"
    assert v.DateRange(date(2026, 3, 1), date(2026, 3, 9)).shown() == "1 Mar 2026 - 9 Mar 2026"
    assert (
        v.Duration(Decimal(1), "month").shown() == "1 month"
        and v.Percent(Decimal("12.50")).shown() == "12.5%"
        and v.Count(Decimal(3), "film").shown() == "3 film"
    )


@pytest.mark.parametrize(
    ("text", "n"),
    [
        ("twelve", 12),
        ("a dozen", 12),
        ("half a dozen", 6),
        ("48k", 48000),
        ("a", None),
        ("banana", None),
        ("1.250", 1250),
        ("1,5", "1.5"),
        ("2.5m", 2_500_000),
    ],
)
def test_any_number(text: str, n: object) -> None:
    assert v.any_number(text) == (None if n is None else Decimal(str(n)))


def test_parse_number_refuses_nonsense() -> None:
    for bad in ("", "abc", "1,,2", "1.2,3.4,5", "--", "1" * 40):
        assert v.parse_number(bad) is None
    assert v.parse_number("1.250", "m") == Decimal("1.25")
    assert v.parse_number("1.234.567,89") == Decimal("1234567.89")
    assert v.parse_words("nonsense") is None and v.parse_words("a hundred and twenty") == 120


@given(st.integers(0, 99_999_999), st.sampled_from([",", ".", " ", "'"]), st.booleans())
def test_grouped_numbers_round_trip(n: int, sep: str, cents: bool) -> None:
    text = f"{n:,}".replace(",", sep)
    if cents:
        text += ("," if sep == "." else ".") + "00"
    if n >= 1000 or cents:
        assert v.parse_number(text) == n


@given(st.integers(1, 9_999), st.sampled_from(["€{n}k", "EUR {n}k", "{n}k EUR", "{n} thousand euros"]))
def test_money_shapes(n: int, shape: str) -> None:
    got = v.find_money(shape.format(n=n))
    assert len(got) == 1 and got[0].value.amount == n * 1000  # type: ignore[union-attr]


@given(st.dates(date(2000, 1, 1), date(2090, 12, 31)), st.integers(0, 5))
def test_date_shapes(d: date, i: int) -> None:
    months = [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ]
    m = months[d.month - 1]
    text = [
        d.isoformat(),
        f"{d.day} {m} {d.year}",
        f"{m} {d.day}, {d.year}",
        f"{d.day:02d}.{d.month:02d}.{d.year}",
        f"the {d.day}th of {m} {d.year}",
        f"{d.day} {m[:3]} {d.year}",
    ][i]
    got = v.find_dates("on " + text, REF)
    assert len(got) == 1 and got[0].value == v.DateRange(d, d), text


@given(st.text(max_size=400))
def test_nothing_crashes_and_spans_are_inside(text: str) -> None:
    for m in v.find_all(text, REF):
        assert 0 <= m.start < m.end <= len(text)
    spans = sorted((m.start, m.end) for m in v.find_all(text, REF))
    assert all(a[1] <= b[0] for a, b in itertools.pairwise(spans))


@given(
    st.integers(1, 10**9),
    st.sampled_from([None, "year", "month", "quarter", "total", "episode"]),
    st.sampled_from([None, "EUR", "USD"]),
)
def test_money_equals_itself(n: int, per: str | None, cur: str | None) -> None:
    assert v.same_money(M(n, per, cur), M(n, per, cur)) is True


@given(st.dates(date(1990, 1, 31), date(2100, 1, 1)), st.integers(-600, 600))
def test_add_months_stays_in_month(d: date, n: int) -> None:
    x = v.add_months(d, n)
    if 1 <= x.year <= 9998 and x != d:
        assert (x.year * 12 + x.month) - (d.year * 12 + d.month) == n
    assert v.month_end(2028, 2) == date(2028, 2, 29) and v.month_end(2026, 12) + timedelta(1) == date(2027, 1, 1)
