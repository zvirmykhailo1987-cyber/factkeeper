# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Names, claims and modality: who a sentence is about, what it states, and whether it states it at all."""

from __future__ import annotations

from datetime import date

import pytest
from conftest import ACCOUNTS, BASE, CONTACTS, CRM, STAFF, mail

from factkeeper import documents, entities, extract, values
from factkeeper import lexicon as lx
from factkeeper.entities import build

BASE_DOCS = {
    "sources/crm/deals.csv": CRM,
    "sources/crm/accounts.csv": ACCOUNTS,
    "sources/crm/contacts.csv": CONTACTS,
    "sources/crm/staff.csv": STAFF,
}


def parse(files: dict[str, str]) -> list[documents.Doc]:
    return [documents.parse(p, t.encode(), "page" if p.startswith("pages") else "source") for p, t in files.items()]


def read(text: str, path: str = "sources/meetings/2026-05-04.md", extra: dict[str, str] | None = None) -> list[extract.Claim]:
    docs = parse({**BASE_DOCS, **(extra or {}), path: text})
    reg = build(docs, "Harbour Studio", "harbour.example")
    claims = {d.path: extract.Reader(reg, d).claims() for d in docs}
    extract.promote_threads({d.path: d for d in docs}, claims)
    return claims[path]


def said(text: str, attr: str, **kw: str) -> list[tuple[str, str]]:
    return [(c.value.shown(), c.mode) for c in read(text, **kw) if c.attr == attr]  # type: ignore[arg-type]


# ── attributes ──


@pytest.mark.parametrize(
    ("text", "attr", "value"),
    [
        ("Otter Cup Film: the client pays €5,000 a month.", "value", "€5,000 per month"),
        ("The Otter Cup Film brings in €60k a year.", "value", "€60,000 per year"),
        ("The Otter Cup Film has a kill fee of €4,500.", "kill_fee", "€4,500"),
        ("If they cancel the Otter Cup Film, they owe a €2,750 cancellation fee.", "kill_fee", "€2,750"),
        ("For the Otter Cup Film a deposit of €9,000 was due on signature.", "deposit", "€9,000"),
        ("The budget for the Otter Cup Film is €32,000.", "budget", "€32,000"),
        ("The Otter Cup Film costs them SEK 9,500 per issue.", "rate", "SEK 9,500 per issue"),
        ("We keep 15% of net sponsorship revenue on the Otter Cup Film.", "commission", "15%"),
        ("They get a 5% discount on the Otter Cup Film.", "discount", "5%"),
        ("The Otter Cup Film contract runs until 31 March 2027.", "end", "31 March 2027"),
        ("The Otter Cup Film takes effect on 1 August 2026.", "start", "1 August 2026"),
        ("The Otter Cup Film was signed on 9 July 2025.", "signed", "9 July 2025"),
        ("For the Otter Cup Film notice must be given by 30 September 2026.", "notice_by", "30 September 2026"),
        (
            "The option to renew the Otter Cup Film has to be declared until 15 November 2027 latest.",
            "renewal",
            "15 November 2027",
        ),
        ("The final masters of the Otter Cup Film shall be delivered no later than 3 August 2026.", "delivery", "3 August 2026"),
        ("The Otter Cup Film premieres on 12 December 2026.", "launch", "12 December 2026"),
        ("Invoices for the Otter Cup Film are payable within 45 days.", "payment_terms", "45 days"),
        ("Either side can leave the Otter Cup Film with three months' notice.", "notice", "3 months"),
        ("The Otter Cup Film comprises eight episodes.", "count:episode", "8 episode"),
        ("The rights for the Otter Cup Film are non-exclusive.", "exclusivity", "non-exclusive"),
        ("The territory of the Otter Cup Film is UK and Ireland.", "territory", "UK and Ireland"),
        ("The Otter Cup Film is on hold.", "status", "on hold"),
        ("We have put the Otter Cup Film on hold after the call.", "status", "put the Otter Cup Film on hold"),
        ("Otter Cup terminated the Otter Cup Film.", "status", "terminated"),
        ("The pause is over, the Otter Cup Film is running again.", "status", "pause is over"),
        ("They went with another agency for the Otter Cup Film.", "status", "went with another agency"),
    ],
)
def test_attribute_from_the_words_around_a_value(text: str, attr: str, value: str) -> None:
    assert (value, "asserted") in said(text, attr)


