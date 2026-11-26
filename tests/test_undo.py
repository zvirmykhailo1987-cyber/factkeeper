# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What is written is what was shown, reads as what was proposed, and can be taken back without touching anything else."""

from __future__ import annotations

import contextlib
import io
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import ANNA, BOSS, CONTRACT, INDEX, PAGE, TOML, Clock, swap

from factkeeper import cli, documents, propose, values, workspace
from factkeeper.check import Analysis
from factkeeper.service import Desk, NotAllowed, User
from factkeeper.store import Store, StoreError, _unpatch, sha

Make = Callable[..., Path]
DeskMake = Callable[..., Desk]
DEAL = "pages/deals/otter.md"
C = "sources/contracts/HS-2026-01.md"


def one(d: Desk, attr: str, user: User = BOSS) -> Any:
    return next(f for f in d.findings(user) if f.attr == attr)


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    try:
        return cli.run(list(argv), out), out.getvalue()
    except SystemExit as exc:
        return int(exc.code or 0), out.getvalue()


# ── H11: the bytes and what they read as ──

MONEY = [
    "50,000 EUR", "EUR 50,000", "€50K", "€50k", "50 TEUR", "50 kEUR", "50k euros", "€ 50.000,-", "EUR 50'000.00", "€0.05m", "50,000.00 euros", "fifty thousand euros", "EUR **50,000**", "**EUR** 50,000", "EUR 50.000,00", "50 000 EUR",
    "EUR 50,000 (fifty thousand euros)", "€50,000 (in words: fifty thousand)",
]  # fmt: skip


@pytest.mark.parametrize("text", MONEY)
def test_money_is_written_right_or_not_at_all(desk: DeskMake, text: str) -> None:
    d = desk({DEAL: swap("€48,000", text)})
    fs = [f for f in d.findings(BOSS) if f.attr == "value"]
    if not fs:
        assert "fifty" in text or text == "€0.05m"  # not read, or rounded so that it is not wrong: nothing is accused
        return
    options, why = d.proposals(fs[0], BOSS)
    if not options:
        assert "by hand" in why
        return
    before = (d.root / DEAL).read_text(encoding="utf-8")
    d.accept(fs[0].key, "fix", BOSS)
    after = (d.root / DEAL).read_text(encoding="utf-8")
    got = [m.value for m in values.find_money(after.split("# Otter Cup Film")[1].replace("*", ""))]
    assert got and got[0].amount == 48_000 and got[0].currency == "EUR", after
    assert not [f for f in d.findings(BOSS) if f.attr == "value"] and "fifty" not in after
    assert before.count("\n") == after.count("\n")


HTML = [
    "50,000 &euro;",
    "&euro;50,000",
    "EUR <b>50,000</b>",
    "<b>EUR</b> 50,000",
    "50,000&nbsp;EUR",
    "50&#46;000 EUR",
    "EUR 50,000&#8203;",
    "EUR 5<i>0</i>,000",
]


@pytest.mark.parametrize("text", HTML)
def test_html_is_written_right_or_not_at_all(desk: DeskMake, text: str) -> None:
    page = f"<html><body><h1>Otter Cup Film</h1><p>Type: deal</p><p>Client: Otter Cup</p><p>The contract is worth {text} in total.</p></body></html>"
    d = desk({DEAL: None, "pages/deals/otter.html": page, "pages/index.md": INDEX.replace("otter.md", "otter.html")})
    for f in [f for f in d.findings(BOSS) if f.attr == "value" and f.cls == "contradicted"]:
        options, why = d.proposals(f, BOSS)
        if not options:
            assert "by hand" in why
            continue
        d.accept(f.key, "fix", BOSS)
        raw = (d.root / "pages/deals/otter.html").read_text(encoding="utf-8")
        doc = documents.parse("pages/deals/otter.html", raw.encode(), "page")
        assert any("48" in s.text and "000" in s.text for s in doc.statements) and raw.count("<") == page.count("<")


