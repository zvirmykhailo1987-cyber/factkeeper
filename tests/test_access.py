# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Confidential stays confidential: markings fail closed, and nothing that is shown, counted or sent depends on them."""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import ANNA, BOSS, CONTRACT, DEMO, PAGE, READER, ROOT, TOML, mail, swap

from factkeeper import cli, documents, llm, marking, reading, report, workspace
from factkeeper.check import Analysis
from factkeeper.service import Desk, NotAllowed, User
from factkeeper.store import StoreError
from factkeeper.workspace import Config, ConfigError

Run = Callable[..., Analysis]
Make = Callable[..., Path]
BODY = "# HR memo\n\nOtter Cup Film: CANARYWORD salary talk, the total is EUR 48,000.\n"
MEMO = "sources/meetings/2026-05-04.md"


def sent(a: Analysis) -> str:
    v = workspace.visible(a, "internal")
    return "".join(r.text for r in reading.plan(v, reading.Library(v)))


def level(text: str | bytes, path: str = MEMO, role: str = "source", default: str = "internal", explicit: bool = False) -> str:
    return documents.parse(path, text.encode() if isinstance(text, str) else text, role, default, explicit).access


# ── markings ──


@pytest.mark.parametrize(
    "marking_",
    [
        "access: confidential", "access: Confidential (HR only)", "access: strictly confidential", 'access: "confidential"', "access: confidential # hr", "access:\n- confidential",
        "access: [confidential]", "access: confidential\naccess: confidential", "classification: Highly Confidential", "confidentiality: confidential", "classification: confidential\naccess: n/a",
        "access level: confidential", "access: confidential.", "Access: CONFIDENTIAL", "access: n/a", "access: hr", "acess: hr", "access:", "access: not confidential any more",
        "sensitivity: high", "tags: confidential, hr", "visibility: private", "access: public\naccess: confidential", "access: con­fidential", "access: соnfidential", "tlp: amber",
        "security level: 3", "doc access: board", "vertraulichkeit: streng vertraulich", "access: internal\nclassification: restricted", "x-access: secret", "visibility: public\nclassification: confidential", "access: public\nsensitivity: whatever",
    ],
)  # fmt: skip
def test_every_marking_that_is_or_may_be_one_keeps_the_file_back(analyse: Run, marking_: str) -> None:
    a = analyse({MEMO: f"---\n{marking_}\n---\n\n{BODY}"})
    assert a.docs[MEMO].access == "confidential" and "CANARYWORD" not in sent(a)
    d = a.docs[MEMO]
    assert bool(d.marked) != bool(d.unsure)  # understood, or on the list for a person


@pytest.mark.parametrize(
    "line",
    [
        "CONFIDENTIAL", "Strictly private and confidential", "*** Confidential - HR ***", "Confidential: board paper", "This memo is strictly confidential and for the board.", "FOR HR ONLY",
        "Do not forward.", "Please do not share this outside the team.", "Privileged & confidential", "C O N F I D E N T I A L", "Access: board", "Classification: Highly Confidential",
        "Keep this between us.", "Off the record: they will pay.", "STRENG VERTRAULICH", "Конфіденційно", "Not for distribution", "ＣＯＮＦＩＤＥＮＴＩＡＬ", "Con​fidential", "TLP:RED", "Restricted",
        "Under embargo until June.", "Attorney-client communication", "Eyes only: partners", "Told me in confidence that they leave.", "We agreed the rebate is confidential, so do not mention it to Badger.",
    ],
)  # fmt: skip
def test_banners_and_sentences_of_a_text(line: str) -> None:
    assert level(f"# Memo\n\n{line}\n\nOtter Cup Film: the total is EUR 48,000.\n") == "confidential"
    assert level(f"Otter Cup Film: the total is EUR 48,000.\n\n{line}\n", "sources/notes/a.txt") == "confidential"
    assert level(f"<html><body><h1>Memo</h1><p>{line}</p></body></html>", "pages/a.html", "page") == "confidential"
    assert (
        level(mail("a@b.example", "c@d.example", "Otter", "Mon, 4 May 2026 10:00:00 +0000", line), "sources/email/a.eml")
        == "confidential"
    )