@pytest.mark.parametrize(
    "text",
    [
        "The edit suite is busy until Friday.",
        "The rushes from Saturday look great.",
        "I will be out on Friday afternoon.",
        "Attendees: Mia Stone, Jon Weiss",
        "See you at 18:00 in room 4.",
        "Invoice no. 12 is outstanding.",
    ],
)
def test_small_talk_states_nothing_about_a_deal(text: str) -> None:
    assert not [
        c
        for c in read("Otter Cup Film\n\n" + text)
        if c.attr in ("start", "end", "value", "launch", "owner", "status", "delivery")
    ]


def test_two_values_in_one_sentence_keep_their_own_meaning() -> None:
    got = {
        (c.attr, c.value.shown())
        for c in read(
            "The Otter Cup Film: 4 films, fee EUR 48k per annum, running from 1 May 2026 to 30 April 2027. Payment 45 days after invoice. Launch on 2 June 2026."
        )
    }
    assert {
        ("count:film", "4 film"),
        ("value", "€48,000 per year"),
        ("start", "1 May 2026"),
        ("end", "30 April 2027"),
        ("payment_terms", "45 days"),
        ("launch", "2 June 2026"),
    } <= got


def test_parts_of_one_contract_are_told_apart() -> None:
    got = {
        (c.value.shown(), c.quals)
        for c in read("Otter Cup Film: rough cut on 15 September 2026, final delivery 30 November 2026.")
        if c.attr == "delivery"
    }
    assert got == {("15 September 2026", frozenset({"0:rough cut"})), ("30 November 2026", frozenset({"0:final"}))}
    assert lx.clash(frozenset({"0:final"}), frozenset({"0:rough cut"})) and not lx.clash(frozenset(), frozenset({"0:final"}))


def test_labels_fields_and_bare_numbers() -> None:
    page = "---\ntype: deal\nclient: Otter Cup\n---\n\n# Otter Cup Film\n\n| Field | Detail |\n|---|---|\n| Fee (kEUR) | 48 |\n| Payment terms (days) | 30 |\n| Commission | 15 |\n| Episodes | 8 |\n| Their side | Paul Reed |\n| Handled by | Mia Stone |\n| Stage | Closed - won |\n| Exclusivity | none |\n| Term | 1 May 2026 - 30 April 2027 |\n"
    got = {c.attr: c.value for c in read(page, "pages/deals/o.md")}
    assert (
        got["value"] == values.Money(values.Decimal(48000), "EUR")
        and got["payment_terms"].shown() == "30 days"
        and got["commission"].shown() == "15%"
    )
    assert got["count:episode"].n == 8 and got["contact"].norm == "person:paul reed" and got["owner"].norm == "person:mia stone"  # type: ignore[union-attr]
    assert (
        got["status"].norm == "active"
        and got["exclusivity"].norm == "no"
        and got["start"].shown() == "1 May 2026"
        and got["end"].shown() == "30 April 2027"
    )  # type: ignore[union-attr]


def test_run_in_headings_and_short_statements() -> None:
    page = "---\ntype: deal\nclient: Otter Cup\n---\n\n# Otter Cup Film\n\n**Status.** In delivery.\n\nAccount: Mia Stone. Otter Cup: Paul Reed.\n"
    got = {c.attr: c.value.shown() for c in read(page, "pages/deals/o.md")}
    assert got["status"] == "In delivery." and got["owner"] == "Mia Stone" and got["contact"] == "Paul Reed"


# ── change, offers, history ──


