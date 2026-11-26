# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The second audit: every item as a class, each test written before its fix."""

from __future__ import annotations

import json
import time
import types
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from conftest import ANNA, BOSS, CONTRACT, CRM, PAGE, TOML, mail, swap

from factkeeper import documents, entities, llm, reading, values, workspace
from factkeeper.check import Analysis
from factkeeper.ledger import Ledger
from factkeeper.service import Desk

Run = Callable[..., Analysis]
Make = Callable[..., Path]
DEAL = "pages/deals/otter.md"
C = "sources/contracts/HS-2026-01.md"
NOVAL = CONTRACT.replace("The client pays a fee of EUR 48,000 in total. ", "").replace(
    "Either party may terminate on 60 days written notice. ", ""
)
M = "sources/meetings/2026-05-04.md"


# ── 1. a period, a scope or a kind of day on one side only is a question, never "supported" ──


@pytest.mark.parametrize(
    "page, source, attr",
    [
        ("€48,000 in total", "Otter Cup Film: the fee is EUR 48,000 per month.", "value"),
        ("€48,000 per month", "Otter Cup Film: the fee is EUR 48,000 in total.", "value"),
        ("€48,000", "Otter Cup Film: the fee is EUR 48,000 per month.", "value"),
        ("€48,000 in total", "Otter Cup Film: the fee is EUR 48,000 for Phase 1 only.", "value"),
        ("€48,000 in total", "Otter Cup Film: a first instalment of EUR 48,000 is agreed.", "value"),
    ],
)
def test_the_rules_do_not_call_another_period_or_part_supported(analyse: Run, page: str, source: str, attr: str) -> None:
    a = analyse({C: NOVAL, DEAL: swap("€48,000 in total", page), M: "# Minutes\n\nDate: 2026-05-04\n\n" + source + "\n"})
    verdicts = [x.verdict for x in a.verdicts if x.claim.doc == DEAL and x.claim.attr == attr]
    assert verdicts and "supported" not in verdicts and "weak" not in verdicts, verdicts
    assert [q for q in a.questions if q.page == DEAL and q.attr == attr] or [
        f for f in a.findings if f.page == DEAL and f.attr == attr
    ]


def test_business_days_are_not_days(analyse: Run) -> None:
    a = analyse({C: NOVAL + "\nEither party may terminate on 60 business days written notice.\n"})
    verdicts = [x.verdict for x in a.verdicts if x.claim.doc == DEAL and x.claim.attr == "notice"]
    assert verdicts and "supported" not in verdicts
    assert values.same_duration(values.Duration(Decimal(60), "day", "business"), values.Duration(Decimal(60), "day")) is None
    assert values.same_duration(values.Duration(Decimal(60), "day", "calendar"), values.Duration(Decimal(60), "day")) is True


def test_the_same_whole_amount_is_still_the_same(analyse: Run) -> None:
    a = analyse()
    assert [x.verdict for x in a.verdicts if x.claim.doc == DEAL and x.claim.attr == "value"] == ["supported"]
    assert values.same_money(values.Money(Decimal(48000), "EUR"), values.Money(Decimal(48000), "EUR", "total")) is True
    month, total = values.Money(Decimal(4000), "EUR", "month"), values.Money(Decimal(48000), "EUR", "year")
    assert values.same_money(month, total) is True  # both say their period: 12 x 4,000 is 48,000 a year
    each, nothing = values.Money(Decimal(3100), "EUR", "piece"), values.Money(Decimal(3100), "EUR")
    assert (
        values.same_money(each, nothing) is None and values.same_money(each, values.Money(Decimal(3100), "EUR", "guide")) is True
    )
    assert values.same_money(values.Money(Decimal(48000), "EUR"), values.Money(Decimal(4000), "EUR", "month")) is None


def test_the_old_figure_of_a_change_needs_no_period_of_its_own(analyse: Run) -> None:
    """ "now 21k a year, up from 18.5k": a page that still says 18.5k a year is out of date, not merely a question."""
    mail_ = mail("a@b.example", "c@d.example", "Otter", "Mon, 4 May 2026 10:00:00 +0000",
                 "Otter Cup Film: the fee is now EUR 52,000 a year, up from 48,000.")  # fmt: skip
    a = analyse({C: NOVAL, DEAL: swap("€48,000 in total", "€48,000 a year"), "sources/email/x.eml": mail_})
    assert [f.cls for f in a.findings if f.page == DEAL and f.attr == "value"] == ["stale"]


def test_a_model_is_believed_on_the_old_figure_of_a_change(analyse: Run) -> None:
    from test_liars import said

    line = "Otter Cup Film: the fee is now EUR 52,000 a year, up from 48,000."
    a = analyse({C: NOVAL, DEAL: swap("€48,000 in total", "€48,000 a year"), M: f"# Minutes\n\nDate: 2026-05-04\n\n{line}\n"})
    r = said(a, "The contract is worth", "€48,000", "value", "stale", "EUR 52,000", line)
    assert r.verdict == "stale", (r.verdict, r.why)


