# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""26.11.2026, the first hidden set, studied after it stopped being blind: a model said stale and code said contradicted.

- 'Head of Accounts from 1 November (so far client services lead)': the old value stands in the same line, marked "so far".
- 'Substantial Completion: August 14, 2026.' in the contract was taken for a line headed by another party's name, so the
  older line that agrees with the page did not count."""

from __future__ import annotations

from collections.abc import Callable

from conftest import CRM, PAGE, STAFF
from test_model import about, ask

from factkeeper import verify
from factkeeper.check import Analysis

Run = Callable[..., Analysis]


def test_so_far_marks_the_old_value() -> None:
    for line in ("Head of Accounts from 1 November (so far client services lead).", "now 13 sites, until now 11"):
        assert verify._OLD.search(line)


def test_the_pages_own_label_in_a_contract_is_no_party(analyse: Run) -> None:
    page = PAGE + "\nSubstantial completion: 14 August 2026\n"
    contract = "# Agreement\n\nThis agreement is made between Otter Cup and Harbour Studio on 1 March 2026.\n\nSubstantial Completion: 14 August 2026.\n"
    change = "# Change order 1\n\nDated 5 June 2026. Otter Cup and Harbour Studio agree: Substantial Completion is changed to 21 August 2026.\n"
    a = analyse(
        {
            "pages/deals/otter.md": page,
            "sources/crm/deals.csv": CRM,
            "sources/crm/staff.csv": STAFF,
            "sources/contracts/otter.md": contract,
            "sources/contracts/otter-co1.md": change,
        }
    )
    res = ask(
        a,
        about(
            "Substantial completion",
            "14 August 2026",
            "end",
            "stale",
            "21 August 2026",
            "Substantial Completion is changed to 21 August 2026",
        ),
    )
    r = next(x for x in res.readings if x.words == "14 August 2026")
    assert r.verdict == "stale", r.why


def test_the_old_value_marked_so_far_in_the_changing_line_makes_it_stale(analyse: Run) -> None:
    line = "Otter Cup Film: Mia Stone is Head of Accounts from 1 June (so far producer). Agreed."
    a = analyse(
        {
            "pages/deals/otter.md": PAGE + "\nMia Stone is the producer of the Otter Cup Film.\n",
            "sources/crm/deals.csv": CRM,
            "sources/crm/staff.csv": STAFF,
            "sources/meetings/2026-05-04.md": f"# Weekly, 4 May 2026\n\n{line}\n",
        }
    )
    res = ask(a, about("Mia Stone is the producer", "producer", "role", "stale", "Head of Accounts", line))
    r = next(x for x in res.readings if x.words == "producer")
    assert r.verdict == "stale", r.why