DATES = [
    "31.01.2027", "31/01/2027", "Jan 31st, 2027", "31/1/27", "2027/01/31", "January 31st 2027", "31-Jan-2027", "31 JAN 2027", "end of January 2027", "Sunday, 31 January 2027", "2027-01-31", "the 31st of January 2027",
]  # fmt: skip


@pytest.mark.parametrize("text", DATES)
def test_dates_are_written_right_or_not_at_all(desk: DeskMake, text: str) -> None:
    d = desk({DEAL: swap("31.01.2027", text), C: CONTRACT.replace("31 January 2027", "22 June 2028")})
    f = one(d, "end")
    options, why = d.proposals(f, BOSS)
    if not options:
        assert "by hand" in why
        return
    d.accept(f.key, "fix", BOSS)
    doc = d.view(BOSS).docs[DEAL]
    got = values.find_dates(doc.meta["end"], doc.when)
    assert [str(m.value.lo) for m in got] == ["2028-06-22"] and not [f for f in d.findings(BOSS) if f.attr == "end"]


@pytest.mark.parametrize(
    "text, end, want",
    [
        ("01/31/2027", "6 March 2027", "03/06/2027"),
        ("04/03/2027", "6 March 2027", "03/06/2027"),
        ("12/31/2026", "22 June 2028", "06/22/2028"),
    ],
)
def test_month_first_stays_month_first(desk: DeskMake, text: str, end: str, want: str) -> None:
    toml = TOML.replace('domain = "harbour.example"', 'domain = "harbour.example"\nday_first = false')
    d = desk({"factkeeper.toml": toml, DEAL: swap("31.01.2027", text), C: CONTRACT.replace("31 January 2027", end)})
    d.accept(one(d, "end").key, "fix", BOSS)
    assert f"end: {want}" in (d.root / DEAL).read_text(encoding="utf-8")


def test_an_order_of_day_and_month_that_would_be_misread_is_refused(desk: DeskMake) -> None:
    d = desk(
        {DEAL: swap("31.01.2027", "01/31/2027"), C: CONTRACT.replace("31 January 2027", "6 March 2027")}
    )  # day first is the rule here
    options, why = d.proposals(one(d, "end"), BOSS)
    assert (not options and "by hand" in why) or options[0].apply(d.view(BOSS).docs[DEAL].raw).count("06/03/2027") == 1


@pytest.mark.parametrize(
    "text", ["ninety days", "90 calendar days", "three (3) months", "90-day", "12 weeks", "90 days'", "90 (ninety) days"]
)
def test_lengths_are_written_right_or_not_at_all(desk: DeskMake, text: str) -> None:
    d = desk({DEAL: swap("60 days", text)})
    fs = [f for f in d.findings(BOSS) if f.attr == "notice" and f.cls == "contradicted"]
    for f in fs:
        options, why = d.proposals(f, BOSS)
        if not options:
            assert "by hand" in why
            continue
        d.accept(f.key, "fix", BOSS)
        line = next(x for x in (d.root / DEAL).read_text(encoding="utf-8").split("\n") if "Notice" in x)
        assert "60 days" in line or "60-day" in line, line
        assert "ninety" not in line and "(3)" not in line and not [g for g in d.findings(BOSS) if g.attr == "notice"]


def test_what_is_written_is_what_was_shown(desk: DeskMake) -> None:
    d = desk({DEAL: swap("60 days", "90 days")})
    f = one(d, "notice")
    (p,), _ = d.proposals(f, BOSS)
    raw = d.view(BOSS).docs[DEAL].raw
    with pytest.raises(StoreError, match="not the correction that was shown"):
        d.accept(f.key, "fix", BOSS, shown="0" * 64)
    d.accept(f.key, "fix", BOSS, shown=p.digest(raw))
    assert sha((d.root / DEAL).read_bytes()) == p.digest(raw)


def test_a_correction_that_would_not_read_as_its_value_is_refused(
    analyse: Callable[..., Analysis], monkeypatch: pytest.MonkeyPatch
) -> None:
    a = analyse({DEAL: swap("60 days", "90 days")})
    f = next(f for f in a.findings if f.attr == "notice")
    monkeypatch.setattr(propose, "rendered", lambda *x, **k: "6 days")
    options, why = propose.proposals(a, f)
    assert options == [] and "does not read as exactly that value" in why