@pytest.mark.parametrize(
    ("text", "new", "old"),
    [
        ("Otter Cup Film: fee goes from €48k to €52k.", "€52,000", "€48,000"),
        ("Otter Cup Film: fee €48k -> €52k", "€52,000", "€48,000"),
        (
            "The Otter Cup Film fee of EUR 48,000.00 per year is replaced by EUR 52,000.00 per year.",
            "€52,000 per year",
            "€48,000 per year",
        ),
        ("New fee for the Otter Cup Film: €52k (was €48k), agreed.", "€52,000", "€48,000"),
        ("The Otter Cup Film now pays €52k instead of €48k.", "€52,000", "€48,000"),
        ("We confirm the fee of €52k for the Otter Cup Film, previously €48k.", "€52,000", "€48,000"),
        ("The Otter Cup Film fee is €52k, up from €48k.", "€52,000", "€48,000"),
    ],
)
def test_which_value_replaces_which(text: str, new: str, old: str) -> None:
    got = said(text, "value")
    assert (new, "asserted") in got and (old, "historic") in got


def test_dates_move_and_periods_do_not() -> None:
    assert said("The Otter Cup Film launch moved from 5 May 2026 to 26 May 2026, client confirmed.", "launch") == [
        ("5 May 2026", "historic"),
        ("26 May 2026", "asserted"),
    ]
    assert said(
        "The agreement on the Otter Cup Film, which would have ended on 31 March 2027, shall now continue until 30 June 2027.",
        "end",
        path="sources/contracts/x-amendment.md",
    ) == [("31 March 2027", "historic"), ("30 June 2027", "asserted")]
    period = {c.attr: c.value.shown() for c in read("The Otter Cup Film contract runs from 1 May 2026 to 30 April 2027.")}
    assert period["start"] == "1 May 2026" and period["end"] == "30 April 2027"


@pytest.mark.parametrize(
    "text",
    [
        "Would you consider €60k for the Otter Cup Film?", "We were thinking of something closer to €60k for the Otter Cup Film.", "Our ballpark for the Otter Cup Film fee would be €60k, nothing decided yet.",
        "They asked for a fee of €60k on the Otter Cup Film. We said we would think about it.", "The Otter Cup Film fee could go up to €60k if we add two shoots.", "They would also like a fee of €60k for the Otter Cup Film.",
        "The Otter Cup Film fee might be €60k, to be confirmed.", "We are pushing for a fee of €60k on the Otter Cup Film.",
    ],
)  # fmt: skip
def test_an_offer_is_not_a_fact(text: str) -> None:
    got = [c for c in read(text) if c.value.kind == "money"]
    assert got and all(c.mode == "proposed" for c in got), [(c.attr, c.mode) for c in got]


def test_refusals_and_history() -> None:
    assert said("They declined the fee of €60k for the Otter Cup Film.", "value") == [("€60,000", "negated")]
    assert said("Previously the Otter Cup Film fee was €40k.", "value") == [("€40,000", "historic")]
    assert said("## Ideas\n\nFee of €60k for the Otter Cup Film.", "value") == [("€60,000", "proposed")]


def test_a_draft_contract_states_nothing() -> None:
    assert said("# Draft agreement\n\nThe Otter Cup Film fee is EUR 60,000.", "value", path="sources/contracts/d.md") == [
        ("€60,000", "proposed")
    ]


def test_acceptance_of_a_quoted_offer() -> None:
    offer = "\n\nOn 1 May 2026, Mia Stone wrote:\n> Our offer for the Otter Cup Film: fee €55k per year."
    frm, to = "Paul Reed <paul.reed@ottercup.example>", "Mia Stone <mia@harbour.example>"
    yes = read(
        mail(frm, to, "Re: Otter Cup Film", "Mon, 04 May 2026 09:00:00 +0100", "Agreed, please go ahead." + offer),
        "sources/email/a.eml",
    )
    c = next(c for c in yes if c.attr == "value")
    assert c.mode == "asserted" and c.when == date(2026, 5, 4) and c.authority == 3 and c.agreed
    assert any(c.attr == "status" and c.value.norm == "active" for c in yes)  # type: ignore[union-attr]
    for answer in ("Thanks, I need to check with the board.", "Agreed on the dates, but the fee is too high.", "Interesting."):
        no = read(mail(frm, to, "Re: Otter Cup Film", "Mon, 04 May 2026 09:00:00 +0100", answer + offer), "sources/email/a.eml")
        assert next(c for c in no if c.attr == "value").mode == "proposed", answer


