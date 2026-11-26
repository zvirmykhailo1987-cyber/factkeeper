# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Files made to exhaust the reader, and questions put in order."""

from __future__ import annotations

import contextlib
import random
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
from conftest import ANNA, INDEX, PAGE, mail, swap

from factkeeper import documents, triage, workspace
from factkeeper.check import Analysis, Evidence, Question
from factkeeper.service import MAX_STATEMENTS, Desk
from factkeeper.store import StoreError

Make = Callable[..., Path]

N = 120_000
HOSTILE: dict[str, tuple[str, bytes]] = {
    "quotes in a csv": ("crm/x.csv", ("Account,Note\n" + 'a"' * (N // 2)).encode()),
    "open tags": ("notes/x.html", b"<a " * (N // 3)),
    "open comments": ("notes/x.html", b"<!--" * (N // 4)),
    "open declarations": ("notes/x.html", b"<!a " * (N // 4)),
    "endless script": ("notes/x.html", b"<script>" + b"</s" * (N // 3)),
    "many small paragraphs": ("notes/x.html", b"<p>a</p>\n" * (N // 9)),
    "nested tables": ("notes/x.html", b"<table>" * (N // 7)),
    "many addresses": ("email/x.eml", b"From: a@b.c\nTo: " + b", ".join(b"a%d@b.c" % i for i in range(N // 12)) + b"\nSubject: x\n\nhi"),
    "many parameters": ("email/x.eml", b"From: a@b.c\nContent-Type: text/plain; " + b";".join(b"a*%d=1" % i for i in range(N // 8)) + b"\n\nhi"),
    "encoded words": ("email/x.eml", b"From: a@b.c\nSubject: " + b"=?utf-8?q?a?= " * (N // 14) + b"\n\nhi"),
    "nested parts": ("email/x.eml", b"From: a@b.c\n" + b"".join(b"Content-Type: multipart/mixed; boundary=b%d\n\n--b%d\n" % (i, i) for i in range(N // 60)) + b"Content-Type: text/plain\n\nhi\n"),
    "nested mails": ("email/x.eml", b"From: a@b.c\n" + b"Content-Type: message/rfc822\n\n" * (N // 31) + b"\nhi"),
    "brackets": ("notes/x.md", b"[" * N),
    "front matter": ("notes/x.md", b"---\n" + b"a: 1\n" * (N // 5) + b"---\n"),
    "digits": ("notes/x.md", b"1" * N),
    "many names": ("crm/accounts2.csv", ("Account,Domain\n" + "".join(f"Klient{i} Holding,k{i}.example\n" for i in range(N // 100))).encode()),
    "spaces": ("notes/x.md", b"---\na:" + b" " * N + b"\n"),
    "spaced letters": ("notes/x.md", b"a " * (N // 2)),
}  # fmt: skip


@pytest.mark.slow
@pytest.mark.parametrize("name", HOSTILE)
def test_no_file_holds_the_reader_up(make: Make, name: str) -> None:
    path, data = HOSTILE[name]
    root = make({f"sources/{path}": data, "pages/deals/otter.md": swap("60 days", "90 days")})
    t = time.perf_counter()
    a = workspace.analyse(root)
    assert time.perf_counter() - t < 60, name  # the laptop is shared; what is quadratic takes many minutes
    assert any(f.attr == "notice" for f in a.findings)  # and the rest of the workspace is read


def test_no_odd_bytes_break_the_reader() -> None:
    rnd = random.Random(5)
    toks = ["<", "</", "<!", "<![", "-->", "<table>", "<td>", "</tr>", "&#xFFFFFFFF;", "&#0;", "&#55296;", "&bogus;", "\n", "Owner: ", "€48k", "31.02.2027", "9999-99-99", "1e999", "999999999999999999 EUR", "1 January 10000", "99999999999 months", "-5%", "|", "---", "# ", "- ", "```", "[[x]]", "Q4 9999", "٣", "²", "in 99999999 days", "access: ", "confidential"]  # fmt: skip
    heads = [
        b"From: ",
        b"To: ",
        b"Subject: ",
        b"Date: ",
        b"Content-Type: ",
        b"Content-Transfer-Encoding: ",
        b"MIME-Version: ",
        b"Sensitivity: ",
        b"Message-ID: ",
        b"References: ",
        b"msip_labels: ",
    ]
    vals = [
        b"a@b.c",
        b"<",
        b'"',
        b"=?utf-8?b?w6?=",
        b"multipart/mixed; boundary=x",
        b"text/plain; charset=idna",
        b"text/plain; charset=\x00",
        b"message/rfc822",
        b"base64",
        b"\xff\xfe",
        b"(((",
        b"Mon, 99 May 2026 10:00:00 +9999",
        b":;",
        b"<<<>>>",
        b"=?x?q?a?=",
    ]
    for _ in range(1500):
        text = "".join(rnd.choice(toks) + rnd.choice(["", " ", "\n"]) for _ in range(rnd.randint(1, 14))).encode(
            "utf-8", "surrogatepass"
        )
        for path in ("sources/notes/x.md", "sources/notes/x.html", "sources/crm/x.csv", "pages/x.md"):
            try:
                documents.parse(path, text, "page" if path.startswith("pages") else "source")
            except documents.Unreadable as exc:
                assert "<!" in text.decode("utf-8", "replace"), exc
        eml = b"".join(rnd.choice(heads) + rnd.choice(vals) + b"\n" for _ in range(rnd.randint(1, 7))) + b"\nhi"
        with contextlib.suppress(documents.Unreadable):
            documents.parse("sources/email/x.eml", eml, "source")


def test_a_file_with_very_many_rows_is_for_the_command_line(desk: Callable[..., Desk]) -> None:
    d = desk()
    text = "Account,Domain\n" + "".join(f"K{i},k{i}.example\n" for i in range(MAX_STATEMENTS))
    with pytest.raises(StoreError, match="factkeeper import"):
        d.add_file("source", "big.csv", text.encode(), ANNA)


def test_the_same_names_are_still_found_among_many(analyse: Callable[..., Analysis]) -> None:
    rows = "Account,Domain\n" + "".join(f"Firm{chr(97 + i % 26)}{chr(97 + i // 26)}xyz Media,f{i}.example\n" for i in range(200))
    head = "---\ntype: client\nowner: Mia Stone\nstatus: active\ncontact: Paul Reed\n---\n\n"
    files = {
        "sources/crm/accounts2.csv": rows,
        "pages/clients/a.md": f"{head}# Sandberg Rowing\n",
        "pages/clients/b.md": f"{head}# Sandbergs Rowing\n",
        "pages/index.md": INDEX + "[a](clients/a.md) [b](clients/b.md)\n",
    }
    a = analyse(files)
    assert [f.cls for f in a.findings if "Sandberg" in f.title] == ["duplicate_entity"]


# ── which question first ──


def q(
    a: Analysis,
    attr: str,
    topic: str = "no_source",
    page: str = "pages/deals/otter.md",
    line: int = 13,
    ev: bool = False,
    **kw: object,
) -> Question:
    evidence = [Evidence("sources/x.md", 1, "x", "x", None, "note", "related")] if ev else []
    claim = next((c for c in a.claims.get(page, []) if c.attr == attr), None)
    return Question(
        page, line, "deal:otter cup film", attr, str(kw.get("shown", "x")), "s", "why", evidence, "internal", claim, topic
    )


def test_what_matters_comes_first(analyse: Callable[..., Analysis]) -> None:
    a = analyse()
    small, big = q(a, "count:episode", shown="4 films"), q(a, "value", "disputed", ev=True)
    late, asked = q(a, "role"), q(a, "notice", "reading", ev=True)
    got = triage.groups(a, [small, late, asked, big], date(2026, 10, 30))
    assert (
        [g.questions[0] for g in got][:2] == [big, asked]
        and "the sources do not agree" in got[0].why
        and "money" in " ".join(got[0].why)
    )
    assert sum(len(g.questions) for g in got) == 4  # nothing is left out
    soon = triage.points(a, q(a, "end"), date(2026, 12, 1))
    far = triage.points(a, q(a, "end"), date(2025, 1, 1))
    assert soon[0] > far[0] and any("days away" in w for w in soon[1])


def test_one_fact_on_several_pages_is_one_group(analyse: Callable[..., Analysis]) -> None:
    a = analyse({"pages/x.md": PAGE, "pages/index.md": INDEX + "[x](x.md)\n"})
    got = triage.groups(
        a,
        [
            q(a, "value"),
            q(a, "value", page="pages/x.md"),
            q(a, "count:episode"),
            q(a, "role"),
            q(a, "", line=3),
            q(a, "", line=4),
        ],
    )
    assert got[0].title.startswith("Otter Cup Film: contract value") and "on 2 pages" in got[0].why and len(got[0].questions) == 2
    assert any(g.title.endswith("statements without a source") for g in got)


def test_mail_helper_is_used() -> None:
    assert "Subject" in mail("a", "b", "c", "d", "e")
