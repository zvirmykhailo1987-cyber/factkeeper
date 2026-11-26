# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""26.11.2026, a blind set: minutes say "Mia hands the account to Jon", the model answers "Jon Weiss", and code looked for
the whole name in the line, found nothing and asked a person. A shorter name of the same person now counts; a name that
could be somebody else does not."""

from __future__ import annotations

from collections.abc import Callable

from conftest import CRM, PAGE, STAFF
from test_model import about, ask

from factkeeper.check import Analysis

Run = Callable[..., Analysis]
DEAL = "pages/deals/otter.md"
MINUTES = "sources/meetings/2026-05-04.md"


def files(line: str, staff: str = STAFF) -> dict[str, str]:
    return {
        DEAL: PAGE,
        "sources/crm/deals.csv": CRM,
        "sources/crm/staff.csv": staff,
        MINUTES: f"# Weekly, 4 May 2026\n\n{line}\n",
    }


def owner(a: Analysis, source: str) -> str:
    res = ask(a, about("owner: Mia Stone", "Mia Stone", "owner", "stale", "Jon Weiss", source))
    r = next(x for x in res.readings if x.words == "Mia Stone")
    return f"{r.verdict}: {r.why}"


def test_a_first_name_in_the_minutes_is_the_person_it_can_only_be(analyse: Run) -> None:
    line = "Otter Cup Film: Mia hands the account to Jon from 1 June. Agreed."
    got = owner(analyse(files(line)), line)
    assert "cannot be read" not in got and not got.startswith("supported")


def test_a_first_name_two_people_share_is_nobody(analyse: Run) -> None:
    line = "Otter Cup Film: Mia hands the account to Jon from 1 June. Agreed."
    two = STAFF + "Jon Okafor,jon.okafor@harbour.example,Editor,2025-01-01\n"
    assert owner(analyse(files(line, two)), line).startswith("question")