def test_the_desk_refuses_what_would_leave_the_page_wrong(desk: DeskMake, monkeypatch: pytest.MonkeyPatch) -> None:
    d = desk({DEAL: swap("60 days", "90 days")})
    f = one(d, "notice")
    monkeypatch.setattr(propose, "reads_back", lambda *a: None)
    monkeypatch.setattr(propose, "rendered", lambda *x, **k: "75 days")
    with pytest.raises(StoreError, match="by hand"):
        d.accept(f.key, "fix", BOSS)
    assert "90 days" in (d.root / DEAL).read_text(encoding="utf-8") and d.store.count() == 0


# ── H9: what came back ──


def test_a_mistake_that_comes_back_is_a_finding_again(desk: DeskMake) -> None:
    d = desk({DEAL: swap("60 days", "90 days")})
    f = one(d, "notice")
    d.accept(f.key, "fix", ANNA)
    assert not d.findings(ANNA) and not d.came_back(f.key, ANNA)
    p = d.root / DEAL
    p.write_text(p.read_text(encoding="utf-8").replace("60 days", "90 days"), encoding="utf-8", newline="\n")
    d.refresh()
    assert [x.key for x in d.findings(ANNA)] == [f.key] and d.came_back(f.key, ANNA)
    d.close()
    assert run("check", str(d.root), "--fail-on", "contradicted")[0] == 1
    e = Desk(d.root, now=Clock())
    e.accept(f.key, "fix", ANNA)
    assert "60 days" in p.read_text(encoding="utf-8") and e.store.verify()["ok"] and len(e.store.decisions()) == 1
    e.close()


def test_a_rejected_finding_stays_rejected(desk: DeskMake) -> None:
    d = desk({DEAL: swap("60 days", "90 days")})
    f = one(d, "notice")
    d.reject(f.key, "agreed by phone", ANNA)
    d.refresh()
    assert d.findings(ANNA) == [] and [x.key for x in d.findings(ANNA, "rejected")] == [f.key]
    with pytest.raises(StoreError, match="already decided"):
        d.accept(f.key, "fix", ANNA)


# ── H10: only its own passage ──


def test_revert_touches_only_its_own_passage(desk: DeskMake) -> None:
    d = desk({DEAL: swap("60 days", "90 days")})
    jid = d.accept(one(d, "notice").key, "fix", BOSS)
    p = d.root / DEAL
    text = p.read_text(encoding="utf-8")
    moved = text.replace("Notice period: 60 days.", "Notice: see contract.") + "\n## Badger Trophy Series\n\nThe contract is worth €9,000 in total. Notice period: 60 days. Our contact there is Nina Holt.\n"  # fmt: skip
    p.write_text(moved, encoding="utf-8", newline="\n")
    with pytest.raises(StoreError, match="by hand"):
        d.revert(jid, "x", BOSS)
    assert p.read_text(encoding="utf-8") == moved
    p.write_text(text.replace("updated: 2026-03-01", "updated: 2026-04-01") + "\nMore below.\n", encoding="utf-8", newline="\n")
    d.revert(jid, "x", BOSS)
    assert (
        "90 days" in p.read_text(encoding="utf-8")
        and "2026-04-01" in p.read_text(encoding="utf-8")
        and "More below" in p.read_text(encoding="utf-8")
    )


