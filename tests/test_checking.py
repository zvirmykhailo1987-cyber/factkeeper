# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Verdicts, findings of every class, access levels, and corrections in the page's own style."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal

import pytest
from conftest import BASE, CONTRACT, CRM, INDEX, PAGE, mail, swap

from factkeeper import check, propose, values, workspace
from factkeeper.check import Analysis, Finding
from factkeeper.extract import Claim

Run = Callable[..., Analysis]
DEAL = "pages/deals/otter.md"


def found(a: Analysis) -> list[tuple[str, str, str]]:
    return [(f.cls, f.attr, f.page) for f in a.findings]


def verdict(a: Analysis, attr: str) -> str:
    return next(v.verdict for v in a.verdicts if v.claim.attr == attr)


def the(a: Analysis, cls: str) -> Finding:
    got = [f for f in a.findings if f.cls == cls]
    assert len(got) == 1, found(a)
    return got[0]


def note(text: str, when: str = "2026-06-01") -> dict[str, str]:
    return {f"sources/meetings/{when}.md": f"Date: {when}\n\n{text}\n"}


# ── the base workspace holds ──


def test_a_true_page_has_no_findings(analyse: Run) -> None:
    a = analyse()
    assert found(a) == [] and a.questions == []
    assert {v.verdict for v in a.verdicts} == {"supported"} and len(a.verdicts) == 7


# ── contradicted and stale ──


def test_contradicted_when_no_source_ever_said_it(analyse: Run) -> None:
    f = the(analyse({DEAL: swap("€48,000", "€49,000")}), "contradicted")
    assert f.attr == "value" and f.shown == "€49,000" and isinstance(f.correct, values.Money) and f.correct.amount == 48_000
    assert f.evidence[0].doc == "sources/contracts/HS-2026-01.md" and "EUR 48,000" in f.evidence[0].quote
    assert "contract of 10 January 2026 gives" in f.detail


def test_stale_when_a_newer_source_changes_it(analyse: Run) -> None:
    am = (
        "# Amendment to HS-2026-01\n\nDated 4 May 2026\n\n1. The fee of EUR 48,000 in total is replaced by EUR 52,000 in total.\n"
    )
    f = the(analyse({"sources/contracts/HS-2026-01-amendment.md": am}), "stale")
    assert f.attr == "value" and f.correct.amount == 52_000 and "It was right until the amendment of 4 May 2026" in f.detail  # type: ignore[union-attr]
    assert {e.relation for e in f.evidence} >= {"current", "earlier"}


def test_the_page_that_already_says_the_new_value_holds(analyse: Run) -> None:
    am = (
        "# Amendment to HS-2026-01\n\nDated 4 May 2026\n\n1. The fee of EUR 48,000 in total is replaced by EUR 52,000 in total.\n"
    )
    assert found(analyse({"sources/contracts/HS-2026-01-amendment.md": am, DEAL: swap("€48,000", "€52k")})) == []


def test_an_offer_never_changes_a_fact(analyse: Run) -> None:
    assert found(analyse(note("Would they consider a fee of €60k for the Otter Cup Film?"))) == []
    f = the(
        analyse({**note("Our ballpark for the Otter Cup Film fee would be €60k."), DEAL: swap("€48,000", "€60,000")}),
        "contradicted",
    )
    assert "only an offer" in f.detail


def test_a_casual_message_does_not_outrank_a_contract(analyse: Run) -> None:
    a = analyse({**note("The Otter Cup Film fee of €50,000 is fine."), DEAL: PAGE})
    assert found(a) == []
    b = analyse({**note("The Otter Cup Film fee of €50,000 is fine."), DEAL: swap("€48,000 in total", "€50,000")})
    assert found(b) == [] and [q.why for q in b.questions] == ["the sources disagree and neither clearly replaces the other"]


def test_an_agreed_change_in_minutes_does(analyse: Run) -> None:
    f = the(analyse(note("Agreed: the Otter Cup Film fee goes from €48k to €50k.")), "stale")
    assert f.correct.amount == 50_000  # type: ignore[union-attr]


def test_an_older_source_never_overrides(analyse: Run) -> None:
    assert found(analyse(note("Agreed: the Otter Cup Film fee goes from €44k to €46k.", "2025-12-01"))) == []