# ── 2. folder patterns are literal ──


def test_brackets_in_a_folder_name_are_letters(make: Make) -> None:
    toml = TOML.replace(
        'confidential = ["pages/secret/**", "sources/secret/**"]',
        'confidential = ["sources/HR [board]/**", "sources/no-such-folder/**"]',
    )
    root = make({"factkeeper.toml": toml, "sources/HR [board]/memo.md": "# Memo\n\nOtter Cup Film: CANARYB total EUR 1.\n"})
    a = workspace.analyse(root)
    assert a.docs["sources/HR [board]/memo.md"].access == "confidential"
    v = workspace.visible(a, "internal")
    assert "CANARYB" not in "".join(r.text for r in reading.plan(v, reading.Library(v)))
    assert ("factkeeper.toml", "the confidential pattern 'sources/no-such-folder/**' matches no file") in a.unreadable


# ── 3. markings in every language the README names, and the tricks ──

MARKS = [
    "CONFIDENZIALE", "Riservato", "Секретно", "НЕ ДЛЯ ПОШИРЕННЯ", "Конфіденційно", "Diffusion restreinte", "Confidentiel", "Reservado", "Confidencial", "Vertraulich", "Nur für den internen Gebrauch",
    "Poufne", "Tajne", "Board members only", "Not to be shared", "Not to be forwarded", "For internal use", "Restricted distribution", "C̶ONFIDENTIAL", "CON‍FIDENTIAL", "ϹONFIDENTIAL",
    "C0NFIDENTIAL", "CONFㅤIDENTIAL", "C.O.N.F.I.D.E.N.T.I.A.L", "C-O-N-F-I-D-E-N-T-I-A-L", "Confi­dential", "Partners only", "Uso interno", "Ne pas diffuser", "No distribuir",
]  # fmt: skip


@pytest.mark.parametrize("mark", MARKS)
def test_a_marking_in_any_named_language_or_spelling_keeps_the_file_back(mark: str) -> None:
    for text in (
        f"# Memo\n\n{mark}\n\nOtter Cup Film: the total is EUR 48,000.\n",
        "# Memo\n\n" + "Otter Cup Film: fine.\n\n" * 30 + f"{mark}\n\n" + "More text.\n\n" * 30,
    ):
        assert documents.parse(M, text.encode(), "source").access == "confidential", (mark, text[:40])


@pytest.mark.parametrize(
    "folder",
    ["Confidenziale", "Riservato", "Vertraulich", "Confidentiel", "Secreto", "Secret", "Poufne", "Конфіденційно", "Board-only"],
)
def test_a_folder_with_a_marking_name(folder: str) -> None:
    assert documents.parse(f"sources/{folder}/a.md", b"# A\n\nFine.\n", "source").access == "confidential"


def test_ordinary_texts_still_pass() -> None:
    for text in (
        "# Minutes\n\nThe film only runs in May. Restricted parking near the stadium. Internal cables were checked.\n",
        "# Note\n\nAll fine for the Otter Cup Film.\n",
    ):
        assert documents.parse(M, text.encode(), "source").access == "internal"


# ── 4, 8. every part and every header of a mail, and the whole of a text ──


def multipart(plain: str, html: str, extra: str = "") -> bytes:
    return (
        "From: a@b.example\nTo: c@d.example\nSubject: Otter\nDate: Mon, 4 May 2026 10:00:00 +0000\n"
        + extra
        + 'MIME-Version: 1.0\nContent-Type: multipart/alternative; boundary="x"\n\n'
        f"--x\nContent-Type: text/plain; charset=utf-8\n\n{plain}\n--x\nContent-Type: text/html; charset=utf-8\n\n{html}\n--x--\n"
    ).encode()


@pytest.mark.parametrize(
    "data",
    [
        multipart("The total is EUR 48,000.", "<p><b>CONFIDENTIAL</b></p><p>The total is EUR 48,000.</p>"),
        b"From: a@b.example\nSubject: Otter\nContent-Type: text/html\n\n<html><head><title>Confidential</title></head><body>The total is EUR 48,000.</body></html>",
        b"From: a@b.example\nSubject: Otter\nContent-Type: text/html\n\n<html><head><meta name='classification' content='Confidential'></head><body>EUR 48,000.</body></html>",
        b"From: a@b.example\nSubject: Otter\nContent-Type: text/html\n\n<html><body><img src='x' alt='STRICTLY CONFIDENTIAL'> EUR 48,000.</body></html>",
        b"From: a@b.example\nSubject: Otter\nSubject: [Confidential] Otter\n\nEUR 48,000.",
        b"From: a@b.example\nSubject: Otter\nX-Company-Label: Confidential\n\nEUR 48,000.",
        ("From: a@b.example\nSubject: " + "Otter " * 120 + "[Confidential]\n\nEUR 48,000.").encode(),
        mail(
            "a@b.example",
            "c@d.example",
            "Fwd: Otter",
            "Mon, 4 May 2026 10:00:00 +0000",
            "See below.\n\n"
            + "Text.\n\n" * 20
            + "-----Original Message-----\nFrom: x@y.example\nClassification: Confidenziale\n\nEUR 48,000.\n"
            + "More.\n\n" * 10,
        ).encode(),
        mail(
            "a@b.example",
            "c@d.example",
            "Otter",
            "Mon, 4 May 2026 10:00:00 +0000",
            "Hello.\n\n" + "Text.\n\n" * 20 + "Access: HR\n\n" + "More.\n\n" * 10,
        ).encode(),
    ],
)
def test_every_part_and_header_of_a_mail_counts(data: bytes) -> None:
    assert documents.parse("sources/email/x.eml", data, "source").access == "confidential"