def test_acceptance_in_a_separate_message() -> None:
    frm, to = "Paul Reed <paul.reed@ottercup.example>", "Mia Stone <mia@harbour.example>"
    files = {
        "sources/email/1.eml": mail(
            to,
            frm,
            "Otter Cup Film - offer",
            "Fri, 01 May 2026 09:00:00 +0100",
            "Our offer for the Otter Cup Film: fee €55k per year.",
        ),
        "sources/email/2.eml": mail(
            frm,
            to,
            "Re: Otter Cup Film - offer",
            "Mon, 04 May 2026 09:00:00 +0100",
            "Yes, all good from our side. You have a deal!",
        ),
    }
    docs = parse({**BASE_DOCS, **files})
    reg = build(docs, "Harbour Studio", "harbour.example")
    claims = {d.path: extract.Reader(reg, d).claims() for d in docs}
    assert next(c for c in claims["sources/email/1.eml"] if c.attr == "value").mode == "proposed"
    extract.promote_threads({d.path: d for d in docs}, claims)
    c = next(c for c in claims["sources/email/1.eml"] if c.attr == "value")
    assert c.mode == "asserted" and c.when == date(2026, 5, 4)
    # a reply by the same person who made the offer accepts nothing
    files["sources/email/2.eml"] = mail(to, frm, "Re: Otter Cup Film - offer", "Mon, 04 May 2026 09:00:00 +0100", "Yes, go ahead")
    docs = parse({**BASE_DOCS, **files})
    reg = build(docs, "Harbour Studio", "harbour.example")
    claims = {d.path: extract.Reader(reg, d).claims() for d in docs}
    extract.promote_threads({d.path: d for d in docs}, claims)
    assert next(c for c in claims["sources/email/1.eml"] if c.attr == "value").mode == "proposed"


# ── people ──


@pytest.mark.parametrize(
    ("text", "attr", "who", "gone"),
    [
        ("Jon Weiss takes over the Otter Cup Film from Mia Stone.", "owner", "Jon Weiss", "Mia Stone"),
        ("Mia Stone hands the Otter Cup Film over to Jon Weiss.", "owner", "Jon Weiss", "Mia Stone"),
        ("Otter Cup Film: owner Mia Stone -> Jon Weiss", "owner", "Jon Weiss", "Mia Stone"),
        ("Jon Weiss replaces Mia Stone as account manager of the Otter Cup Film.", "owner", "Jon Weiss", "Mia Stone"),
        ("Rita Lange will replace Paul Reed as our main contact at Otter Cup.", "contact", "Rita Lange", "Paul Reed"),
    ],
)
def test_handover_has_a_direction(text: str, attr: str, who: str, gone: str) -> None:
    got = {(c.value.shown(), c.mode) for c in read(text) if c.attr == attr}
    assert (who, "asserted") in got and (who, "historic") not in got
    assert (gone, "asserted") not in got


def test_people_by_first_name_initials_and_typo() -> None:
    for text in ("Mia runs the Otter Cup Film.", "The Otter Cup Film is run by M. Stone.", "Owner of the Otter Cup Film: MS"):
        assert [c.value.norm for c in read(text) if c.attr == "owner"] == ["person:mia stone"], text  # type: ignore[union-attr]


def test_left_and_first_person() -> None:
    got = read("Paul Reed has left Otter Cup. The new contact is Rita Lange.")
    assert ("Rita Lange", "asserted") in {(c.value.shown(), c.mode) for c in got if c.attr == "contact"}
    frm, to = "Mia Stone <mia@harbour.example>", "Paul Reed <paul.reed@ottercup.example>"
    me = read(
        mail(frm, to, "Otter Cup Film", "Mon, 04 May 2026 09:00:00 +0100", "I will be your account manager for this."),
        "sources/email/a.eml",
    )
    assert [(c.attr, c.value.shown()) for c in me if c.attr == "owner"] == [("owner", "Mia Stone")]
    bye = read(
        mail(
            to,
            frm,
            "Otter Cup Film",
            "Mon, 04 May 2026 09:00:00 +0100",
            "Friday is my last day. Please send everything about the Otter Cup Film to Bea Lund from now on.",
        ),
        "sources/email/a.eml",
    )
    modes = {(c.value.shown(), c.mode) for c in bye if c.attr == "contact"}
    assert ("Paul Reed", "negated") in modes and ("Bea Lund", "asserted") in modes