def test_the_same_words_elsewhere_are_not_the_passage() -> None:
    before = b"# T\n\n| A | 90 days | x |\n| Notice period | 90 days | yes |\n"
    after = before.replace(b"Notice period | 90 days", b"Notice period | 60 days")
    away = after.replace(
        b"| Notice period | 60 days | yes |\n",
        b"| Notice period: see contract |\n\nOther client:\n\n| Notice period | 60 days | yes |\n",
    )
    assert _unpatch(away, before, after) is None
    assert _unpatch(b"Fee: as agreed\n\nSecond deal Fee: 52k\n", b"Fee: 48k\n", b"Fee: 52k\n") is None
    b1 = b"# Otter\n\nOwner: Mia\nNotice 90 days.\n\n# Badger\n\nNotice 60 days.\n"
    a1 = b1.replace(b"90", b"60")
    other = b"# Otter\n\nOwner: Mia\nNo notice clause.\n\n# Lynx\n\nOwner: Jon\nNotice 60 days.\n\n# Badger\n\nNo 60 days.\n"
    assert _unpatch(other, b1, a1) is None
    renamed = a1.replace(b"# Otter", b"# Lynx")
    assert _unpatch(renamed, b1, a1) is None  # the same lines under another heading
    twice = a1 + b"\n# Otter\n\nOwner: Mia\nNotice 60 days.\n\n# Badger\n"
    assert _unpatch(twice, b1, a1) is None
    assert _unpatch(b"New first line\n" + a1 + b"New last line\n", b1, a1) == b"New first line\n" + b1 + b"New last line\n"
    assert _unpatch(a1.replace(b"\n", b"\r\n"), b1, a1) is None


# ── H12: two processes ──


def slow(store: Store, barrier: threading.Barrier) -> None:
    real = store.replace_file

    def replace_file(path: str, data: bytes, kind: str = "accept") -> None:
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()
        real(path, data, kind)

    store.replace_file = replace_file  # type: ignore[method-assign]