@pytest.mark.parametrize(
    "text",
    [
        "# Agreement\n\nThis agreement is made on 10 January 2026 between A and B.\n\n12. Confidentiality\n\nEach party shall keep confidential information of the other party secret for two years.\n",
        "# Minutes\n\nPublic holiday on Monday. The private equity round closed. Security deposit: 5,000 euro.\n\nAudience: 2 million. Distribution: worldwide. Private Street 4 is the address.\n",
        "# Minutes\n\nWe met at the secret garden venue. The film is about a classified mission in 1944 and has a restricted budget of 5,000 euro.\n",
        "---\naccess: internal\n---\n\n# Note\n\nAll fine.\n",
        "---\nclassification: Internal use only\n---\n\n# Note\n\nAll fine.\n",
    ],
)  # fmt: skip
def test_what_is_understood_to_be_no_marking(text: str) -> None:
    path = "sources/contracts/a.md" if "Agreement" in text else MEMO
    assert level(text, path) == "internal"


@pytest.mark.parametrize(
    "subject, extra",
    [
        ("[Confidential] Otter", ""), ("Re: [Confidential] Otter", ""), ("Fwd: [CONFIDENTIAL] Otter", ""), ("Confidential: Otter", ""), ("Otter [confidential]", ""), ("Private: Otter", ""),
        ("Otter", "Sensitivity: Company-Confidential\n"), ("Otter", "X-Sensitivity: confidential\n"), ("Otter", "Sensitivity: Personal\n"), ("Otter", "Sensitivity: whatever\n"),
        ("Otter", "msip_labels: MSIP_Label_x_Name=Confidential\n"), ("Otter", "msip_labels: MSIP_Label_x_Name=HR\n"), ("Otter", "X-Classification: =?utf-8?q?C=6Fnfidential?=\n"), ("Otter", "Keywords: confidential\n"),
        ("=?utf-8?q?=43onfidential?= Otter", ""), ("Otter (strictly confidential)", ""),
    ],
)  # fmt: skip
def test_markings_of_a_mail(subject: str, extra: str) -> None:
    m = mail(
        "Paul <p@ottercup.example>",
        "Mia <mia@harbour.example>",
        subject,
        "Mon, 4 May 2026 10:00:00 +0000",
        "The total is EUR 48,000.",
        extra,
    )
    assert level(m, "sources/email/x.eml") == "confidential"
    plain = mail("Paul <p@ottercup.example>", "Mia <mia@harbour.example>", "Otter", "Mon, 4 May 2026 10:00:00 +0000", "Fine.", "Sensitivity: Normal\nX-Priority: 1\nKeywords: otter\nmsip_labels: MSIP_Label_x_Name=General\n")  # fmt: skip
    assert level(plain, "sources/email/x.eml") == "internal"


@pytest.mark.parametrize(
    "path",
    ["sources/HR-Confidential/a.md", "sources/notes/confidential-call.md", "sources/Top Secret/a.md", "pages/restricted/a.md"],
)
def test_the_name_of_a_file_or_folder_may_be_a_marking(path: str) -> None:
    d = documents.parse(path, b"# A\n\nFine.\n", "page" if path.startswith("pages") else "source")
    assert d.access == "confidential" and "name" in d.unsure


def test_fields_cells_and_comments_of_tables_and_html() -> None:
    assert level("Deal,Classification,Fee\nOtter,Confidential,5\n", "sources/crm/a.csv") == "confidential"
    assert level("# access: nobody\nDeal,Fee\nOtter,5\n", "sources/crm/a.csv") == "confidential"
    assert level("<table><tr><td>Access</td><td>HR team</td></tr></table><h1>A</h1>", "pages/a.html", "page") == "confidential"
    assert level("<meta name='classification' content='confidential'><h1>A</h1>", "pages/a.html", "page") == "confidential"
    assert level("<h1>A</h1><p>Confi<b>dential</b></p>", "pages/a.html", "page") == "confidential"
    assert level("<h1>A</h1><p>Access: public</p>", "pages/a.html", "page") == "public"


