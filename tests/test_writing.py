# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Decisions, writes, crashes, reverts, the log, the report: what people rely on after they press Accept."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from conftest import ANNA, BASE, BOSS, CONTRACT, INDEX, PAGE, READER, ROOT, mail, swap

from factkeeper import report, service, store
from factkeeper.service import Desk, NotAllowed
from factkeeper.store import Store, StoreError, sha

Make = Callable[..., Desk]
DEAL = "pages/deals/otter.md"
WRONG = {DEAL: swap("€48,000", "€49,000")}
SECRET = mail(
    "Mia Stone <mia@harbour.example>",
    "Jon Weiss <jon@harbour.example>",
    "Otter Cup Film CANARY-7",
    "Mon, 04 May 2026 09:00:00 +0100",
    "Agreed: the Otter Cup Film fee goes from €48k to €50k. CANARY-8",
    "X-Access: confidential\n",
)


def first(d: Desk, user: service.User = ANNA) -> Any:
    return d.findings(user)[0]


# ── accept, reject, revert ──


def test_accept_writes_exactly_the_correction_and_the_finding_is_gone(desk: Make) -> None:
    d = desk(WRONG)
    f = first(d)
    jid = d.accept(f.key, "fix", ANNA)
    assert (d.root / DEAL).read_text(encoding="utf-8") == PAGE and d.findings(ANNA) == []
    row = d.store.audit()[0]
    assert (row.action, row.actor, row.data["page"], row.data["before"], row.data["after"]) == (
        "accept",
        "Anna",
        DEAL,
        sha(WRONG[DEAL].encode()),
        sha(PAGE.encode()),
    )
    assert row.data["sources"] == ["sources/contracts/HS-2026-01.md:5"] and row.data["journal"] == jid
    with pytest.raises((StoreError, NotAllowed)):
        d.accept(f.key, "fix", ANNA)


def test_accept_is_refused_when_the_page_changed_meanwhile(desk: Make) -> None:
    d = desk(WRONG)
    f = first(d)
    seen = d.file_sha(DEAL)
    (d.root / DEAL).write_text(WRONG[DEAL] + "\nAn edit.\n", encoding="utf-8", newline="\n")
    with pytest.raises(StoreError, match="changed on disk"):
        d.accept(f.key, "fix", ANNA, seen)
    d.refresh()
    with pytest.raises(StoreError, match="changed since"):
        d.accept(f.key, "fix", ANNA, seen)
    assert d.store.count() == 0 and "49,000" in (d.root / DEAL).read_text(encoding="utf-8")
    d.accept(f.key, "fix", ANNA, d.file_sha(DEAL))
    assert "An edit." in (d.root / DEAL).read_text(encoding="utf-8")


def test_reject_needs_a_reason_and_lasts_until_the_facts_change(desk: Make) -> None:
    d = desk(WRONG)
    f = first(d)
    with pytest.raises(StoreError, match="Say why"):
        d.reject(f.key, "   ", ANNA)
    d.reject(f.key, "the client told me on the phone", ANNA)
    assert d.findings(ANNA) == [] and [x.key for x in d.findings(ANNA, "rejected")] == [f.key]
    d.refresh()
    assert d.findings(ANNA) == []
    (d.root / "sources/contracts/HS-2026-01.md").write_text(CONTRACT.replace("48,000", "47,000"), encoding="utf-8")
    d.refresh()
    assert len(d.findings(ANNA)) == 1 and d.findings(ANNA)[0].key != f.key  # new facts, new question
    d.reopen(f.key, ANNA)
    with pytest.raises((StoreError, NotAllowed)):
        d.reopen(f.key, ANNA)


def test_revert_restores_the_bytes_and_opens_the_finding_again(desk: Make) -> None:
    d = desk(WRONG)
    f = first(d)
    jid = d.accept(f.key, "fix", ANNA)
    d.revert(jid, "wrong deal", ANNA)
    assert (d.root / DEAL).read_bytes() == WRONG[DEAL].encode() and [x.key for x in d.findings(ANNA)] == [f.key]
    assert [r.action for r in d.store.audit()] == ["revert", "accept"] and d.store.audit()[0].data["reason"] == "wrong deal"
    with pytest.raises(StoreError, match="already reverted"):
        d.revert(jid, "again", ANNA)
    with pytest.raises(NotAllowed):
        d.revert(99, "x", ANNA)
    with pytest.raises(StoreError, match="no such change"):
        d.store.revert(jid + 1, "x", "y")  # the revert itself is not an acceptance
    d.accept(f.key, "fix", ANNA)
    assert d.findings(ANNA) == []