def test_a_crm_row_without_its_own_date_settles_nothing(analyse: Run) -> None:
    undated = CRM.replace(",Last modified", "").replace(",2026-02-01", "").replace("Mia Stone", "Jon Weiss")
    a = analyse({"sources/crm/deals.csv": undated})
    assert verdict(a, "owner") == "supported"
    dated = CRM.replace("Mia Stone", "Jon Weiss").replace("2026-02-01", "2026-08-01")
    assert the(analyse({"sources/crm/deals.csv": dated}), "stale").attr == "owner"


def test_same_fact_on_another_basis(analyse: Run) -> None:
    assert found(analyse({DEAL: swap("€48,000 in total", "€4,000 a month")})) == []  # twelve months from start to end
    a = analyse(
        {
            DEAL: swap("€48,000 in total", "€48,000 incl. VAT"),
            "sources/contracts/HS-2026-01.md": CONTRACT.replace("EUR 48,000 in total", "EUR 48,000 excluding VAT"),
        }
    )
    assert [q.attr for q in a.questions] == ["value"] and found(a) == []


def test_status_follows_its_life(analyse: Run) -> None:
    f = the(analyse(note("Otter Cup terminated the Otter Cup Film.")), "stale")
    assert f.attr == "status" and f.correct.norm == "ended"  # type: ignore[union-attr]
    g = the(analyse({DEAL: swap("status: active", "status: in negotiation")}), "stale")
    assert g.attr == "status" and "moved on" not in g.title


def test_contact_replaced(analyse: Run) -> None:
    f = the(analyse(note("Rita Lange replaces Paul Reed as contact at Otter Cup.")), "stale")
    assert f.attr == "contact" and f.correct_shown == "Rita Lange"
    assert found(analyse({DEAL: swap("Paul Reed", "Rita Lange")})) == []  # she works for the client, nobody said she was replaced


def test_rejected_class_key_is_stable_and_changes_with_the_facts(analyse: Run) -> None:
    a = the(analyse({DEAL: swap("€48,000", "€49,000")}), "contradicted")
    b = the(analyse({DEAL: swap("€48,000", "€49,000").replace("# Otter", "\n\n# Otter")}), "contradicted")
    c = the(analyse({DEAL: swap("€48,000", "€47,000")}), "contradicted")
    assert a.key == b.key != c.key


# ── unsupported, questions ──


def test_no_source_is_asked_about_never_accused(analyse: Run) -> None:
    a = analyse({DEAL: PAGE + "\nThere is a kill fee of €4,500.\n"})
    (q,) = a.questions
    assert found(a) == [] and (q.topic, q.attr, q.evidence) == ("no_source", "kill_fee", [])
    b = analyse(
        {
            DEAL: PAGE + "\nThere is a kill fee of €4,500.\n",
            **note("Could we ask for a kill fee of €4,500 on the Otter Cup Film?"),
        }
    )
    (q,) = b.questions
    assert q.evidence[0].relation == "proposed" and "only as a proposal" in q.why
    twice = analyse({DEAL: PAGE + "\nThere is a kill fee of €4,500. The kill fee is 4,500 euros.\n"})
    assert len(twice.questions) == 1


def test_unclear_text_is_a_question_not_an_accusation(analyse: Run) -> None:
    a = analyse({DEAL: PAGE + "\nTravel is capped at 2,900 euros for the crew.\n"})
    assert found(a) == [] and len(a.questions) == 1 and a.questions[0].shown == "2,900 euros"


def test_price_per_piece_times_pieces_supports_the_total(analyse: Run) -> None:
    c = CONTRACT.replace("a fee of EUR 48,000 in total", "EUR 12,000 per film")
    assert verdict(analyse({"sources/contracts/HS-2026-01.md": c, "sources/crm/deals.csv": CRM}), "value") == "weak"


def test_a_client_with_two_deals_is_asked_about(analyse: Run) -> None:
    crm = CRM + "HS-2026-02,Otter Cup Podcast,Otter Cup,Closed won,Jon Weiss,2026-02-01\n"
    con2 = (
        CONTRACT.replace("HS-2026-01", "HS-2026-02")
        .replace("Otter Cup Film", "Otter Cup Podcast")
        .replace("48,000", "9,000")
        .replace("60 days", "30 days")
    )
    client = (
        "---\ntype: client\nowner: Mia Stone\ncontact: Paul Reed\nstatus: active\n---\n\n# Otter Cup\n\nNotice period: 45 days.\n"
    )
    a = analyse(
        {
            "sources/crm/deals.csv": crm,
            "sources/contracts/HS-2026-02.md": con2,
            "pages/clients/otter-cup.md": client,
            "pages/index.md": INDEX + "- [Otter Cup](clients/otter-cup.md)\n",
        }
    )
    assert [(q.page, q.attr) for q in a.questions if q.attr == "notice"] == [("pages/clients/otter-cup.md", "notice")]


