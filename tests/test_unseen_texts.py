# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What the fourth and fifth batch of unseen texts taught: each case failed on its first run."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

import pytest
from conftest import BASE, CONTRACT, CRM, INDEX, PAGE, mail, swap
from test_reading import parse, read, said

from factkeeper import values
from factkeeper.check import Analysis
from factkeeper.documents import source_kind
from factkeeper.entities import build

Run = Callable[..., Analysis]
DEAL = "pages/deals/otter.md"
FRM, TO = "Mia Stone <mia@harbour.example>", "Paul Reed <paul.reed@ottercup.example>"


def test_a_table_with_an_empty_header_is_a_list_of_fields(analyse: Run) -> None:
    table = PAGE + "\n| | |\n|---|---|\n| Final delivery | 28 August 2026 |\n| Usage | Benelux and France |\n"
    a = analyse({DEAL: table})
    got = {(c.attr, c.shown) for c in a.claims[DEAL]}
    assert ("delivery", "28 August 2026") in got and ("territory", "Benelux and France") in got


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("# Production agreement\n\n9 January 2026\n\nWe make a podcast.", "contract"),
        ("ORDER CONFIRMATION\n\nClient: Otter Cup", "contract"),
        ("# Notes from the contract call\n\nNothing signed.", "note"),
        ("# Draft agreement\n\nNot signed.", "note"),
    ],
)
def test_a_paper_is_known_by_its_title(text: str, kind: str) -> None:
    assert source_kind("sources/deals/x.md", text) == kind


def test_a_deal_belongs_to_the_only_client_its_page_names() -> None:
    page = "# Deep Water\n\nOtter Cup pays €1,150 an episode. Status: live.\n"
    docs = parse({"sources/crm/accounts.csv": BASE["sources/crm/accounts.csv"], "pages/shows/deep-water.md": page})
    reg = build(docs, "Harbour Studio", "harbour.example")
    assert reg.family("deal:deep water") == "org:otter cup"
    two = page + "\nMarlin Foods sponsors one episode.\n"
    docs = parse(
        {
            "sources/crm/accounts.csv": BASE["sources/crm/accounts.csv"] + "Marlin Foods,marlin.example,Lea Hart\n",
            "pages/shows/deep-water.md": two,
        }
    )
    assert build(docs, "Harbour Studio", "harbour.example").family("deal:deep water") == "deal:deep water"


@pytest.mark.parametrize(
    ("text", "attr", "want"),
    [
        ("Otter Cup Film\n\nPeriod: 1 March 2026 to 31 October 2026.", "end", [("31 October 2026", "asserted")]),
        ("Otter Cup Film: we start on 1 April and wrap by the end of September.", "end", [("30 September 2026", "asserted")]),
        (
            "Otter Cup Film: between 2 February and 13 December 2026.",
            "start",
            [("2 February 2026", "asserted")],
        ),
        ("Either party may end the Otter Cup Film with 90 days' notice.", "notice", [("90 days", "asserted")]),
        ("Term of the Otter Cup Film: 1 July 2025 to 30 June 2026, two months' notice.", "notice", [("2 months", "asserted")]),
        ("Mia, about the Otter Cup Film: I am off from tomorrow until January.", "end", []),
        ("The producer of the Otter Cup Film is Harbour Studio.", "producer", []),
        ("We are talking about a fee of €18,000 for the Otter Cup Film.", "value", [("€18,000", "proposed")]),
        ("The Otter Cup Film goes out in Austria, usage in Austria, Germany and Switzerland.", "territory", [("Austria, Germany and Switzerland", "asserted")]),
        ("On the Otter Cup Film we work for no other sports drink brand.", "exclusivity", [("no other sports drink brand", "asserted")]),
    ],
)  # fmt: skip
def test_wordings(text: str, attr: str, want: list[tuple[str, str]]) -> None:
    got = said(text, attr)
    assert [m for _, m in got] == [m for _, m in want]
    if attr in ("end", "start", "notice", "value"):
        assert got == want


def test_one_year_for_both_dates_also_over_new_year() -> None:
    a, b = values.find_dates("from 1 October to 31 March 2027", date(2026, 9, 5))
    assert a.value == values.DateRange(date(2026, 10, 1), date(2026, 10, 1)) and b.value.lo == date(2027, 3, 31)  # type: ignore[union-attr]


def test_each_compares_with_per_thing_but_not_with_a_year() -> None:
    each, guide, year = (values.Money(values.Decimal(n), "EUR", p) for n, p in ((3100, "piece"), (2900, "guide"), (2900, "year")))
    same = values.Money(values.Decimal(3100), "EUR", "guide")
    assert values.same_money(each, guide) is False and values.same_money(each, same) is True
    assert values.same_money(each, year) is None