def test_revert_after_other_edits_restores_only_the_passage(desk: Make) -> None:
    d = desk(WRONG)
    jid = d.accept(first(d).key, "fix", ANNA)
    p = d.root / DEAL
    p.write_text(p.read_text(encoding="utf-8") + "\nA later note.\n", encoding="utf-8", newline="\n")
    d.revert(jid, "x", ANNA)
    assert p.read_text(encoding="utf-8") == WRONG[DEAL] + "\nA later note.\n"


def test_revert_refuses_when_the_passage_itself_was_edited(desk: Make) -> None:
    d = desk(WRONG)
    jid = d.accept(first(d).key, "fix", ANNA)
    p = d.root / DEAL
    p.write_text(p.read_text(encoding="utf-8").replace("€48,000 in total", "€50,000 in total"), encoding="utf-8", newline="\n")
    with pytest.raises(StoreError, match="by hand"):
        d.revert(jid, "x", ANNA)
    assert "€50,000" in p.read_text(encoding="utf-8")


def test_every_byte_outside_the_correction_survives(desk: Make) -> None:
    for raw in (
        WRONG[DEAL].replace("\n", "\r\n").encode(),
        b"\xef\xbb\xbf" + WRONG[DEAL].encode(),
        (WRONG[DEAL].replace("€", "EUR ") + "\nThe caf\xe9 is closed.\n").encode("cp1252"),
    ):
        d = desk({DEAL: raw})
        f = next(x for x in d.findings(ANNA) if x.cls == "contradicted")
        d.accept(f.key, "fix", ANNA)
        got = (d.root / DEAL).read_bytes()
        assert got == raw.replace(b"49,000", b"48,000")


def test_encoding_that_cannot_hold_the_new_text() -> None:
    assert service.encode_like(b"abc", "é€") == "é€".encode()
    assert service.encode_like(b"caf\xe9", "café €") == b"caf\xe9 \x80"
    with pytest.raises(StoreError):
        service.encode_like(b"caf\xe9", "café Ж")


# ── who may do what ──


def test_a_reader_decides_nothing(desk: Make) -> None:
    d = desk(WRONG)
    f = first(d)
    for call in (
        lambda: d.accept(f.key, "fix", READER),
        lambda: d.reject(f.key, "x", READER),
        lambda: d.reopen(f.key, READER),
        lambda: d.revert(1, "x", READER),
        lambda: d.log_minutes(f.key, 1, 1, READER),
        lambda: d.add_file("source", "a.md", b"x", READER),
    ):
        with pytest.raises(NotAllowed):
            call()
    assert d.store.count() == 0


def test_confidential_is_invisible_without_clearance(desk: Make) -> None:
    d = desk({"sources/email/s.eml": SECRET, "pages/secret/plan.md": "---\ntype: guide\n---\n# Plan CANARY-9\n"})
    assert d.findings(ANNA) == [] and len([f for f in d.findings(BOSS) if f.cls == "stale"]) == 1
    f = next(f for f in d.findings(BOSS) if f.cls == "stale")
    for call in (
        lambda: d.finding(f.key, ANNA),
        lambda: d.accept(f.key, "fix", ANNA),
        lambda: d.reject(f.key, "x", ANNA),
        lambda: d.doc("pages/secret/plan.md", ANNA),
        lambda: d.doc("sources/email/s.eml", ANNA),
    ):
        with pytest.raises(NotAllowed):
            call()
    with pytest.raises(StoreError, match="confidential source"):
        d.accept(f.key, "fix", BOSS)
    assert {x.path for x in d.docs(BOSS, "page")} - {x.path for x in d.docs(ANNA, "page")} == {"pages/secret/plan.md"}
    # an older open value is not passed off as the current one
    assert (
        d.fact("Otter Cup Film", "value", ANNA)["facts"] == []
        and d.fact("Otter Cup Film", "value", BOSS)["facts"][0]["value"] == "€50,000"
    )


# ── adding files ──


def test_added_source_is_checked_and_named_safely(desk: Make) -> None:
    d = desk()
    text = "Date: 2026-06-01\n\nAgreed: the Otter Cup Film fee goes from €48k to €50k.\n"
    assert d.add_file("source", "..\\..\\evil/../2026-06-01 call.md", text.encode(), ANNA) == "sources/added/2026-06-01 call.md"
    assert [f.cls for f in d.findings(ANNA)] == ["stale"] and d.store.audit()[0].action == "add"
    assert (
        d.add_file(
            "source",
            "m.eml",
            mail("a <a@x.example>", "b <b@x.example>", "s", "Mon, 04 May 2026 09:00:00 +0100", "x").encode(),
            ANNA,
        )
        == "sources/email/added-m.eml"
    )
    assert not list(d.root.parent.glob("evil*"))