# ── pages disagree ──


def test_two_pages_disagree_only_when_no_source_settles_it(analyse: Run) -> None:
    other = "---\ntype: guide\nupdated: 2026-05-01\n---\n\n# Who makes what\n\nThe Otter Cup Film is produced by Jon Weiss.\n"
    idx = INDEX + "- [Who](who.md)\n"
    a = analyse({DEAL: PAGE + "\nProducer: Mia Stone\n", "pages/who.md": other, "pages/index.md": idx})
    f = the(a, "pages_disagree")
    assert f.attr == "producer" and {f.page, *f.related} == {DEAL, "pages/who.md"} and len(a.findings) == 1
    settled = analyse(
        {
            DEAL: PAGE + "\nProducer: Mia Stone\n",
            "pages/who.md": other,
            "pages/index.md": idx,
            **note("Jon Weiss is the producer of the Otter Cup Film."),
        }
    )
    assert [c for c, _, _ in found(settled)] == ["contradicted"]


def test_a_page_that_is_the_rule(analyse: Run) -> None:
    rule = "---\ntype: policy\nsource_of_truth: true\nupdated: 2026-05-01\n---\n\n# Rules\n\nThe Otter Cup Film has a notice period of 90 days.\n"
    a = analyse({"pages/rules.md": rule, "pages/index.md": INDEX + "- [Rules](rules.md)\n"})
    f = the(a, "stale")
    assert f.page == DEAL and f.attr == "notice"
    assert all(v.verdict == "not_checked" for v in a.verdicts if v.claim.doc == "pages/rules.md")


# ── missing, duplicate, orphan ──


def test_missing_field_with_and_without_a_source(analyse: Run) -> None:
    f = the(analyse({DEAL: swap("owner: Mia Stone\n", "")}), "missing_field")
    assert f.attr == "owner" and f.correct_shown == "Mia Stone"
    c = CONTRACT.replace(" Harbour Studio's account manager is Mia Stone.", "")
    g = the(
        analyse(
            {
                DEAL: swap("owner: Mia Stone\n", ""),
                "sources/contracts/HS-2026-01.md": c,
                "sources/crm/deals.csv": CRM.replace("Mia Stone", ""),
            }
        ),
        "missing_field",
    )
    assert g.correct is None and "ask the page's owner" in g.detail


@pytest.mark.parametrize(
    "text",
    [
        "Owner: Mia Stone\n",
        "Mia Stone looks after this account.\n",
        "| Field | Detail |\n|---|---|\n| Handled by | Mia Stone |\n",
    ],
)
def test_a_field_may_be_a_sentence_or_a_table_row(analyse: Run, text: str) -> None:
    assert found(analyse({DEAL: swap("owner: Mia Stone\n", "") + "\n" + text})) == []


@pytest.mark.parametrize("value", ["TBD", "?", "-", "n/a", "to be confirmed", ""])
def test_a_placeholder_is_missing(analyse: Run, value: str) -> None:
    assert the(analyse({DEAL: swap("owner: Mia Stone", f"owner: {value}")}), "missing_field").attr == "owner"


def test_a_person_named_without_a_clear_role_is_a_question(analyse: Run) -> None:
    a = analyse({DEAL: swap("owner: Mia Stone\n", "") + "\nMia Stone knows all the details.\n"})
    assert found(a) == [] and [q.attr for q in a.questions] == ["owner"]


def test_open_end_counts_as_end(analyse: Run) -> None:
    assert found(analyse({DEAL: swap("end: 31.01.2027\n", "") + "\nRolling contract.\n"})) == []


def test_required_fields_come_from_the_configuration(analyse: Run) -> None:
    toml = BASE["factkeeper.toml"] + '\n[required]\ndeal = ["commission"]\n'
    assert found(analyse({"factkeeper.toml": toml})) == [("missing_field", "commission", DEAL)]