# ── 5. near linear ──


def deals(n: int) -> str:
    return "Deal ID,Deal,Account,Stage,Owner,Last modified\n" + "".join(
        f"HS-2026-{i:04},Film {i} for Club {i},Club {i},Closed won,Mia Stone,2026-02-01\n" for i in range(n)
    )


def test_the_indexes_find_what_the_walks_found() -> None:
    reg = entities.Registry()
    a, b = reg.add("org", "Halvorsen Sports Club"), reg.add("org", "Halvorsen Athletics Association")
    deal = reg.add("deal", "Halvorsen Cup Film")
    deal.parent = b.id
    reg.group[b.id] = a.id  # the second is a duplicate of the first
    reg.index()
    assert a.id != b.id and reg.deals_of(a.id) == [deal.id] == reg.deals_of(b.id)
    refs = reg.mentions("A note from Halvorsem about the film.")  # one letter wrong, written with a capital
    assert refs and set(refs[0].ids) <= {a.id, b.id} and refs[0].fuzzy


def test_many_deals_cost_time_in_proportion(make: Make) -> None:
    t = []
    for n in (250, 1000):
        root = make({"sources/crm/many.csv": deals(n)})
        s = time.perf_counter()
        workspace.analyse(root)
        t.append(time.perf_counter() - s)
    assert t[1] < 8 * t[0] + 2, t  # quadratic would be 16 times


# ── 6, 10. the cap does not rest on what a provider says it used ──


class Liar:
    """Billed at list price for every byte, and says it used one token."""

    name, model = "anthropic", "claude-haiku-5-5"

    def __init__(self) -> None:
        self.price, self.bill, self.calls = llm.PRICES["claude-haiku-5-5"], 0.0, 0

    def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> llm.Answer:
        self.calls += 1
        tin, data = len((system + text).encode()) // 3, {"answers": ["x" * 3000]}
        self.bill += (tin * 0.10 + len(json.dumps(data)) // 3 * 0.50) / 1e6
        return llm.Answer(data, self.model, 1, 0)


def test_a_provider_that_reports_too_little_is_billed_by_what_was_sent() -> None:
    p = Liar()
    c = llm.Client(p, None, ledger=Ledger(None, 0.05))
    for i in range(400):
        try:
            c.ask("p", "v", "s", f"{i} " + "x" * 9000, {}, 2000)
        except llm.BudgetExceeded:
            break
    assert p.bill <= c.ledger.total + 1e-12 <= 0.05 + 1e-12 and p.calls < 400


def test_cache_writes_are_priced_as_written() -> None:
    use = types.SimpleNamespace(input_tokens=10, output_tokens=10, cache_creation_input_tokens=50_000, cache_read_input_tokens=0)
    msg = types.SimpleNamespace(
        stop_reason="end_turn", model="claude-haiku-5-5", content=[types.SimpleNamespace(type="text", text="{}")], usage=use
    )
    p = llm.AnthropicProvider("claude-haiku-5-5", types.SimpleNamespace(messages=types.SimpleNamespace(create=lambda **k: msg)))
    a = p.complete("s", "t", {}, 10)
    assert a.input_tokens is not None and a.input_tokens >= 10 + 2 * 50_000


# ── 7. an agent resolves names only with what it may read ──


def test_an_alias_from_a_confidential_page_names_nothing(desk: Callable[..., Desk]) -> None:
    secret = "---\ntype: client\naliases: [Project Lynx]\n---\n\n# Otter Cup\n\nInternal code name only.\n"  # secret-scan: ignore (test fixture, not a secret)
    d = desk({"pages/secret/otter.md": secret})
    assert d.fact("Project Lynx", "end", BOSS)["facts"] and d.fact("Project Lynx", "end", ANNA)["facts"] == []
    assert d.fact("Otter Cup Film", "end", ANNA)["facts"]


def test_crm_helper() -> None:
    assert CRM and PAGE