@pytest.mark.parametrize(
    ("role", "name", "data", "why"),
    [
        ("source", "a.exe", b"x", "Only"), ("source", "", b"x", "Only"), ("source", "...", b"x", "Only"), ("page", "a.eml", b"x", "Only"), ("source", "a.md", b"   ", "empty"), ("source", "a.md", b"a\x00b", "cannot be read"),
        ("source", "a.md", b"x" * (service.MAX_UPLOAD + 1), "larger"), ("root", "a.md", b"x", "as a page or as a source"), ("page", "s.md", b"---\naccess: confidential\n---\nx", "confidential"), ("source", ".md", b"x", "Only"),
    ],
)  # fmt: skip
def test_files_that_are_refused(desk: Make, role: str, name: str, data: bytes, why: str) -> None:
    d = desk()
    before = sorted(p for p in d.root.rglob("*") if p.is_file() and ".factkeeper" not in p.parts)
    with pytest.raises(StoreError, match=why):
        d.add_file(role, name, data, ANNA)
    assert sorted(p for p in d.root.rglob("*") if p.is_file() and ".factkeeper" not in p.parts) == before


def test_number_of_added_files_is_limited(desk: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    d = desk()
    monkeypatch.setattr(service, "MAX_ADDED", 1)
    d.add_file("source", "a.md", b"hello", ANNA)
    with pytest.raises(StoreError, match="Too many"):
        d.add_file("source", "b.md", b"hello", ANNA)
    with pytest.raises(StoreError):
        d.add_file("source", "a.md", b"hello", ANNA)


# ── the store: only pages, atomic, append-only, crash-safe ──


def test_only_files_under_pages_can_be_written(desk: Make) -> None:
    d = desk()
    for path in ("sources/contracts/HS-2026-01.md", "factkeeper.toml", "pages/../factkeeper.toml", "../x.md"):
        with pytest.raises((StoreError, OSError)):
            d.store.accept("k", "a", path, sha((d.root / "factkeeper.toml").read_bytes()), b"x", {}, "p", "l", [])
    assert (d.root / "factkeeper.toml").read_text(encoding="utf-8") == BASE["factkeeper.toml"]


def test_audit_refuses_update_and_delete_and_notices_tampering(desk: Make) -> None:
    d = desk(WRONG)
    for i in range(4):
        d.store.log("Anna", "note", f"s{i}", {"i": i})
    con = d.store.con
    for sql in ("UPDATE audit SET actor='x' WHERE seq=2", "DELETE FROM audit WHERE seq=2"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute(sql)
    assert d.store.verify()["ok"]
    head = d.store.verify()["head"]
    con.executescript("DROP TRIGGER audit_no_update; DROP TRIGGER audit_no_delete;")
    con.execute("UPDATE audit SET data='{\"i\": 99}' WHERE seq=2")
    assert d.store.verify()["bad_row"] == 2 and not d.store.verify()["ok"]
    con.execute("UPDATE audit SET data='{\"i\": 1}' WHERE seq=2")
    assert d.store.verify()["ok"]
    con.execute("DELETE FROM audit WHERE seq=2")
    assert not d.store.verify()["ok"]
    con.execute("DELETE FROM audit WHERE seq>1")
    assert d.store.verify()["ok"] and not d.store.verify(head)["ok"]  # a log cut short needs the head from a report


def test_audit_chain_starts_at_genesis_and_links(desk: Make) -> None:
    d = desk()
    d.store.log("A", "x", "1")
    d.store.log("B", "y", "2")
    b, a = d.store.audit()
    assert a.prev == store.GENESIS and b.prev == a.hash and (a.seq, b.seq) == (1, 2)
    assert d.store.audit(1, 1)[0].seq == 1


CRASH = """
import os, sys
sys.path.insert(0, sys.argv[2])
from pathlib import Path
from factkeeper import store, service
d = service.Desk(Path(sys.argv[1]))
u = service.User("Anna")
f = d.findings(u)[0]
when = sys.argv[3]
real = d.store.replace_file
def write(path, data):
    if when == "before":
        os._exit(9)
    real(path, data)
    os._exit(9)
d.store.replace_file = write
d.accept(f.key, "fix", u)
"""


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_crash_around_the_write_is_finished_or_cancelled(desk: Make, when: str) -> None:
    d = desk(WRONG, name="crash")
    d.close()
    r = subprocess.run(
        [sys.executable, "-c", CRASH, str(d.root), str(ROOT / "src"), when],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    assert r.returncode == 9, r.stderr
    again = Desk(d.root)
    text = (d.root / DEAL).read_text(encoding="utf-8")
    if when == "before":
        assert again.store.recovered == [f"{DEAL}: aborted"] and text == WRONG[DEAL] and len(again.findings(ANNA)) == 1
        assert again.store.audit()[0].action == "recover" and again.store.decisions() == {}
    else:
        assert again.store.recovered == [f"{DEAL}: confirmed"] and text == PAGE and again.findings(ANNA) == []
        assert again.store.audit()[0].data["note"] == "confirmed after an interrupted write" and len(again.store.decisions()) == 1
        again.revert(again.store.journal()[0]["id"], "x", ANNA)
        assert (d.root / DEAL).read_text(encoding="utf-8") == WRONG[DEAL]
    assert again.store.verify()["ok"] and Store(d.root).recovered == []
    again.close()


def test_a_crash_followed_by_a_foreign_edit_is_a_conflict(desk: Make) -> None:
    d = desk(WRONG, name="conflict")
    with d.store.tx() as con:
        d.store._intent(
            con,
            "Anna",
            "k",
            DEAL,
            WRONG[DEAL].encode(),
            PAGE.encode(),
            {"kind": "accept", "finding": {}, "proposal": "fix", "label": "x", "quotes": []},
        )
    (d.root / DEAL).write_text("something else", encoding="utf-8")
    d.store.close()
    s = Store(d.root)
    assert (
        s.recovered == [f"{DEAL}: conflict"]
        and s.journal()[0]["state"] == "conflict"
        and (d.root / DEAL).read_text(encoding="utf-8") == "something else"
    )
    s.close()


def test_a_failed_write_leaves_no_temporary_file(desk: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    d = desk(WRONG)

    def boom(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        d.accept(first(d).key, "fix", ANNA)
    monkeypatch.undo()
    assert not list((d.root / "pages").rglob(".fk-*")) and (d.root / DEAL).read_text(encoding="utf-8") == WRONG[DEAL]
    assert d.store.recover() == [f"{DEAL}: aborted"]


def test_a_transaction_that_fails_is_rolled_back(desk: Make) -> None:
    d = desk()
    with pytest.raises(ZeroDivisionError), d.store.tx() as con:
        d.store._log(con, "A", "x", "1", {})
        raise ZeroDivisionError
    assert d.store.count() == 0


# ── report ──


def test_report_is_empty_when_nothing_happened(desk: Make) -> None:
    r = report.weekly(desk())
    md = report.markdown(r)
    assert (
        "Nothing was decided this week." in md
        and "Nothing is open." in md
        and "no time saved is claimed" in md
        and r["time"]["logged"] == 0
    )


def test_report_says_what_was_done_and_counts_only_logged_minutes(desk: Make) -> None:
    d = desk({DEAL: swap("€48,000", "€49,000").replace("60 days", "90 days")})
    a, b = d.findings(ANNA)
    d.accept(a.key, "fix", ANNA)
    d.reject(b.key, "agreed on the phone", ANNA)
    d.log_minutes(a.key, 12, 2.5, ANNA)
    d.log_minutes(a.key, 8, 1, ANNA)
    r = report.weekly(d)
    assert [x["status"] for x in r["done"]] == ["accepted", "rejected"] and r["time"] == {
        "logged": 2,
        "saved": 16.5,
        "by_hand": 20.0,
        "spent": 3.5,
    }
    assert "16.5 minutes saved, from 2 entries people logged themselves (20 by hand, 3.5 with the tool)" in report.markdown(r)
    d.revert(d.store.journal()[0]["id"], "oops", ANNA)
    assert report.weekly(d)["reverted"][0]["title"] == "oops"
    for bad in ((-1, 1), (1, 481), (float("nan"), 1)):
        with pytest.raises(StoreError):
            d.log_minutes(a.key, bad[0], bad[1], ANNA)


def test_report_covers_one_week(desk: Make) -> None:
    d = desk(WRONG)
    d.accept(first(d).key, "fix", ANNA)
    d.store.log("Anna", "add", "sources/crm/deals.csv", {"access": "internal"})
    day = d.clock().date()
    assert (
        len(report.weekly(d, week_end=day + timedelta(6))["done"]) == 1
        and report.weekly(d, week_end=day + timedelta(7))["done"] == []
    )
    assert report.weekly(d)["added"] == ["sources/crm/deals.csv"]


def test_report_never_holds_anything_confidential(desk: Make) -> None:
    d = desk(
        {
            "sources/email/s.eml": SECRET,
            "pages/secret/plan.md": "---\ntype: guide\n---\n# Plan CANARY-9\n\nThe contract value of the Otter Cup Film is €7,777 in total.\n",
        }
    )
    f = next(x for x in d.findings(BOSS) if x.cls == "stale")
    d.reject(f.key, "CANARY-10", BOSS)
    other = next(x for x in d.findings(BOSS) if x.page == "pages/secret/plan.md")
    jid = d.accept(other.key, d.proposals(other, BOSS)[0][0].id, BOSS)
    d.log_minutes(other.key, 50, 1, BOSS)
    d.revert(jid, "CANARY-11", BOSS)
    for audience in ("internal", "public"):
        text = report.markdown(report.weekly(d, audience)) + json.dumps(report.weekly(d, audience))
        assert "CANARY" not in text and "secret" not in text and "50,000" not in text and "7,777" not in text
    with pytest.raises(ValueError, match="public"):
        report.weekly(d, "confidential")


def test_report_lists_dates_ahead_from_sources_only(desk: Make) -> None:
    d = desk(
        {
            "sources/contracts/HS-2026-01.md": CONTRACT.replace("31 January 2027", "30 November 2026"),
            DEAL: swap("31.01.2027", "30.11.2026"),
        }
    )
    assert report.weekly(d)["due"] == [
        {"date": "2026-11-30", "what": "end date", "entity": "Otter Cup Film", "source": "sources/contracts/HS-2026-01.md:5"}
    ]
    secret = desk(
        {
            "sources/secret/HS-2026-01.md": CONTRACT.replace("31 January 2027", "30 November 2026"),
            "sources/contracts/HS-2026-01.md": None,
            DEAL: swap("31.01.2027", "30.11.2026"),
        }
    )
    assert report.weekly(secret)["due"] == []
    ended = desk(
        {
            "sources/contracts/HS-2026-01.md": CONTRACT.replace("31 January 2027", "30 November 2026"),
            DEAL: swap("31.01.2027", "30.11.2026"),
            "sources/meetings/2026-09-01.md": "Date: 2026-09-01\n\nOtter Cup terminated the Otter Cup Film.\n",
        }
    )
    assert report.weekly(ended)["due"] == []
    assert report.weekly(desk())["due"] == []  # more than 45 days away


def test_report_text_cannot_become_markup(desk: Make) -> None:
    d = desk(
        {DEAL: swap("# Otter Cup Film", "# Otter Cup Film"), "pages/x.md": "# [click](http://evil.example) <img src=x> `a`\n"}
    )
    md = report.markdown(report.weekly(d))
    assert "](http" not in md and "\\<img" in md and " <img" not in md


def test_summary_counts_only_what_the_person_may_read(desk: Make) -> None:
    d = desk(
        {
            "pages/secret/plan.md": "---\ntype: guide\n---\n# Plan\n\nThe contract value of the Otter Cup Film is €7,777 in total.\n",
            "pages/index.md": INDEX,
        }
    )
    a, b = d.summary(ANNA), d.summary(BOSS)
    assert (
        b["pages"] == a["pages"] + 1
        and b["claims"] == a["claims"] + 1
        and b["open"] > a["open"]
        and a["supported"] == a["claims"]
    )


def test_fact_gives_value_source_and_history(desk: Make) -> None:
    d = desk({"sources/meetings/2026-06-01.md": "Date: 2026-06-01\n\nAgreed: the Otter Cup Film fee goes from €48k to €50k.\n"})
    (f,) = d.fact("Otter Cup Film", "value", ANNA)["facts"]
    assert (
        f["value"] == "€50,000"
        and f["as_of"] == "2026-06-01"
        and f["source"]["line"] == 3
        and f["before"][0]["value"].startswith("€48,000")
    )
    assert d.fact("Otter Cup", "owner", ANNA)["facts"][0]["value"] == "Mia Stone" and "note" in d.fact("Nobody", "value", ANNA)


def test_the_store_refuses_a_second_accept_of_the_same_finding(desk: Make) -> None:
    s = desk().store
    page = s.root / DEAL
    args = ({"title": "t"}, "p", "Write it", ["sources/x.md:1"])
    s.accept("k", "Anna", DEAL, sha(page.read_bytes()), page.read_bytes() + b"one\n", *args)
    with pytest.raises(StoreError, match="already decided"):
        s.accept("k", "Anna", DEAL, sha(page.read_bytes()), page.read_bytes() + b"two\n", *args)
    assert page.read_bytes().endswith(b"one\n") and s.verify()["rows"] == 1