def test_the_people_page_makes_people_and_titles() -> None:
    page = "# Who is who\n\nNora Beck - Editor\nJon Weiss (Managing Partner), Mia Stone (Social Lead), Tom Hale, Producer\n"
    claims = read(page, "pages/people.md")
    roles = {(c.scope[0], c.value.shown()) for c in claims if c.attr == "role"}
    assert ("person:nora beck", "Editor") in roles and ("person:jon weiss", "Managing Partner") in roles
    assert ("person:jon weiss", "Social Lead") not in roles and ("person:mia stone", "Social Lead") in roles


def test_retired_and_taken_over(analyse: Run) -> None:
    m = mail(
        "Rita Lange <rita.lange@ottercup.example>",
        FRM,
        "Otter Cup Film",
        "Tue, 08 Sep 2026 09:30:00 +0200",
        "Dear Mia,\n\nPaul has retired at the end of August, I look after media for the Otter Cup Film from now on.",
    )
    f = next(x for x in analyse({"sources/email/r.eml": m}).findings if x.attr == "contact")
    assert f.cls == "stale" and f.correct_shown == "Rita Lange"


def test_the_same_web_address_or_a_missing_space_makes_a_duplicate(analyse: Run) -> None:
    a = analyse(
        {
            "pages/clients/tarn.md": "# Tarn Valley Tourism\n\nOwner: Mia Stone. Status: active. Contact: Lea Hart, lea@tarn.example\n",
            "pages/clients/tarn2.md": "# Tarn Valley Tourist Board\n\nwww.tarn.example\n",
            "pages/clients/mira.md": "# Mira Sportswear\n\nStatus: active.\n",
            "pages/clients/mira2.md": "# Mira Sports Wear\n\nStatus: lead.\n",
        }
    )
    assert {f.page for f in a.findings if f.cls == "duplicate_entity"} >= {"pages/clients/tarn2.md"} or {
        f.related[0] for f in a.findings if f.cls == "duplicate_entity"
    } >= {"pages/clients/tarn2.md"}
    assert sum(f.cls == "duplicate_entity" for f in a.findings) == 2


def test_a_column_says_per_episode(analyse: Run) -> None:
    a = analyse({"pages/m.csv": "Deal,Fee (EUR),Basis\nOtter Cup Film,1150,per episode\n", "pages/index.md": INDEX})
    (c,) = (x for x in a.claims["pages/m.csv"] if x.value.kind == "money")
    assert c.attr == "rate" and c.value.period == "episode"  # type: ignore[union-attr]


def test_a_budget_that_is_the_price_is_not_a_missing_price(analyse: Run) -> None:
    page = swap("The contract is worth €48,000 in total.", "Budget: €48,000.")
    a = analyse({DEAL: page})
    assert not [f for f in a.findings if f.attr in ("value", "budget")]
    b = analyse({DEAL: swap("The contract is worth €48,000 in total.", "Budget: €20,000.")})
    assert [f.cls for f in b.findings if f.attr == "value"] == ["missing_field"]


def test_the_same_number_of_nearly_the_same_thing(analyse: Run) -> None:
    c = CONTRACT.replace("Tallow delivers 4 films.", "Tallow covers fourteen races and reports on each.")
    ok = analyse({DEAL: PAGE + "\nWe write 14 race reports.\n", "sources/contracts/HS-2026-01.md": c})
    assert not [f for f in ok.findings if f.attr.startswith("count")]


def test_a_rule_list_is_a_decision_list(analyse: Run) -> None:
    page = "# Rules\n\n| Rule | Agreed on | By |\n|---|---|---|\n| No work starts without a signed order form | 9 February 2026 | Jon Weiss |\n"
    a = analyse(
        {
            "pages/rules.md": page,
            "sources/meetings/2026-02-16.md": "# 16 February 2026\n\nDecided by Jon Weiss: no work starts without a signed order form.\n",
        }
    )
    f = next(x for x in a.findings if x.page == "pages/rules.md" and x.attr == "decided_on")
    assert f.cls == "contradicted" and f.correct == values.DateRange(date(2026, 2, 16), date(2026, 2, 16))


def test_customer_is_a_status(analyse: Run) -> None:
    crm = CRM.replace("Closed won", "Customer").replace("2026-02-01", "2026-03-24")
    a = analyse({DEAL: swap("status: active", "status: lead"), "sources/crm/deals.csv": crm})
    assert [f.cls for f in a.findings if f.attr == "status"] == ["stale"]