def test_duplicate_pages(analyse: Run) -> None:
    a = analyse(
        {
            "pages/deals/otter2.md": "---\ntype: deal\nclient: Otter Cup\nowner: Mia Stone\nstatus: active\nstart: 2026-02-01\nend: 2027-01-31\n---\n\n# Oter Cup Film\n\nFee: €48,000 in total\n",
            "pages/index.md": INDEX + "- [x](deals/otter2.md)\n",
        }
    )
    f = the(a, "duplicate_entity")
    assert {f.page, f.related[0]} == {DEAL, "pages/deals/otter2.md"} and len(
        a.findings
    ) == 1  # its facts are compared as the same deal's
    gone = analyse(
        {"pages/deals/otter2.md": "---\ntype: deal\nduplicate_of: otter.md\n---\n\n# Oter Cup Film\n", "pages/index.md": INDEX}
    )
    assert found(gone) == []


def test_orphans_links_and_cycles(analyse: Run) -> None:
    a = analyse({"pages/a.md": "# A\n\n[b](b.md)\n", "pages/b.md": "# B\n\n[a](a.md)\n"})
    assert sorted(p for c, _, p in found(a) if c == "orphan") == ["pages/a.md", "pages/b.md"]
    for link, linked in (
        ("[a](a.md)", True),
        ("[[A]]", True),
        ("[a](./a)", True),
        ("a.md", False),
        ("[a](https://docs.x.example/pages/a)", True),
        ("[z](z.md)", False),
    ):
        got = [
            p
            for c, _, p in found(analyse({"pages/a.md": "# A\n\nhello\n", "pages/index.md": INDEX + f"\n{link}\n"}))
            if c == "orphan"
        ]
        assert got == ([] if linked else ["pages/a.md"]), link
    assert [p for c, _, p in found(analyse({"pages/root.md": "---\nroot: true\n---\n\n# R\n"})) if c == "orphan"] == []
    assert [
        p
        for c, _, p in found(analyse({"pages/only.md": "# Only\n", "pages/two.md": "# Two\n\n[only](only.md)\n"}, base=False))
        if c == "orphan"
    ] == ["pages/two.md"]


# ── access ──


def test_a_finding_is_as_confidential_as_what_it_quotes(analyse: Run) -> None:
    secret = mail(
        "Mia Stone <mia@harbour.example>",
        "Jon Weiss <jon@harbour.example>",
        "Otter Cup Film",
        "Mon, 04 May 2026 09:00:00 +0100",
        "Agreed: the Otter Cup Film fee goes from €48k to €50k.",
        "X-Access: confidential\n",
    )
    f = the(analyse({"sources/email/s.eml": secret}), "stale")
    assert f.access == "confidential"
    options, why = propose.proposals(analyse({"sources/email/s.eml": secret}), f)
    assert options == [] and "confidential source" in why


def test_levels_by_folder_page_and_order(make: Callable[..., object]) -> None:
    root = make({"factkeeper.toml": '[access]\nconfidential = ["pages/secret/**"]\npublic = ["pages/**"]\n', "pages/secret/a.md": "# A\n", "pages/b.md": "# B\n", "pages/c.md": "---\naccess: confidential\n---\n# C\n", "pages/d.md": "---\naccess: nonsense\n---\n# D\n"}, False)  # fmt: skip
    a = workspace.analyse(root)  # type: ignore[arg-type]
    assert {p: d.access for p, d in a.docs.items()} == {
        "pages/secret/a.md": "confidential",
        "pages/b.md": "public",
        "pages/c.md": "confidential",
        "pages/d.md": "confidential",  # a marking nobody understands
    }


def test_configuration_errors(make: Callable[..., object]) -> None:
    for text in ("[company\n", '[access]\nsecret = ["x"]\n'):
        with pytest.raises(workspace.ConfigError):
            workspace.read_config(make({"factkeeper.toml": text}, False, name=f"w{len(text)}"))  # type: ignore[arg-type]


def test_files_are_listed_safely(make: Callable[..., object]) -> None:
    root = make({"pages/.hidden/x.md": "# x", "pages/x.png": b"\x89PNG", "sources/bin.md": b"a\x00b", "elsewhere/y.md": "# y"})
    a = workspace.analyse(root)  # type: ignore[arg-type]
    assert (
        [p for p, _ in a.unreadable if p != "factkeeper.toml"] == ["sources/bin.md"]
        and "pages/.hidden/x.md" not in a.docs
        and "elsewhere/y.md" not in a.docs
    )