def test_two_desks_on_one_page_lose_nothing(make: Make) -> None:
    root = make({DEAL: swap("60 days", "90 days").replace("€48,000", "€50,000")})
    d1, d2 = Desk(root, now=Clock()), Desk(root, now=Clock())
    f1, f2 = one(d1, "notice"), one(d2, "value")
    b = threading.Barrier(2, timeout=1.5)
    slow(d1.store, b)
    slow(d2.store, b)
    got: list[Any] = []

    def go(d: Desk, f: Any) -> None:
        try:
            got.append(d.accept(f.key, "fix", BOSS))
        except StoreError as exc:
            got.append(str(exc))

    ts = [threading.Thread(target=go, args=x) for x in ((d1, f1), (d2, f2))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    text = (root / DEAL).read_text(encoding="utf-8")
    done = {v["finding"]["attr"] for v in d1.store.decisions().values()}
    assert len([x for x in got if isinstance(x, int)]) == 1 == len(done)  # the other one was told that the page changed
    assert ("60 days" in text) == ("notice" in done) and ("48,000" in text) == ("value" in done)
    assert d1.store.verify()["ok"] and [j["state"] for j in d1.store.journal()] == ["done"]
    d1.close()
    d2.close()


def test_one_finding_is_accepted_once(make: Make) -> None:
    root = make({DEAL: swap("60 days", "90 days")})
    ds = [Desk(root, now=Clock()) for _ in range(2)]
    key = one(ds[0], "notice").key
    b = threading.Barrier(2, timeout=1.5)
    got: list[Any] = []

    def go(d: Desk) -> None:
        try:
            got.append(d.accept(key, "fix", BOSS))
        except StoreError as exc:
            got.append(str(exc))

    for d in ds:
        d.view(BOSS)
        slow(d.store, b)
    ts = [threading.Thread(target=go, args=(d,)) for d in ds]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len([x for x in got if isinstance(x, int)]) == 1 and [r.action for r in ds[0].store.audit()] == ["accept"]
    [d.close() for d in ds]


def test_a_write_in_the_air_is_not_taken_for_a_crash(make: Make) -> None:
    root = make({DEAL: swap("60 days", "90 days")})
    d = Desk(root, now=Clock())
    real, seen = d.store.replace_file, []

    def both(path: str, data: bytes, kind: str = "accept") -> None:
        for when in ("before", "after"):
            if when == "after":
                real(path, data, kind)
            s = Store(root)
            seen.append(s.recovered)
            s.close()

    d.store.replace_file = both  # type: ignore[method-assign]
    d.accept(one(d, "notice").key, "fix", BOSS)
    assert (
        seen == [[], []]
        and [j["state"] for j in d.store.journal()] == ["done"]
        and [r.action for r in d.store.audit()] == ["accept"]
    )
    d.close()


CRASH = """
import os, sys
from pathlib import Path
from factkeeper.service import Desk, NotAllowed, User
d = Desk(Path(sys.argv[1]))
f = next(f for f in d.findings(User("a", "confidential")) if f.attr == "notice")
real = d.store.replace_file
def die(path, data, kind="accept"):
    if sys.argv[2] == "after":
        real(path, data, kind)
    os._exit(9)
d.store.replace_file = die
d.accept(f.key, "fix", User("a", "confidential"))
"""


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_crash_in_the_middle_is_finished_or_cancelled(make: Make, when: str) -> None:
    root = make({DEAL: swap("60 days", "90 days")})
    assert subprocess.run([sys.executable, "-c", CRASH, str(root), when], timeout=120).returncode == 9
    s = Store(root)
    assert len(s.recovered) == 1 and s.verify()["ok"]
    assert [j["state"] for j in s.journal()] == ["done" if when == "after" else "aborted"]
    assert ("60 days" in (root / DEAL).read_text(encoding="utf-8")) == (when == "after")
    s.close()


# ── H13: import ──


def test_import_goes_through_the_journal(make: Make, tmp_path: Path) -> None:
    root = make({DEAL: swap("60 days", "90 days")})
    d = Desk(root, now=Clock())
    d.accept(one(d, "notice").key, "fix", BOSS)
    d.close()
    ex = tmp_path / "export" / "deals"
    ex.mkdir(parents=True)
    (ex / "otter.md").write_text(swap("60 days", "90 days"), encoding="utf-8", newline="\n")
    code, text = run("import", str(root), "--pages", str(ex.parent), "--actor", "Mia")
    assert code == 0 and "1 replaced" in text and "take it back" in text
    d = Desk(root, now=Clock())
    row = d.store.audit()[0]
    assert (row.action, row.actor, row.subject) == ("import", "Mia", DEAL) and [f.attr for f in d.findings(BOSS)] == [
        "notice"
    ]  # it came back
    d.revert(int(row.data["journal"]), "too early", BOSS)
    assert "60 days" in (root / DEAL).read_text(encoding="utf-8") and not d.findings(BOSS) and d.store.verify()["ok"]
    d.close()
    assert (
        run("import", str(root), "--pages", str(ex.parent))[0] == 2
        and run("import", str(root), "--pages", str(ex.parent), "--actor", " ")[0] == 3
    )


def test_import_keeps_names_apart_and_survives_hostile_files(make: Make, tmp_path: Path) -> None:
    ex = tmp_path / "export"
    ex.mkdir()
    (ex / "Договір.md").write_text("# Agreement A\n\nfirst", encoding="utf-8")
    (ex / "Рахунок.md").write_text("# Agreement B\n\nsecond", encoding="utf-8")
    (ex / "a b.md").write_text("# One", encoding="utf-8")
    (ex / "a-b.md").write_text("# Two", encoding="utf-8")
    (ex / "con.md").write_text("# Reserved", encoding="utf-8")
    (ex / "a.eml").write_bytes(b"From: a@b.c\n" + b"Content-Type: message/rfc822\n\n" * 3000 + b"hi")
    (ex / "b.eml").write_bytes(b"From: a@b.c\nSubject: x\n\nhi")
    root = make({})
    code, text = run("import", str(root), "--sources", str(ex), "--folder", "contracts", "--actor", "A")
    got = sorted(
        p.read_text(encoding="utf-8").split("\n")[0]
        for p in (root / "sources" / "contracts").glob("*.md")
        if p.name != "HS-2026-01.md"
    )
    assert code == 0 and got == ["# Agreement A", "# Agreement B", "# One", "# Reserved", "# Two"]
    assert any(p.name == "b.eml" for p in (root / "sources").rglob("*")) and "a.eml" in text and "could not be understood" in text
    assert "0 new" in run("import", str(root), "--sources", str(ex), "--folder", "contracts", "--actor", "A")[1]  # the same again
    (root / "sources" / "new.md").write_text("x", encoding="utf-8")
    s = Store(root)
    first = next(r for r in s.audit() if r.action == "import")
    with pytest.raises(StoreError, match="by hand"):
        s.revert(int(first.data["journal"]), "A", "x")  # a new file is never deleted here
    with pytest.raises(StoreError):
        s.bring("../outside.md", b"x", "A", "internal")
    s.close()


# ── C6: one broken file ──


def test_one_hostile_file_does_not_take_the_others_along(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make(
        {
            DEAL: swap("60 days", "90 days"),
            "sources/email/a.eml": b"From: a@b.c\n" + b"Content-Type: message/rfc822\n\n" * 3000 + b"hi",
        }
    )
    d = Desk(root, now=Clock())
    assert (
        one(d, "notice")
        and [p for p, _ in d.view(BOSS).unreadable if p != "factkeeper.toml"] == ["sources/email/a.eml"]
        and d.view(ANNA).unreadable == []
    )
    d.close()
    real = documents.read_markdown

    def broken(doc: documents.Doc) -> None:
        if "crm" not in doc.path and "note" in doc.path:
            raise MemoryError("boom")
        real(doc)

    monkeypatch.setattr(documents, "read_markdown", broken)
    root = make({"sources/notes/note.md": "# x\n"})
    a = workspace.analyse(root)
    assert [p for p, _ in a.unreadable if p != "factkeeper.toml"] == ["sources/notes/note.md"] and DEAL in a.docs
    monkeypatch.setattr(documents, "read_markdown", real)
    from factkeeper import extract

    claims = extract.Reader.claims

    def reader_breaks(self: extract.Reader) -> list[extract.Claim]:
        if "note" in self.doc.path:
            raise RecursionError("deep")
        return claims(self)

    monkeypatch.setattr(extract.Reader, "claims", reader_breaks)
    a = workspace.analyse(make({"sources/notes/note.md": "# x\n", DEAL: swap("60 days", "90 days")}))
    assert [p for p, _ in a.unreadable if p != "factkeeper.toml"] == ["sources/notes/note.md"] and any(
        f.attr == "notice" for f in a.findings
    )


# ── M2, M3: the log ──


def test_the_log_cannot_be_replaced_row_by_row(desk: DeskMake) -> None:
    s = desk().store
    s.log("Anna", "accept", "k1", {"title": "A", "access": "internal"})
    row = s.con.execute("SELECT * FROM audit WHERE seq=1").fetchone()
    for sql, args in (
        ("INSERT OR REPLACE INTO audit VALUES (?,?,?,?,?,?,?,?)", (*row[:2], "Eve", *row[3:])), ("REPLACE INTO audit VALUES (?,?,?,?,?,?,?,?)", (*row[:2], "Eve", *row[3:])),
        ("INSERT INTO audit VALUES (?,?,?,?,?,?,?,?)", (7, *row[1:])), ("UPDATE audit SET actor='Eve'", ()), ("DELETE FROM audit", ()),
    ):  # fmt: skip
        with pytest.raises(sqlite3.Error):
            s.con.execute(sql, args)


def test_fields_of_a_row_cannot_flow_into_each_other() -> None:
    from factkeeper.store import GENESIS, _digest

    assert _digest(GENESIS, 1, "t", "x\x1fy", "accept", "k", "{}") != _digest(GENESIS, 1, "t", "x", "y\x1faccept", "k", "{}")
    assert _digest(GENESIS, 1, "t", 'a","b', "c", "k", "{}") != _digest(GENESIS, 1, "t", "a", 'b","c', "k", "{}")


@pytest.mark.parametrize(
    "sql, why",
    [
        ("UPDATE journal SET before=x'4f574e4544'", "change 1"), ("UPDATE journal SET after=x'00'", "change 1"), ("UPDATE journal SET path='pages/index.md'", "change 1"), ("DELETE FROM journal", "missing"),
        ("UPDATE decision SET actor='Eve'", "decisions"), ("UPDATE decision SET status='rejected'", "decisions"), ("DELETE FROM decision", "decisions"), ("UPDATE minutes SET by_hand=400", "minutes"), ("DELETE FROM minutes", "minutes"),
        ("INSERT INTO minutes (at,actor,key,by_hand,spent) VALUES ('t','Eve','k',90,1)", "minutes"), ("UPDATE decision SET access='public'", "decisions"),
    ],
)  # fmt: skip
def test_decisions_writes_and_minutes_are_those_of_the_log(desk: DeskMake, sql: str, why: str) -> None:
    d = desk({DEAL: swap("60 days", "90 days")})
    f = one(d, "notice")
    jid = d.accept(f.key, "fix", BOSS)
    d.log_minutes(f.key, 10, 2, BOSS)
    assert d.store.verify()["ok"]
    d.store.con.execute(sql)
    v = d.store.verify()
    assert not v["ok"] and why in v["why"]
    before = (d.root / DEAL).read_bytes()
    with pytest.raises((StoreError, NotAllowed)):
        d.revert(jid, "x", BOSS)
    assert (d.root / DEAL).read_bytes() == before  # nothing is written from a record that does not match


def test_nobody_decides_without_a_name(desk: DeskMake) -> None:
    d = desk({DEAL: swap("60 days", "90 days")})
    f = one(d, "notice")
    for name in ("", "   "):
        who = User(name, "confidential")
        for act in (lambda: d.accept(f.key, "fix", who), lambda: d.reject(f.key, "why", who), lambda: d.add_file("source", "a.md", b"x", who), lambda: d.log_minutes(f.key, 1, 1, who), lambda: d.reopen(f.key, who)):  # fmt: skip
            with pytest.raises(StoreError, match="who decides"):
                act()
        with pytest.raises(StoreError, match="who decides"):
            d.store.log(name, "x", "y")
    assert d.store.count() == 0
    assert run("accept", str(d.root), f.key, "--actor", " ")[0] == 3


# ── M4, M5, M10 ──


def test_a_class_that_is_none_is_refused(make: Make) -> None:
    root = str(make({DEAL: swap("60 days", "90 days")}))
    for opt in ("--fail-on", "--class"):
        assert (
            run("check", root, opt, "contradictd")[0] == 2
            and run("check", root, opt, "contradicted,x")[0] == 2
            and run("check", root, opt, "")[0] == 2
        )
    assert run("check", root, "--fail-on", "contradicted, stale")[0] == 1


def test_folders_that_lead_out_are_not_followed(make: Make, tmp_path: Path) -> None:
    out = tmp_path / "outside"
    out.mkdir()
    (out / "private.md").write_text("# Private\n\nOtter Cup Film OUTSIDE total is EUR 1.\n", encoding="utf-8")
    root = make({})
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "sources" / "link"), str(out)], capture_output=True, check=True)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "pages" / "deep"), str(out)], capture_output=True, check=True)
    else:
        (root / "sources" / "link").symlink_to(out, target_is_directory=True)
        (root / "pages" / "deep").symlink_to(out, target_is_directory=True)
    (root / "sources" / "real").mkdir()
    assert not [p for p in workspace.analyse(root).docs if "private" in p]
    code, _ = run("import", str(root), "--sources", str(root), "--actor", "A")
    assert code == 0 and not [p for p in (root / "sources").rglob("private.md") if "link" not in p.parts]


def test_many_pages_do_not_hide_the_sources(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workspace, "MAX_FILES", 6)
    root = make({DEAL: swap("60 days", "90 days"), **{f"pages/x/n{i:02}.md": f"# N{i}\n" for i in range(9)}})
    found, left = workspace.files(root)
    assert sum(r == "source" for _, r in found) == 5 and sum(r == "page" for _, r in found) == 6 and "more pages" in left[0]
    a = workspace.analyse(root, clearance="internal")
    assert a.unreadable == [("", left[0])] and "not read" in run("check", str(root))[1]


def test_base_page() -> None:
    assert "60 days" in PAGE