def test_the_strictest_of_folder_and_marking_counts() -> None:
    assert level("---\naccess: internal\n---\n\n# A\n", default="confidential", explicit=True) == "confidential"
    assert level("---\naccess: public\n---\n\n# A\n", default="internal", explicit=True) == "internal"
    assert level("---\naccess: public\n---\n\n# A\n") == "public"
    assert level("---\naccess: internal\n---\n\n# A\n", default="public", explicit=True) == "internal"


# ── folders ──


@pytest.mark.parametrize("glob", ["pages/secret/**", "pages/secret", "pages/secret/", "pages/secret/*", "secret/**", "./pages/secret/**", "pages\\secret\\**", "Pages/SECRET/**", "/pages/secret", "secret"])  # fmt: skip
@pytest.mark.parametrize("path", ["pages/secret/x.md", "pages/Secret/deep/x.md"])
def test_a_folder_is_kept_back_however_it_is_written(glob: str, path: str) -> None:
    assert Config(access=[(glob, "confidential")]).level(path) == "confidential"
    assert Config(access=[(glob, "confidential")]).level("pages/secretary/x.md") == "internal"


@pytest.mark.parametrize(
    "toml",
    [
        '[acces]\nconfidential = ["pages/secret/**"]\n', '[access]\nconfidential = "pages/secret/**"\n', "[access]\nconfidential = 5\n", '[access]\nsecret = ["x"]\n', '[access]\nconfidential = [""]\n', "access = 'x'\n",
        "company = 'x'\n", "[company]\nname = 1\n", "[company]\nday_first = 'yes'\n", "[company]\nas_of = 'soon'\n", "[required]\nclient = 'owner'\n", "[model]\nmax_usd = nan\n", "[model]\ncap = 1\n", "[company]\nnam = 'x'\n",
        "[model]\nmax_usd = true\n", "model = 1\n", "[company\n",
    ],
)  # fmt: skip
def test_a_config_that_cannot_be_right_is_refused(make: Make, toml: str) -> None:
    root = make({"factkeeper.toml": toml})
    with pytest.raises(ConfigError, match=r"factkeeper.toml"):
        workspace.read_config(root)


# ── what spreads ──


def test_a_reply_to_a_confidential_mail_is_confidential(analyse: Run) -> None:
    date = "Mon, 4 May 2026 10:00:00 +0000"
    first = mail(
        "Paul <p@ottercup.example>",
        "Mia <mia@harbour.example>",
        "[Confidential] Otter",
        date,
        "CANARYWORD Otter Cup Film total is EUR 48,000.",
        "Message-ID: <1@x>\n",
    )
    quoting = mail("Mia <mia@harbour.example>", "Paul <p@ottercup.example>", "Otter", "Tue, 5 May 2026 10:00:00 +0000", "ok\n\nOn Mon, 4 May 2026 at 10:00, Paul <p@ottercup.example> wrote:\n> CANARYWORD Otter Cup Film total is EUR 48,000.")  # fmt: skip
    answering = mail("Mia <mia@harbour.example>", "Paul <p@ottercup.example>", "About that", "Tue, 5 May 2026 11:00:00 +0000", "CANARYWORD2 fine with me.", "Message-ID: <2@x>\nIn-Reply-To: <1@x>\n")  # fmt: skip
    third = mail("Paul <p@ottercup.example>", "Mia <mia@harbour.example>", "About that", "Wed, 6 May 2026 11:00:00 +0000", "CANARYWORD3 good.", "Message-ID: <3@x>\nReferences: <0@x> <2@x>\n")  # fmt: skip
    other = mail("Paul <p@ottercup.example>", "Mia <mia@harbour.example>", "Lunch", "Wed, 6 May 2026 11:00:00 +0000", "Otter Cup Film: at one?", "Message-ID: <4@x>\n")  # fmt: skip
    a = analyse({f"sources/email/{n}.eml": t for n, t in zip("abcde", (first, quoting, answering, third, other), strict=True)})
    assert [a.docs[f"sources/email/{n}.eml"].access for n in "abcde"] == ["confidential"] * 4 + ["internal"]
    assert "CANARY" not in sent(a)