def test_sources_of_a_later_day_can_be_left_out(make: Callable[..., object]) -> None:
    root = make(note("Agreed: the Otter Cup Film fee goes from €48k to €50k.", "2026-06-01"))
    assert found(workspace.analyse(root, until=date(2026, 5, 1))) == []  # type: ignore[arg-type]
    assert [c for c, _, _ in found(workspace.analyse(root, until=date(2026, 7, 1)))] == ["stale"]  # type: ignore[arg-type]


# ── corrections ──


def claim(shown: str, value: values.Value, attr: str = "value") -> Claim:
    return Claim("p", 1, 0, len(shown), attr, value, (), "x", shown=shown)


def money(n: str, per: str | None = None, cur: str | None = "EUR") -> values.Money:
    return values.Money(Decimal(n), cur, per)


@pytest.mark.parametrize(
    ("old", "was", "new", "want"),
    [
        ("€48k", money("48000"), money("52000"), "€52k"), ("€48k", money("48000"), money("52500"), "€52.5k"), ("€48k", money("48000"), money("52345"), "€52,345"),
        ("EUR 48.000,00", money("48000"), money("52000"), "EUR 52.000,00"), ("48 000 €", money("48000"), money("52000"), "52 000 €"), ("€ 4,000", money("4000", "month"), money("60000", "year"), "€ 5,000"),
        ("€48,000", money("48000"), money("52000.50"), "€52,000.50"), ("48000", money("48000"), money("52000"), "52000"), ("€1,5k", money("1500"), money("2500"), "€2,5k"), ("€48,000", money("48000"), money("50000", None, "USD"), "SRC"),
        ("forty thousand euros", money("40000"), money("52000"), "€52,000"), ("€48,000", money("48000", "year"), money("900", "episode"), "SRC"),
    ],
)  # fmt: skip
def test_money_keeps_the_pages_style(old: str, was: values.Money, new: values.Money, want: str) -> None:
    assert propose.like_money(old, was, new, "SRC") == want


@pytest.mark.parametrize(
    ("old", "want"),
    [("2026-03-01", "2027-11-05"), ("01/03/2026", "05/11/2027"), ("1.3.2026", "5.11.2027"), ("1.3.26", "5.11.27"), ("1 March 2026", "5 November 2027"), ("1 Mar 2026", "5 Nov 2027"), ("March 1, 2026", "November 5, 2027"), ("1st March 2026", "5th November 2027"),
     ("3rd of March 2026", "5th of November 2027"), ("1 Mar 26", "5 Nov 27"), ("end of March", "5 November 2027")],
)  # fmt: skip
def test_dates_keep_the_pages_style(old: str, want: str) -> None:
    assert propose.like_date(old, values.DateRange(date(2027, 11, 5), date(2027, 11, 5))) == want


def test_other_values_keep_the_pages_style() -> None:
    assert (
        propose.rendered(
            claim("30 days", values.Duration(Decimal(30), "day"), "notice"),
            values.Duration(Decimal(60), "day"),
            "sixty (60) days",
            {},
        )
        == "60 days"
    )
    assert (
        propose.rendered(
            claim("net 30", values.Duration(Decimal(30), "day"), "payment_terms"),
            values.Duration(Decimal(45), "day"),
            "45 days",
            {},
        )
        == "net 45"
    )
    assert (
        propose.rendered(
            claim("30", values.Duration(Decimal(30), "day"), "payment_terms"), values.Duration(Decimal(45), "day"), "45 days", {}
        )
        == "45"
    )
    assert (
        propose.rendered(
            claim("8 episodes", values.Count(Decimal(8), "episode"), "count:episode"),
            values.Count(Decimal(12), "episode"),
            "12 eps",
            {},
        )
        == "12 episodes"
    )
    assert (
        propose.rendered(
            claim("eight episodes", values.Count(Decimal(8), "episode"), "count:episode"),
            values.Count(Decimal(12), "episode"),
            "12 eps",
            {},
        )
        == "12 episodes"
    )
    assert (
        propose.rendered(
            claim("4,000 copies", values.Count(Decimal(4000), "copy"), "count:copy"), values.Count(Decimal(5000), "copy"), "x", {}
        )
        == "5,000 copies"
    )
    assert (
        propose.rendered(claim("12.5%", values.Percent(Decimal("12.5")), "commission"), values.Percent(Decimal(10)), "10", {})
        == "10%"
    )
    assert (
        propose.rendered(
            claim("Live", values.Text("Live", "active", "status"), "status"), values.Text("x", "ended", "status"), "x", {}
        )
        == "Ended"
    )
    assert (
        propose.rendered(claim("exclusive", values.Text("exclusive", "yes"), "exclusivity"), values.Text("x", "no"), "x", {})
        == "non-exclusive"
    )
    assert (
        propose.rendered(
            claim("Mia", values.Text("Mia", "person:mia stone", "person"), "owner"),
            values.Text("Jon", "person:jon weiss", "person"),
            "Jon",
            {"person:jon weiss": "Jon Weiss"},
        )
        == "Jon Weiss"
    )
    assert (
        propose.rendered(
            claim("Italy", values.Text("Italy", "italy"), "territory"), values.Text("the Nordics", "nordics"), "the Nordics", {}
        )
        == "the Nordics"
    )


