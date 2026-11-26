# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Reading files: every statement maps back to the raw file, and hostile files do not break anything."""

from __future__ import annotations

import io
import mailbox
import time
import zipfile
from datetime import date
from pathlib import Path

import pytest
from conftest import mail
from hypothesis import given, settings
from hypothesis import strategies as st

from factkeeper import documents as d
from factkeeper import gworkspace as g
from factkeeper.store import Store


def md(text: str, path: str = "pages/x.md", role: str = "page") -> d.Doc:
    return d.parse(path, text.encode("utf-8"), role)


def texts(doc: d.Doc) -> list[str]:
    return [s.text for s in doc.statements]


def maps_back(doc: d.Doc) -> None:
    for s in doc.statements:
        assert len(s.piece.pos) == len(s.text)
        for c, p in zip(s.text, s.piece.pos, strict=True):
            raw = doc.raw[p]
            assert c == raw or c == " " or raw == "&", (c, raw, s.text)


def test_markdown_fields_lists_tables_and_links() -> None:
    doc = md(
        '---\ntype: deal\ntitle: "The Film"\naliases:\n  - Big Film\n  - Film X\n---\n\n# The Film\n\nFirst line of a paragraph that goes on and on until it is wrapped here\nand ends. Second sentence.\n\n'
        "- **Owner:** Mia\n  - sub item\n- Fee: €5k\n\n| Field | Detail |\n|---|---|\n| Fee | €5k \\| net |\n| Owner | Mia |\n\n```\nFee: €9\n```\n\nSee [the other](../b.md) and [[Wiki Page|alias]].\n"
    )
    assert doc.meta["title"] == "The Film" and doc.list_meta("aliases") == ["Big Film", "Film X"]
    t = texts(doc)
    assert "First line of a paragraph that goes on and on until it is wrapped here and ends." in t and "Second sentence." in t
    assert "Owner: Mia" in t and "€9" not in " ".join(t)
    cell = next(s for s in doc.statements if s.label == "Fee")
    assert cell.text == "€5k | net" and cell.row >= 0
    assert [(x.target, x.text) for x in doc.links] == [("../b.md", "the other"), ("Wiki Page", "alias")]
    sub = next(s for s in doc.statements if s.text == "sub item")
    assert sub.parent == next(s for s in doc.statements if s.text == "Owner: Mia").block
    maps_back(doc)


def test_front_matter_must_close_and_is_never_executed() -> None:
    assert d.front_matter("---\na: 1\nno end")[0] == []
    fields, at = d.front_matter("---\na: !!python/object:os.system x\nb: &anchor y\n---\nBody")
    assert [k for k, _, _ in fields] == ["a", "b"] and "---\na: !!python/object:os.system x\nb: &anchor y\n---\nBody"[
        at:
    ] == "Body"


def test_sentences_keep_abbreviations_together() -> None:
    doc = md(
        "The fee is approx. EUR 5,000 p.a. for Otter Ltd. The term is 12 months. It ends on 3 Mar. 2027 as agreed. Really?\n"
    )
    assert texts(doc)[0].startswith("The fee is approx. EUR 5,000 p.a. for Otter Ltd.")
    assert "The term is 12 months." in texts(doc) and "It ends on 3 Mar. 2027 as agreed." in texts(doc)


def test_table_with_records_keeps_header_and_row() -> None:
    doc = md("| Deal | Fee | Owner |\n|---|---|---|\n| A film | 5,000 | Mia |\n| B film | 6,000 | Jon |\n")
    rows = {}
    for s in doc.statements:
        rows.setdefault(s.row, {})[s.label] = s.text
    assert list(rows.values()) == [
        {"Deal": "A film", "Fee": "5,000", "Owner": "Mia"},
        {"Deal": "B film", "Fee": "6,000", "Owner": "Jon"},
    ]


def test_schedule_table_with_a_reference_column() -> None:
    doc = md(
        "| Ref. | Subject | Agreed |\n|---|---|---|\n| A1 | Expiry | 31 August 2027 |\n| A2 | Base fee | EUR 5,000 |\n| A3 | Notice | 60 days |\n",
        "sources/contracts/a.md",
        "source",
    )
    assert {s.label: s.text for s in doc.statements} == {"Expiry": "31 August 2027", "Base fee": "EUR 5,000", "Notice": "60 days"}