@pytest.mark.parametrize(
    ("text", "role"),
    [("Mia Stone has been promoted to Head of Content.", "Head of Content"), ("From this month Mia Stone steps up as Creative Director.", "Creative Director"), ("Mia Stone, Head of Production, joined the call.", "Head of Production"),
     ("Mia is leaving production: from June she is our Head of Operations.", "Head of Operations"), ("- **Mia** - probation is over. She is now a Senior Editor.", "Senior Editor"), ("Creative Director Mia Stone signs.", "Creative Director"),
     ("- Mia: promoted! Director of Audio as of 1 July.", "Director of Audio")],
)  # fmt: skip
def test_roles(text: str, role: str) -> None:
    got = [(c.value.shown(), c.scope[0]) for c in read(text) if c.attr == "role"]
    assert got == [(role, "person:mia stone")]


def test_account_manager_is_not_a_job_title() -> None:
    assert not said("Mia Stone has been appointed account manager for the Otter Cup Film.", "role")
    assert said("Mia Stone has been appointed account manager for the Otter Cup Film.", "owner") == [("Mia Stone", "asserted")]


# ── entities ──


def test_registry_from_crm_pages_contracts_and_mail() -> None:
    files = {k: t for k, t in BASE.items() if k != "factkeeper.toml"}
    docs = parse(
        files
        | {
            "sources/email/a.eml": mail(
                "Zoe Hart <zoe@ottercup.example>", "Mia Stone <mia@harbour.example>", "x", "Mon, 04 May 2026 09:00:00 +0100", "x"
            )
        }
    )
    reg = build(docs, "Harbour Studio", "harbour.example")
    assert reg.entities["deal:otter cup film"].parent == "org:otter cup" and reg.entities["deal:otter cup film"].ids == {
        "HS-2026-01"
    }
    assert (
        reg.entities["person:mia stone"].staff
        and not reg.entities["person:paul reed"].staff
        and reg.entities["person:zoe hart"].org == "org:otter cup"
    )
    assert reg.doc_entity["sources/contracts/HS-2026-01.md"] == "deal:otter cup film"
    assert "org:harbour studio" not in reg.entities  # the company itself is not a client


def test_domain_guess_links_people_to_organisations() -> None:
    assert entities._own_domain("morrowbikes.example", {"Morrow Bikes"}) and entities._own_domain(
        "nordlysski.example", {"Nordlys Ski Federation"}
    )
    assert not entities._own_domain("gmail.example", {"Morrow Bikes"}) and not entities._own_domain(
        "mail.example", {"Mailand FC"}
    )


@pytest.mark.parametrize(
    ("a", "b", "kind", "dup"),
    [
        ("Kestrel Footwear", "Kestrel Footwer", "org", True), ("Kestrel Footwear", "Kestrel Footwear Ltd", "org", True), ("Kestrel Footwear", "Kestrell Footwear", "org", True),
        ("Riverside FC", "Riverside FC Women", "org", False), ("Granata Tennis", "Granata Tennis Academy", "org", False), ("Summit Series 2025", "Summit Series 2026", "deal", False),
        ("Northgate Athletics", "Southgate Athletics", "org", False), ("Otter Cup Podcast", "Otter Cup Docuseries", "deal", False), ("Lumen Energy", "Lumen Retail", "org", False),
    ],
)  # fmt: skip
def test_duplicates_by_name(a: str, b: str, kind: str, dup: bool) -> None:
    folder = {"org": "clients", "deal": "deals"}[kind]
    t = {"org": "client", "deal": "deal"}[kind]
    docs = parse(
        {f"pages/{folder}/1.md": f"---\ntype: {t}\n---\n\n# {a}\n", f"pages/{folder}/2.md": f"---\ntype: {t}\n---\n\n# {b}\n"}
    )
    reg = build(docs)
    same_key = any(len(e.pages) > 1 for e in reg.entities.values())
    assert (bool(reg.duplicates) or same_key) is dup