def test_correction_changes_only_the_value(analyse: Run) -> None:
    a = analyse({DEAL: swap("€48,000", "€49,000")})
    f = the(a, "contradicted")
    (p,), why = propose.proposals(a, f)
    assert why == "" and p.apply(a.docs[DEAL].raw) == PAGE and p.quotes == ["sources/contracts/HS-2026-01.md:5"]
    assert ("-", "The contract is worth €49,000 in total. Notice period: 60 days. Our contact there is Paul Reed.") in p.diff(
        a.docs[DEAL].raw
    )


def test_the_same_wrong_value_twice_is_one_finding_with_two_edits(analyse: Run) -> None:
    a = analyse({DEAL: swap("owner: Mia Stone", "owner: Jon Weiss") + "\nJon Weiss runs it.\n"})
    f = the(a, "contradicted")
    (p,), _ = propose.proposals(a, f)
    assert len(p.edits) == 2 and "Jon" not in p.apply(a.docs[DEAL].raw)


def test_correction_in_html_and_csv_is_escaped(analyse: Run) -> None:
    html = "<html><body><h1>Otter Cup Film</h1><p>type: deal</p><p>Owner: Mia Stone</p><p>Status: active</p><p>Start: 2026-02-01</p><p>End: 2027-01-31</p><p>Fee: &euro;49,000 in total</p></body></html>"
    a = analyse({DEAL: None, "pages/deals/otter.html": html, "pages/index.md": INDEX.replace("otter.md", "otter.html")})
    f = the(a, "contradicted")
    (p,), _ = propose.proposals(a, f)
    assert p.apply(html) == html.replace("&euro;49,000", "&euro;48,000")  # the smallest edit
    doc = a.docs["pages/deals/otter.html"]
    assert propose.safe(doc, 0, "<b>&") == "&lt;b&gt;&amp;"
    sheet = analyse({"pages/s.csv": "Deal,Owner\nOtter Cup Film,Jon Weiss\n", "pages/index.md": INDEX + "[s](s.csv)\n"})
    csv = sheet.docs["pages/s.csv"]
    (q,), _ = propose.proposals(sheet, next(x for x in sheet.findings if x.page == "pages/s.csv"))
    assert q.apply(csv.raw) == "Deal,Owner\nOtter Cup Film,Mia Stone\n"
    assert propose.safe(csv, 11, 'a,"b"') == '"a,""b"""'
    for bad in ("=1+1", "+x", "@cmd", "-1+cmd|x"):
        with pytest.raises(propose.Blocked):
            propose.safe(csv, 11, bad)
    with pytest.raises(propose.Blocked):
        propose.safe(doc, 0, "two\nlines")
    table = analyse({DEAL: "| a | b |\n"}).docs[DEAL]
    assert propose.safe(table, 6, "x|y") == "x\\|y"