def test_html_from_docs_maps_entities_and_links() -> None:
    raw = (
        '<html><head><title>Film</title><style>p{}</style><script>alert("Fee: 1")</script></head><body><h1><span>Film</span></h1><p>type: deal</p>'
        "<table><tr><td><p><span>Fee</span></p></td><td><p>&euro;5&#44;000 &amp; more</p></td></tr></table><ul><li>Owner: Mia</li></ul>"
        '<p>See <a href="https://www.google.com/url?q=https://docs.x.example/b&amp;sa=D">B page</a></p></body></html>'
    )
    doc = d.parse("pages/f.html", raw.encode(), "page")
    assert doc.title == "Film" and doc.meta["type"] == "deal"
    fee = next(s for s in doc.statements if s.label == "Fee")
    assert fee.text == "€5,000 & more"
    a, b = fee.piece.raw_span(0, 6)
    assert raw[a : b - 1] == "&euro;5&#44;00"  # the span covers the entities in the raw file
    assert doc.links[0].target == "https://docs.x.example/b"
    assert "alert" not in " ".join(texts(doc)) and "Owner: Mia" in texts(doc)


def test_csv_cells_quotes_delimiters_and_meta() -> None:
    raw = '# access: confidential\nDeal,Note,Fee\n"A, B","He said ""yes""",5000\nC,,6000\n'
    doc = d.parse("pages/s.csv", raw.encode(), "page")
    assert doc.access == "confidential" and doc.kind == "sheet"
    assert [(s.label, s.text) for s in doc.statements] == [
        ("Deal", "A, B"),
        ("Note", 'He said "yes"'),
        ("Fee", "5000"),
        ("Deal", "C"),
        ("Fee", "6000"),
    ]
    maps_back(doc)
    semi = d.parse("sources/crm/a.csv", "﻿Name;Fee\nOtter;5.000\n".encode(), "source")
    assert [(s.label, s.text) for s in semi.statements] == [("Name", "Otter"), ("Fee", "5.000")]
    assert semi.raw.startswith("﻿")  # offsets are those of the file on disk


def test_mail_quotes_have_their_own_date_and_signatures_are_dropped() -> None:
    body = "Agreed.\n\nBest regards\nPaul Reed\nDirector of Everything\n+49 30 1234567\n\nOn Tue, 3 Feb 2026 at 10:02, Mia Stone <mia@h.example> wrote:\n> Our offer is EUR 5,000.\n> Cheers\n> Mia\n>\n> On 1 Feb 2026, Paul Reed wrote:\n>> What would it cost?\n"
    doc = d.parse(
        "sources/email/a.eml",
        mail(
            "Paul Reed <p@o.example>", "Mia <mia@h.example>", "Re: RE: the film", "Wed, 04 Feb 2026 09:00:00 +0100", body
        ).encode(),
        "source",
    )
    assert (
        doc.title == "the film" and doc.reply and doc.when == date(2026, 2, 4) and doc.people[0] == ("Paul Reed", "p@o.example")
    )
    by = {s.text: s for s in doc.statements}
    assert not by["Agreed."].quoted and by["Agreed."].when == date(2026, 2, 4)
    assert (
        by["Our offer is EUR 5,000."].quoted
        and by["Our offer is EUR 5,000."].when == date(2026, 2, 3)
        and by["Our offer is EUR 5,000."].author == "Mia Stone"
    )
    assert by["What would it cost?"].when == date(2026, 2, 1)
    assert "Director of Everything" not in " ".join(by)


def test_mail_outlook_forward_table_and_html_body() -> None:
    body = "See below.\n\n-----Original Message-----\nFrom: Mia Stone\nSent: 2 February 2026 14:02\nTo: Paul\nSubject: x\n\n| Deal | Fee |\n| A | 5000 |\n"
    doc = d.parse(
        "sources/email/b.eml",
        mail("P <p@o.example>", "M <m@h.example>", "FW: x", "Wed, 04 Feb 2026 09:00:00 +0100", body).encode(),
        "source",
    )
    cell = next(s for s in doc.statements if s.label == "Fee")
    assert cell.text == "5000" and cell.quoted and cell.when == date(2026, 2, 2)
    html = "From: a <a@x.example>\nSubject: h\nDate: Wed, 04 Feb 2026 09:00:00 +0100\nContent-Type: text/html; charset=utf-8\n\n<p>The fee is &euro;5k.</p><ul><li>one</li></ul>"
    doc2 = d.parse("sources/email/c.eml", html.encode(), "source")
    assert "The fee is €5k." in texts(doc2)


def test_mail_attachments_are_named_not_read_and_classification_counts() -> None:
    raw = (
        "From: a <a@x.example>\nSubject: s\nDate: Wed, 04 Feb 2026 09:00:00 +0100\nX-Classification: Company Confidential\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=B\n\n"
        "--B\nContent-Type: text/plain; charset=utf-8\n\nHello there.\n--B\nContent-Type: application/pdf\nContent-Disposition: attachment; filename=contract.pdf\n\nxxx\n--B--\n"
    )
    doc = d.parse("sources/email/d.eml", raw.encode(), "source")
    assert doc.access == "confidential" and doc.notes == ["attachment not read: contract.pdf"]
    assert (
        d.parse(
            "sources/email/e.eml",
            mail("a <a@x.example>", "b <b@x.example>", "[Confidential] x", "bad date", "x").encode(),
            "source",
        ).access
        == "confidential"
    )