def test_duplicates_by_shared_evidence() -> None:
    def pages(x: str, y: str) -> entities.Registry:
        return build(
            parse(
                {
                    "pages/clients/1.md": f"---\ntype: client\n---\n\n# Castellan FC\n\n{x}\n",
                    "pages/clients/2.md": f"---\ntype: client\n---\n\n# Castellan\n\n{y}\n",
                }
            )
        )

    assert pages("Website: castellan.example", "Website: castellan.example").duplicates
    assert not pages("Website: castellan.example", "Website: castellan-hotel.example").duplicates
    two = build(
        parse(
            {
                "pages/clients/1.md": "---\ntype: client\n---\n# Otter Cup\n\nRef: AA-2026-01\n",
                "pages/clients/2.md": "---\ntype: client\n---\n# The Big Tournament\n\nRef: AA-2026-01\n",
            }
        )
    )
    assert two.duplicates and "identifier" in two.duplicates[0][3]


def test_names_helpers() -> None:
    assert entities.core("Kestrel Footwear S.r.l.") == ["kestrel", "footwear"] and entities.core("The Otter Cup GmbH") == [
        "otter",
        "cup",
    ]
    assert (
        entities.edit1("otter", "oter")
        and entities.edit1("otter", "ottre")
        and not entities.edit1("otter", "utmer")
        and not entities.edit1("a", "abc")
    )
    assert entities.is_acronym("NGA", "North Gate Athletics") and not entities.is_acronym("NG", "Other Thing")
    assert (
        extract.same_name("J. Keller", "Jonas Keller")
        and extract.same_name("Jonas", "Jonas Keller")
        and not extract.same_name("Jonas Keller", "Marta Keller")
        and not extract.same_name("", "x")
    )


def test_decisions_are_followed_by_meaning_not_by_words() -> None:
    log = "# Decision log\n\n| ID | Date | Decision | Decided by | Status |\n|---|---|---|---|---|\n| D-1 | 2026-03-02 | Use a single shared calendar for all shoots | Mia Stone | in force |\n"
    docs = parse(
        {
            **BASE_DOCS,
            "pages/decisions/log.md": log,
            "sources/meetings/2026-03-02.md": "Date: 2 March 2026\n\n- Resolved: all shoots go into a single shared calendar. Mia Stone approved.\n- Lunch was good.\n",
            "sources/meetings/2026-06-01.md": "Date: 1 June 2026\n\n- The single shared calendar for shoots is scrapped, we go back to paper.\n",
        }
    )
    reg = build(docs)
    got = []
    for d in docs:
        if d.role == "source":
            got += extract.decision_claims(reg, d, extract.Reader(reg, d))
    assert [(c.attr, c.value.shown() if c.attr != "status" else c.value.norm) for c in got] == [
        ("decided_on", "2 March 2026"),
        ("status", "active"),
        ("decided_by", "Mia Stone"),
        ("status", "ended"),
    ]  # type: ignore[union-attr]


def test_lexicon_words() -> None:
    assert (
        lx.status_of("Closed - lost") == "lost"
        and lx.status_of("no longer active") == "ended"
        and lx.status_of("not on hold") == "active"
        and lx.status_of("banana") is None
    )
    assert lx.prose_status("It goes live on 7 June 2026.") is None and lx.prose_status("It will be over on 31 December.") is None
    assert lx.regions("UK and Ireland")[2] == "uk+ie" and lx.regions("Mars") is None  # type: ignore[index]
    assert (
        lx.label_attr("Account manager") == "owner"
        and lx.label_attr("Title") is None
        and lx.label_attr("Deliverables") is None
        and lx.label_attr("From") == "start"
    )
    assert (
        lx.name_of("count:match") == "number of matches"
        and lx.name_of("other:a+b") == lx.name_of("other") == "value"
        and lx.name_of("value") == "contract value"
        and lx.plural("story") == "stories"
    )