# ── a person says otherwise ──


def test_the_development_texts_have_no_unexplained_marking() -> None:
    """The cost of failing closed, on our own texts: which files a person would have to look at."""
    kept, doubt = [], []
    for root in (DEMO, *sorted(p.parent for p in (ROOT / "evals" / "handwritten").glob("*/truth.json"))):
        docs, _, _ = workspace.load(root)
        kept += [f"{root.name}/{d.path}" for d in docs.values() if d.access == "confidential"]
        doubt += [(d.path, d.unsure) for d in docs.values() if d.unsure]
    assert doubt == []
    assert kept == [
        "demo/pages/confidential/dispute.md", "demo/pages/confidential/pay-review.md", "demo/sources/email/confidential-7.eml",
        "cobble-and-crown/pages/board/salaries.md", "northern-relay/pages/private/board.md",
    ]  # fmt: skip


def test_contract_words_do_not_mark_a_contract(analyse: Run) -> None:
    a = analyse(
        {
            "sources/contracts/HS-2026-01.md": CONTRACT
            + "\nBoth parties keep confidential information secret and shall not disclose it.\n"
        }
    )
    assert a.docs["sources/contracts/HS-2026-01.md"].access == "internal"
    a = analyse({"sources/contracts/HS-2026-01.md": "Strictly confidential\n\n" + CONTRACT})
    assert a.docs["sources/contracts/HS-2026-01.md"].access == "confidential"


def test_marking_parts() -> None:
    assert (
        marking.level_of("Internal only") == "internal"
        and marking.level_of("Everyone") == "public"
        and marking.level_of("gold") == ""
    )
    assert (
        marking.key_of("Access Level")
        and marking.key_of("clasification")
        and not marking.key_of("Security deposit")
        and not marking.key_of("Accessories")
    )
    assert TOML and PAGE


# ── what a person may not read changes nothing that is shown ──

SIDE = "# Side letter\n\n10 June 2026. Otter Cup Film: both parties agreed that the notice period is now 120 days.\n"
PRIVATE = "---\ntype: note\n---\n\n# Otter Cup Film private\n\nPayment terms: 95 days.\n"


def seen(d: Desk, user: User) -> str:
    """Everything a person gets to see, as one text."""
    a = d.view(user)
    parts: list[Any] = [
        {k: x for k, x in d.summary(user).items() if k != "ms"}, [cli.as_dict(f) for f in d.findings(user, "all")], [(q.page, q.line, q.why, q.shown) for q in d.questions(user)],
        [(x.claim.doc, x.claim.start, x.verdict, x.note) for x in a.verdicts], sorted(a.docs), sorted(e for e in a.registry.entities), [(k, str(f.current and f.current.value)) for k, f in sorted(a.facts.items())], a.unreadable,
        [p.label for f in d.findings(user) for p in d.proposals(f, user)[0]],
    ]  # fmt: skip
    if user.clearance != "confidential":
        r = report.weekly(d, user.clearance)
        parts.append({k: x for k, x in r.items() if k != "log_head"})
    return json.dumps(parts, ensure_ascii=False, default=str)


@pytest.mark.parametrize(
    "page",
    [PAGE, swap("60 days", "90 days"), swap("60 days", "120 days"), swap("status: active", "status: active\naccess: public")],
)
@pytest.mark.parametrize(
    "secret",
    [
        {"sources/secret/side.md": SIDE}, {"pages/secret/otter2.md": PRIVATE}, {"pages/secret/project-lynx-takeover.md": "---\ntype: client\nname: Otter Cup\nowner: Mia Stone\nstatus: active\ncontact: Paul Reed\n---\n\n# Otter Cup\n"},
        {"sources/secret/accounts.csv": "Account,Domain,Primary contact\nOtter Cup Holding,ottercup.example,Rita Lange\n"}, {"sources/secret/broken.md": b"a\x00b"}, {"sources/meetings/x.md": "---\naccess: hr\n---\n\n" + SIDE},
        {"pages/secret/hub.md": "# Hub\n\n[otter](../deals/otter.md)\n"},
    ],
)  # fmt: skip
def test_nothing_shown_depends_on_a_file_one_may_not_read(desk: Callable[..., Desk], page: str, secret: dict[str, Any]) -> None:
    without, with_ = desk({"pages/deals/otter.md": page}), desk({"pages/deals/otter.md": page, **secret})
    for user in (ANNA, User("P", "public"), READER):
        assert seen(with_, user) == seen(without, user)
    assert seen(with_, BOSS) != seen(without, BOSS)