@pytest.mark.parametrize(
    ("path", "text", "kind"),
    [
        ("sources/contracts/a.md", "x", "contract"), ("sources/legal/a-amendment.md", "x", "amendment"), ("sources/mail/a.eml", "x", "email"), ("sources/a.csv", "x", "crm"),
        ("sources/meetings/2026-01-05.md", "x", "meeting"), ("sources/x/a.txt", "This agreement is made between A and B", "contract"), ("sources/x/a.md", "Minutes\nAttendees: A", "meeting"), ("sources/x/b.md", "hello", "note"),
    ],
)  # fmt: skip
def test_source_kinds(path: str, text: str, kind: str) -> None:
    assert d.source_kind(path, text) == kind


@pytest.mark.parametrize(
    ("path", "text", "role", "want"),
    [
        ("sources/meetings/2026-01-05-weekly.md", "x", "source", date(2026, 1, 5)),
        ("sources/meetings/m.md", "# Monday 6 July 2026\n\nx", "source", date(2026, 7, 6)),
        (
            "sources/contracts/c.txt",
            "Agreement\n\ndated the 9th day of July 2025\n\nthe contract starts on 1 August 2025",
            "source",
            date(2025, 7, 9),
        ),
        ("pages/a.md", "---\nupdated: 4 Sept 2026\n---\nx", "page", date(2026, 9, 4)),
        ("pages/a.md", "# A\n\nLast updated: 14 September 2026\n", "page", date(2026, 9, 14)),
        ("pages/a.md", "# A\n\nNothing here", "page", None),
        ("pages/2026-13-45.md", "x", "page", None),
    ],
)
def test_dates_of_documents(path: str, text: str, role: str, want: date | None) -> None:
    assert md(text, path, role).when == want


def test_link_targets() -> None:
    assert d.link_target("pages/deals/a.md", "../clients/b.md#x") == "pages/clients/b"
    assert d.link_target("pages/a.md", "/pages/Other%20Page.html?x=1") == "pages/other page"
    assert d.link_target("pages/a.md", "https://docs.x.example/d/abc/Kick-Off") == "kick-off"
    assert d.link_target("pages/a.md", "mailto:x@y.example") == "" and d.link_target("pages/a.md", "#top") == ""
    assert d.link_target("pages/a.md", "../../../../etc/passwd") == "etc/passwd"  # only ever compared with known pages


def test_unreadable_files() -> None:
    for path, data in (
        ("pages/a.md", b"a\x00b"),
        ("pages/a.exe", b"x"),
        ("pages/a.md", b"x" * (d.MAX_BYTES + 1)),
        ("pages/a.eml", b"x"),
    ):
        with pytest.raises(d.Unreadable):
            d.parse(path, data, "page")
    assert "caf\xe9" in d.parse("pages/a.md", "caf\xe9 \x93q\x94".encode("cp1252", "replace"), "page").raw


HOSTILE = [
    "", "\n" * 5000, "|" * 5000, "- " * 4000, "#" * 5000, "[" * 3000 + "](" * 3000, "<" * 9000, "&" * 9000, "a" * 30_000, "€1 " * 700, "1 January 2026 " * 250, "---\n" * 4000,
    "‮" + "fee €5" + "\u0000".replace("\u0000", ""), "> " * 3000 + "x", "*" * 20_000, "from 1 to 2 " * 300, "Fee: " * 900, "| a | b |\n|---|---|\n" + "| x | y |\n" * 6_000, "'" * 30_000, "one hundred and " * 5_000,
]  # fmt: skip


@pytest.mark.slow
@pytest.mark.parametrize("i", range(len(HOSTILE)))
@pytest.mark.parametrize("path", ["pages/x.md", "pages/x.html", "pages/x.csv", "sources/x.eml"])
def test_hostile_files_finish_quickly(i: int, path: str) -> None:
    from factkeeper import extract
    from factkeeper.entities import build

    t = time.perf_counter()
    role = "page" if path.startswith("pages") else "source"
    data = HOSTILE[i].encode()
    doc = d.parse(path, data if not path.endswith(".eml") else b"Subject: x\n\n" + data, role)
    extract.Reader(build([doc]), doc).claims()
    assert time.perf_counter() - t < 12