def test_other_corrections(analyse: Run) -> None:
    a = analyse({DEAL: swap("owner: Mia Stone\n", "")})
    (p,), _ = propose.proposals(a, the(a, "missing_field"))
    assert p.apply(a.docs[DEAL].raw).startswith(
        "---\ntype: deal\nclient: Otter Cup\nupdated: 2026-03-01\nstatus: active\nstart: 2026-02-01\nend: 31.01.2027\nowner: Mia Stone\n---\n"
    )
    a = analyse({"pages/x.md": "# Loose\n"})
    (p,), _ = propose.proposals(a, the(a, "orphan"))
    assert p.path == "pages/index.md" and p.apply(a.docs["pages/index.md"].raw).endswith("- [Loose](x.md)\n")
    a = analyse(
        {
            "pages/deals/otter2.md": "# Oter Cup Film\n\nOwner: Mia Stone. Status: active. Start: 2026-02-01. End: 2027-01-31.\n\nFee: €48,000 in total\n",
            "pages/index.md": INDEX + "[x](deals/otter2.md)",
        }
    )
    f = the(a, "duplicate_entity")
    (p,), _ = propose.proposals(a, f)
    assert "duplicate_of: " in p.apply(a.docs[f.page].raw)


def test_disagreement_offers_both_sides(analyse: Run) -> None:
    other = "---\ntype: guide\n---\n\n# Who\n\nThe Otter Cup Film is produced by Jon Weiss.\n"
    a = analyse({DEAL: PAGE + "\nProducer: Mia Stone\n", "pages/who.md": other, "pages/index.md": INDEX + "[w](who.md)\n"})
    both, _ = propose.proposals(a, the(a, "pages_disagree"))
    assert {p.id for p in both} == {"take-other", "keep-this"} and {p.path for p in both} == {DEAL, "pages/who.md"}


def test_long_lines_are_cut_around_the_change() -> None:
    old, new = "x" * 300 + "OLD" + "y" * 300, "x" * 300 + "NEW" + "y" * 300
    out = propose._shorten([("-", old), ("+", new)])
    assert (
        all(len(t) < 200 and t.startswith("… ") and t.endswith(" …") for _, t in out)
        and "OLD" in out[0][1]
        and "NEW" in out[1][1]
    )


def test_crm_duplicates_are_for_the_crm(analyse: Run) -> None:
    acc = BASE["sources/crm/accounts.csv"] + "Oter Cup,ottercup.example,Paul Reed\n"
    a = analyse({"sources/crm/accounts.csv": acc})
    f = the(a, "duplicate_entity")
    assert f.page == "sources/crm/accounts.csv"
    assert propose.proposals(a, f) == ([], "The two records are in the CRM: merge them there.")


def test_told() -> None:
    assert (
        check.told(claim("x", values.Count(Decimal(1), "match"), "count:match")) == "1 match"
        and check.told(claim("x", values.Count(Decimal(2), "match"), "count:match")) == "2 matches"
    )
    assert check.told(claim(" the  Nordics. ", values.Text("x", "nordics"), "territory")) == "the Nordics"


def test_the_writer_of_a_mail_is_put_on_the_page_by_name(analyse: Run) -> None:
    """Found by the month simulation: the correction used to read 'I would be your account manager'."""
    m = mail(
        "Jon Weiss <jon@harbour.example>",
        "Paul Reed <paul.reed@ottercup.example>",
        "Otter Cup Film",
        "Mon, 04 May 2026 09:00:00 +0100",
        "I will be your new account manager for the Otter Cup Film from today.",
    )
    silent = {
        "sources/contracts/HS-2026-01.md": CONTRACT.replace(" Harbour Studio's account manager is Mia Stone.", ""),
        "sources/crm/deals.csv": CRM.replace("Mia Stone", ""),
    }
    a = analyse({"sources/email/a.eml": m, **silent})
    f = next(x for x in a.findings if x.attr == "owner")
    (p, *_), _ = propose.proposals(a, f)
    after = p.apply(a.docs[f.page].raw)
    assert f.correct_shown == "Jon Weiss" and "owner: Jon Weiss" in after and "I will" not in after


def test_a_draft_contract_does_not_make_a_deal_active(analyse: Run) -> None:
    files = {
        "sources/crm/deals.csv": CRM.replace("Closed won", ""),
        "sources/contracts/HS-2026-01.md": CONTRACT.replace("# Agreement", "# DRAFT agreement"),
    }
    assert verdict(analyse({"sources/crm/deals.csv": files["sources/crm/deals.csv"]}), "status") == "supported"
    assert verdict(analyse(files), "status") == "unsupported"