def test_a_correction_is_refused_when_a_hidden_file_knows_better(desk: Callable[..., Desk]) -> None:
    """The page says 90, the contract 60, a confidential side letter 120: an internal reader must not write 60."""
    d = desk({"pages/deals/otter.md": swap("60 days", "90 days"), "sources/secret/side.md": SIDE})
    f = next(f for f in d.findings(ANNA) if f.attr == "notice")
    assert f.correct_shown.startswith("60")
    with pytest.raises(StoreError, match="every file") as e:
        d.accept(f.key, "fix", ANNA)
    assert (
        "120" not in str(e.value)
        and "side" not in str(e.value)
        and "90 days" in (d.root / "pages/deals/otter.md").read_text(encoding="utf-8")
    )
    assert d.fact("Otter Cup Film", "notice", ANNA)["facts"] == []  # nor is an older value passed off as the current one


def test_nothing_is_copied_out_of_a_confidential_page(desk: Callable[..., Desk]) -> None:
    files = {"sources/contracts/HS-2026-01.md": CONTRACT.replace("Invoices are payable within 30 days of receipt.", ""), "pages/deals/otter.md": swap("Notice period: 60 days.", "Notice period: 60 days. Payment terms: 14 days."), "pages/secret/otter2.md": PRIVATE}  # fmt: skip
    d = desk(files)
    (f,) = [f for f in d.findings(BOSS) if f.cls == "pages_disagree"]
    options, _ = d.proposals(f, BOSS)
    assert [p.path for p in options] in ([], ["pages/secret/otter2.md"])  # only into the closed page, never out of it
    with pytest.raises(StoreError):
        d.accept(f.key, next(x for x in ("take-other", "keep-this") if x not in {p.id for p in options}), BOSS)
    assert "95" not in (d.root / "pages/deals/otter.md").read_text(encoding="utf-8")


def test_a_missing_field_is_not_filled_from_a_confidential_source(desk: Callable[..., Desk]) -> None:
    files = {
        "pages/deals/otter.md": swap("owner: Mia Stone\n", ""),
        "sources/crm/deals.csv": "Deal ID,Deal,Account,Stage,Last modified\nHS-2026-01,Otter Cup Film,Otter Cup,Closed won,2026-02-01\n",
        "sources/contracts/HS-2026-01.md": CONTRACT.replace(" Harbour Studio's account manager is Mia Stone.", ""),
        "sources/secret/note.md": "# Minutes\n\nDate: 2026-06-01\n\nAgreed: the owner of the Otter Cup Film is Jon Weiss.\n",
    }
    d = desk(files)
    (f,) = [f for f in d.findings(BOSS) if f.cls == "missing_field" and f.attr == "owner"]
    options, why = d.proposals(f, BOSS)
    assert options == [] and ("confidential" in why or "ask the page's owner" in why)
    (g,) = [f for f in d.findings(ANNA) if f.cls == "missing_field" and f.attr == "owner"]
    assert "Jon" not in json.dumps(cli.as_dict(g)) and d.proposals(g, ANNA)[0] == []