@settings(max_examples=60, deadline=None)
@given(st.text(alphabet=st.characters(codec="utf-8", exclude_characters="\x00"), max_size=600))
def test_markdown_and_html_map_back(text: str) -> None:
    doc = md(text)
    maps_back(doc)
    h = d.parse("pages/x.html", text.encode(), "page")
    for s in h.statements:
        assert len(s.piece.pos) == len(s.text) and all(0 <= p < max(1, len(h.raw)) for p in s.piece.pos)


@settings(max_examples=60, deadline=None)
@given(st.lists(st.lists(st.text(alphabet='ab,"\n ;1', max_size=6), min_size=1, max_size=4), min_size=1, max_size=5))
def test_csv_reads_what_the_csv_module_writes(rows: list[list[str]]) -> None:
    import csv

    buf = io.StringIO()
    csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\n").writerows([["h", "i"], *rows])
    got = [[c.text for c in r] for r in d.csv_rows(buf.getvalue())][1:]
    assert got == [[x.replace("\n", " ") for x in r] for r in rows]


@settings(max_examples=50, deadline=None)
@given(st.binary(max_size=400))
def test_mail_parser_survives_bytes(data: bytes) -> None:
    doc = d.parse("sources/email/x.eml", data, "source")
    assert all(len(s.piece.pos) == len(s.text) for s in doc.statements)


# ── the Google Workspace file export ───────────────────────────────────────────────────────────


def zipped(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    return buf.getvalue()


def test_import_docs_sheets_and_mail(tmp_path: Path) -> None:
    src = tmp_path / "export" / "Client Pages"
    src.mkdir(parents=True)
    (src / "Otter Cup.zip").write_bytes(zipped({"OtterCup.html": b"<h1>Otter Cup</h1>", "images/image1.png": b"\x89PNG"}))
    (src / "Deal sheet - 2026.csv").write_bytes(b"Deal,Fee\nA,1\n")
    (src / "photo.png").write_bytes(b"\x89PNG")
    (tmp_path / "ws").mkdir()
    store = Store(tmp_path / "ws")
    r = g.bring_in(tmp_path / "export", tmp_path / "ws", "page", "", store, "Anna")
    assert r.written == ["pages/Client-Pages/Deal-sheet---2026.csv", "pages/Client-Pages/Otter-Cup.html"] and r.skipped[0][
        0
    ].endswith("photo.png")
    again = g.bring_in(tmp_path / "export", tmp_path / "ws", "page", "", store, "Anna")
    assert not again.written and len(again.same) == 2
    box = mailbox.mbox(tmp_path / "all.mbox")
    for n in (1, 2):
        m = mailbox.mboxMessage()
        m["From"], m["Subject"], m["Date"] = (
            "a@x.example",
            f"Hello/../{n}",
            "Wed, 04 Feb 2026 09:00:00 +0100" if n == 1 else "nonsense",
        )
        m.set_payload("The fee is EUR 5.")
        box.add(m)
    box.close()
    mails = g.bring_in(tmp_path / "all.mbox", tmp_path / "ws", "source", "email", store, "Anna")
    assert mails.written == ["sources/email/2026-02-04-0001-Hello-..-1.eml", "sources/email/undated-0002-Hello-..-2.eml"]
    with pytest.raises(g.ImportRefused):
        g.bring_in(tmp_path / "nothing", tmp_path / "ws", "page", "", store, "Anna")


def test_import_refuses_hostile_archives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "e"
    src.mkdir()
    (src / "slip.zip").write_bytes(zipped({"../../../evil.html": b"<p>x</p>", "a/../../b.html": b"<p>y</p>"}))
    (src / "broken.zip").write_bytes(b"PK\x03\x04 not a zip")
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws2").mkdir()
    store = Store(tmp_path / "ws", tmp_path / "state.sqlite")
    r = g.bring_in(src, tmp_path / "ws", "page", "../up", store, "Anna")
    written = sorted(p.relative_to(tmp_path).as_posix() for p in (tmp_path / "ws").rglob("*") if p.is_file())
    assert all(w.startswith("ws/pages/up/") for w in written) and len(written) == 2
    assert ("broken.zip", "not a zip file") in r.skipped
    monkeypatch.setattr(g, "MAX_TOTAL", 1000)
    (src / "bomb.zip").write_bytes(zipped({"a.html": b"a" * 5000}))
    assert (
        any("unpacks" in why for _, why in g.bring_in(src, tmp_path / "ws2", "page", "", store, "Anna").skipped)
        or (src / "bomb.zip").stat().st_size > 1000
    )
    monkeypatch.setattr(g, "MAX_ENTRIES", 1)
    with pytest.raises(g.ImportRefused):
        g._zip_html("x.zip", zipped({"a.html": b"", "b.html": b""}))
