# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""26.11.2026, a blind set: deals not named from the start of their client's name were filed under nobody, so no source
about the client counted as a source about the deal, and the model's right answers were turned into questions."""

from __future__ import annotations

import pytest
from test_reading import parse

from factkeeper.entities import build, core

CLIENTS = "client,domain,contact\n{}\n"


def family(files: dict[str, str], deal: str) -> str:
    reg = build(parse(files), "Harbour Studio", "harbour.example")
    return reg.family(reg.rep("deal:" + " ".join(core(deal))))


@pytest.mark.parametrize(
    ("deal", "orgs", "want"),
    [
        ("Leek plants from Wierzba Sad", ["Wierzba Sad,wierzba.example,Ewa Nowak"], "org:wierzba sad"),
        ("Oak Hill Primary re-roof", ["Oak Hill School Board,oakhill.example,Lorna Hale"], "org:oak hill school board"),
        ("Ortega service plan", ["Ortega Cold Storage,ortega.example,Casey Long"], "org:ortega cold storage"),
        # not when the shared words are common ones
        ("Blue Star relaunch", ["Blue Star Rowing,bluestar.example,Ana Lee"], "deal:blue star relaunch"),
        # not when two clients would fit
        ("Oak Hill re-roof", ["Oak Hill School Board,a.example,A B", "Oak Hill Farm,b.example,C D"], "deal:oak hill re roof"),
    ],
)
def test_a_deal_belongs_to_a_client_whose_name_it_contains(deal: str, orgs: list[str], want: str) -> None:
    files = {"sources/crm/accounts.csv": CLIENTS.format("\n".join(orgs)), "pages/deals/x.md": f"# {deal}\n\nStatus: live.\n"}
    assert family(files, deal) == want


def test_a_deal_belongs_to_the_client_of_the_only_contract_that_names_it() -> None:
    contract = (
        "# Agreement\n\nThis agreement is made between Klinik Verbund Ahorn and Harbour Studio.\n\n"
        "1. Harbour Studio delivers the hospital bread to the wards every morning.\n"
    )
    files = {
        "sources/crm/accounts.csv": CLIENTS.format("Klinik Verbund Ahorn,ahorn.example,Ute Kramm"),
        "sources/contracts/ahorn.md": contract,
        "pages/deals/x.md": "# Ahorn hospital bread\n\nStatus: live.\n",
    }
    assert family(files, "Ahorn hospital bread") == "org:klinik verbund ahorn"
    files["sources/contracts/fjord.md"] = contract.replace("Klinik Verbund Ahorn", "Nordkai Catering")
    files["sources/crm/accounts.csv"] += "Nordkai Catering,nordkai.example,Ola Dahl\n"
    assert family(files, "Ahorn hospital bread") == "deal:ahorn hospital bread"  # two contracts name it: nobody's