def test_the_path_of_a_confidential_page_is_not_written_into_another(desk: Callable[..., Desk]) -> None:
    secret = "---\ntype: client\nname: Otter Cup\nowner: Mia Stone\nstatus: active\ncontact: Paul Reed\n---\n\n# Otter Cup\n"  # secret-scan: ignore (test fixture, not a secret)
    open_ = "---\ntype: client\nowner: Mia Stone\nstatus: active\ncontact: Paul Reed\n---\n\n# Otter Cup\n\nx\n"
    for a, b in ((secret + "word " * 80, open_), (secret, open_ + "word " * 80)):
        d = desk({"pages/secret/project-lynx-takeover-of-otter.md": a, "pages/zz/otter-cup.md": b})
        found = [f for f in d.findings(BOSS) if f.cls == "duplicate_entity"]
        assert found and all(p.path.startswith("pages/secret/") for f in found for p in d.proposals(f, BOSS)[0])
        assert not [f for f in d.findings(ANNA) if f.cls == "duplicate_entity"]
    d = desk({"pages/secret/x.md": "# Lynx plan\n\nText.\n"})  # an orphan: linking it from the index would name it there
    for f in d.findings(BOSS):
        if f.cls == "orphan" and "secret" in f.page:
            assert d.proposals(f, BOSS)[0] == []


def test_logs_changes_and_reports_hide_what_one_may_not_read(
    desk: Callable[..., Desk], capsys: pytest.CaptureFixture[str]
) -> None:
    files = {"pages/secret/plan.md": "---\ntype: deal\nclient: Otter Cup\n---\n# Otter Cup Film\n\nNotice period: 95 days.\n"}
    d = desk({**files, "pages/deals/otter.md": swap("60 days", "90 days")})
    f = next(f for f in d.findings(BOSS) if f.page == "pages/secret/plan.md" and f.cls == "contradicted")
    jid = d.accept(f.key, "fix", BOSS)
    d.log_minutes(f.key, 50, 1, BOSS)
    d.revert(jid, "SECRETREASON 95", BOSS)
    d.reject(f.key, "SECRETREASON", BOSS)
    d.reopen(f.key, BOSS)
    d.add_file("source", "layoffs-plan.md", b"---\naccess: confidential\n---\n\n# Layoffs\n", BOSS)
    assert len(d.audit(BOSS)) == 6 and d.audit(ANNA) == [] and d.decisions(ANNA) == []
    g = next(f for f in d.findings(ANNA) if f.attr == "notice")
    d.reject(g.key, "checked by phone", ANNA)
    for n in (1, 2):
        assert d.change(n, BOSS)["id"] == n
        with pytest.raises(NotAllowed):
            d.change(n, ANNA)
        with pytest.raises(NotAllowed):
            d.revert(n, "x", ANNA)
    for level in ("internal", "public"):
        text = report.markdown(report.weekly(d, level)) + json.dumps(
            {k: x for k, x in report.weekly(d, level).items() if k != "log_head"}
        )
        assert "SECRET" not in text and "95" not in text and "secret" not in text and "layoffs" not in text
    d.close()
    out = io.StringIO()
    cli.run(["log", str(d.root)], out)
    text = out.getvalue()
    assert "1 entries" in text and "secret" not in text and "layoffs" not in text
    assert [x.split()[0] for x in text.splitlines()[:-1]] == ["1"]  # no number that shows the hidden rows before it
    out = io.StringIO()
    cli.run(["log", str(d.root), "--clearance", "confidential"], out)
    assert "7 entries" in out.getvalue()


def test_a_file_that_becomes_confidential_takes_its_records_with_it(make: Make) -> None:
    root = make({"pages/deals/otter.md": swap("60 days", "90 days")})
    d = Desk(root)
    f = next(f for f in d.findings(ANNA) if f.attr == "notice")
    jid = d.accept(f.key, "fix", ANNA)
    assert len(d.audit(ANNA)) == 1
    contract = root / "sources/contracts/HS-2026-01.md"
    contract.write_text("Strictly confidential\n\n" + contract.read_text(encoding="utf-8"), encoding="utf-8")
    d.refresh()
    assert d.audit(ANNA) == [] and d.decisions(ANNA) == [] and len(d.audit(BOSS)) == 1
    with pytest.raises(NotAllowed):
        d.change(jid, ANNA)
    d.close()


def test_stored_readings_go_when_their_file_becomes_confidential(make: Make) -> None:
    from test_model import about

    memo = "# M\n\n4 May 2026. Otter Cup Film: CANARYX all good, 48,000 euro in total.\n"
    root = make({MEMO: memo})
    a = workspace.analyse(root, clearance="internal")
    model = about(
        "The contract is worth", "€48,000", "value", "supported", "48,000 euro", "CANARYX all good, 48,000 euro in total"
    )
    store, _ = reading.read(a, llm.Client(model, root / ".factkeeper" / "answers", 10))
    store.save(root / ".factkeeper" / "readings.json")
    home = root / ".factkeeper"

    def holds() -> list[str]:
        return [p.name for p in home.rglob("*") if p.is_file() and b"CANARYX" in p.read_bytes()]

    assert len(holds()) >= 2
    Desk(root).refresh()
    assert len(holds()) >= 2  # nothing is thrown away without a reason
    old = list((home / "answers").rglob("*.json"))
    (root / MEMO).write_text("---\naccess: board\n---\n\n" + memo, encoding="utf-8")
    d = Desk(root)
    d.refresh()
    assert holds() == [] and len(list((home / "answers").rglob("*.json"))) < len(old)
    d.close()
    (home / "answers" / "read").mkdir(parents=True, exist_ok=True)
    (home / "answers" / "read" / "x.json").write_text('{"answer": {}, "meta": {}}', encoding="utf-8")  # does not say what it held
    (home / "readings.json").write_text("{broken", encoding="utf-8")
    d = Desk(root)
    d.refresh()
    assert not (home / "answers" / "read" / "x.json").exists() and not (home / "readings.json").exists()
    d.close()


# ── a person says otherwise ──


def test_what_may_be_a_marking_is_listed_and_can_be_let_go(make: Make) -> None:
    text = "# Minutes\n\n4 May 2026. Otter Cup Film: we agreed the rebate is confidential, so do not mention it to the Badger people.\n"
    root = make({MEMO: text})
    d = Desk(root)
    assert [x.path for x in d.markings(BOSS)] == [MEMO] and d.markings(ANNA) == [] and MEMO not in d.view(ANNA).docs
    for who, why, exc in ((ANNA, "x", NotAllowed), (BOSS, " ", StoreError), (User("R", "confidential", False), "x", NotAllowed)):
        with pytest.raises(exc):
            d.release(MEMO, why, who)
    with pytest.raises(StoreError, match="marked"):
        d.release("pages/deals/otter.md", "x", BOSS)
    d.release(MEMO, "read it: only a rebate", BOSS)
    assert d.markings(BOSS) == [] and MEMO in d.view(ANNA).docs and d.store.audit()[0].action == "release" and d.audit(ANNA) == []
    (root / MEMO).write_text(text + "\nMore.\n", encoding="utf-8")  # another text: to be looked at again
    d.refresh()
    assert [x.path for x in d.markings(BOSS)] == [MEMO]
    d.close()
    out = io.StringIO()
    assert cli.run(["markings", str(root)], out) == 2 and MEMO not in out.getvalue()
    assert cli.run(["markings", str(root), "--clearance", "confidential"], out) == 0 and MEMO in out.getvalue()
    assert (
        cli.run(["release", str(root), MEMO, "--reason", "fine", "--actor", "Boss", "--clearance", "confidential"], io.StringIO())
        == 0
    )
    (root / ".factkeeper" / "released.json").write_text("[1]", encoding="utf-8")  # a broken list lets nothing go
    assert MEMO not in workspace.analyse(root, clearance="internal").docs


def test_a_marked_file_cannot_be_added_by_who_may_not_read_it(desk: Callable[..., Desk]) -> None:
    d = desk()
    for text in (b"---\naccess: hr\n---\nx", b"# A\n\nStrictly confidential\n"):
        with pytest.raises(StoreError, match="confidential"):
            d.add_file("source", "a.md", text, ANNA)
    assert d.add_file("source", "a.md", b"---\naccess: hr\n---\nx", BOSS)
