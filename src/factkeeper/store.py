# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What people decided, every write to a page, and a log nobody can quietly rewrite.

State lives in ``.factkeeper/state.sqlite`` inside the workspace. The audit table is append-only (triggers refuse
updates, deletes and replacements) and each row carries the hash of the row before it and of what it says about
decisions, writes and minutes, so an edit made around the triggers shows. A page is written in three steps: the intent
is recorded, the file is replaced atomically, the write is confirmed. One process writes at a time. After a crash in
between, opening the store looks at the file and finishes or cancels the write. Somebody who may rewrite the whole
database can rewrite the whole log: keep a printed hash elsewhere (``log --expect``).
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
  seq INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL,
  data TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_in_order BEFORE INSERT ON audit
  WHEN NEW.seq IS NOT (SELECT COALESCE(MAX(seq), 0) + 1 FROM audit) BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TABLE IF NOT EXISTS decision (
  key TEXT PRIMARY KEY, status TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, finding TEXT NOT NULL,
  proposal TEXT NOT NULL, journal INTEGER, access TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS journal (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, key TEXT NOT NULL, path TEXT NOT NULL, before BLOB NOT NULL, after BLOB NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('pending','done','aborted','reverted','conflict')), data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS minutes (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, key TEXT NOT NULL, by_hand REAL NOT NULL, spent REAL NOT NULL);
"""
GENESIS = "0" * 64


class StoreError(RuntimeError):
    """The write was refused; the message says why, in words for the person who asked."""


class Busy(StoreError):
    """Another process holds the write lock."""


@dataclass(frozen=True)
class AuditRow:
    seq: int
    at: str
    actor: str
    action: str
    subject: str
    data: dict[str, Any]
    prev: str
    hash: str


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(prev: str, seq: int, at: str, actor: str, action: str, subject: str, data: str) -> str:
    return sha(json.dumps([prev, seq, at, actor, action, subject, data], ensure_ascii=False).encode("utf-8", "surrogatepass"))


def _content(*parts: Any) -> str:
    return sha(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode("utf-8", "surrogatepass"))


class Store:
    def __init__(self, root: Path, db: Path | None = None, now: Any = None) -> None:
        self.root = root
        self.path = db or root / ".factkeeper" / "state.sqlite"
        self.memory = str(self.path) == ":memory:"
        if not self.memory:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.now = now or (lambda: datetime.now(UTC))
        self.lock = threading.RLock()
        self._held = False
        self.con = sqlite3.connect(
            ":memory:" if self.memory else self.path, check_same_thread=False, isolation_level=None, timeout=10
        )
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=FULL")
        self.con.executescript(SCHEMA)
        self.recovered: list[str] = []
        with contextlib.suppress(Busy), self.writing(0):  # another process that is writing right now is not a crash
            self.recovered = self.recover()

    def close(self) -> None:
        with self.lock:
            self.con.close()

    @contextlib.contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            self.con.execute("BEGIN IMMEDIATE")
            try:
                yield self.con
            except BaseException:
                self.con.execute("ROLLBACK")
                raise
            self.con.execute("COMMIT")

    @contextlib.contextmanager
    def writing(self, timeout: float = 20) -> Iterator[None]:
        """One writer at a time over all processes; the lock goes away with the process."""
        with self.lock:
            if self.memory or self._held:
                yield
                return
            con = sqlite3.connect(self.path.with_name("write.lock"), isolation_level=None, timeout=timeout)
            try:
                try:
                    con.execute("BEGIN EXCLUSIVE")
                except sqlite3.OperationalError as exc:
                    raise Busy("Somebody else is writing to this workspace. Try again.") from exc
                self._held = True
                try:
                    yield
                finally:
                    self._held = False
                    con.execute("ROLLBACK")
            finally:
                con.close()

    def stamp(self) -> str:
        return str(self.now().isoformat(timespec="seconds"))

    # ── audit ──
    def _log(self, con: sqlite3.Connection, actor: str, action: str, subject: str, data: dict[str, Any]) -> None:
        if not actor.strip():
            raise StoreError("Say who decides: the name is kept in the log.")
        row = con.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        seq, prev = (row[0] + 1, row[1]) if row else (1, GENESIS)
        at, body = self.stamp(), json.dumps(data, ensure_ascii=False, sort_keys=True)
        con.execute(
            "INSERT INTO audit VALUES (?,?,?,?,?,?,?,?)",
            (seq, at, actor, action, subject, body, prev, _digest(prev, seq, at, actor, action, subject, body)),
        )

    def log(self, actor: str, action: str, subject: str, data: dict[str, Any] | None = None) -> None:
        with self.tx() as con:
            self._log(con, actor, action, subject, data or {})

    def audit(self, limit: int = 200, offset: int = 0) -> list[AuditRow]:
        with self.lock:
            rows = self.con.execute("SELECT * FROM audit ORDER BY seq DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        return [AuditRow(r[0], r[1], r[2], r[3], r[4], json.loads(r[5]), r[6], r[7]) for r in rows]

    def count(self) -> int:
        with self.lock:
            return int(self.con.execute("SELECT COUNT(*) FROM audit").fetchone()[0])

    def verify(self, expect_head: str = "") -> dict[str, Any]:
        """Walk the chain. ``expect_head``: a hash printed in an earlier report must still be in the chain, so a log
        cut short is noticed too."""
        prev, n, seen = GENESIS, 0, not expect_head
        with self.lock:
            rows = self.con.execute("SELECT seq, at, actor, action, subject, data, prev, hash FROM audit ORDER BY seq").fetchall()
        for seq, at, actor, action, subject, data, p, h in rows:
            n += 1
            if seq != n or p != prev or h != _digest(prev, seq, at, actor, action, subject, data):
                return {
                    "ok": False,
                    "rows": len(rows),
                    "bad_row": seq,
                    "head": prev,
                    "why": "a row was changed, removed or inserted",
                }
            prev = h
            seen = seen or h == expect_head
        if not seen:
            return {
                "ok": False,
                "rows": n,
                "bad_row": None,
                "head": prev,
                "why": "the expected hash is not in the log: rows are missing at its end",
            }
        if why := self._tables():
            return {"ok": False, "rows": n, "bad_row": None, "head": prev, "why": why}
        return {"ok": True, "rows": n, "bad_row": None, "head": prev, "why": ""}

    def _tables(self) -> str:
        """Decisions, writes and minutes must be what the log says they were."""
        decided: dict[str, tuple[str, int | None]] = {}
        wrote: dict[int, tuple[str, str, str]] = {}
        minutes: list[str] = []
        with self.lock:
            rows = self.con.execute("SELECT actor, action, subject, data FROM audit ORDER BY seq").fetchall()
            table = self.con.execute("SELECT key,status,actor,reason,finding,proposal,journal,access FROM decision").fetchall()
            writes = self.con.execute("SELECT id, path, before, after, state FROM journal").fetchall()
            mins = self.con.execute("SELECT actor, key, by_hand, spent FROM minutes ORDER BY id").fetchall()
        for actor, action, subject, data in rows:
            d = json.loads(data)
            if "journal" in d and "after" in d:
                wrote[int(d["journal"])] = (d["page"], d["before"], d["after"])
            if action in ("accept", "reject"):
                decided[subject] = (d["decision"], d.get("journal"))
            elif action == "reopen" or (action == "revert" and decided.get(subject, ("", None))[1] == d["of"]):
                decided.pop(subject, None)
            elif action == "minutes":
                minutes.append(_content(actor, subject, float(d["by_hand"]), float(d["spent"])))
        if {r[0]: _content(*r) for r in table} != {k: x[0] for k, x in decided.items()}:
            return "the decisions are not those of the log"
        for jid, path, before, after, state in writes:
            if state in ("done", "reverted") and wrote.get(jid) != (path, sha(before), sha(after)):
                return f"change {jid} is not the one of the log"
        if {r[0] for r in writes if r[4] in ("done", "reverted")} != set(wrote):
            return "a change of the log is missing"
        if [_content(a, k, float(x), float(y)) for a, k, x, y in mins] != minutes:
            return "the minutes are not those of the log"
        return ""

    # ── decisions ──
    def decisions(self) -> dict[str, dict[str, Any]]:
        with self.lock:
            rows = self.con.execute(
                "SELECT key,status,at,actor,reason,finding,proposal,journal,access FROM decision ORDER BY at"
            ).fetchall()
        return {
            r[0]: {
                "key": r[0],
                "status": r[1],
                "at": r[2],
                "actor": r[3],
                "reason": r[4],
                "finding": json.loads(r[5]),
                "proposal": r[6],
                "journal": r[7],
                "access": r[8],
            }
            for r in rows
        }

    def reject(self, key: str, actor: str, reason: str, finding: dict[str, Any]) -> None:
        if not reason.strip():
            raise StoreError("Say why: the reason is kept with the decision.")
        with self.tx() as con:
            mark = self._decide(con, key, "rejected", actor, reason.strip()[:500], finding, "", None)
            self._log(
                con,
                actor,
                "reject",
                key,
                {
                    "decision": mark,
                    "evidence": finding.get("evidence", []),
                    "related": finding.get("related", []),
                    "reason": reason.strip()[:500],
                    "title": finding.get("title", ""),
                    "page": finding.get("page", ""),
                    "access": finding.get("access", "confidential"),
                },
            )

    def _decide(
        self,
        con: sqlite3.Connection,
        key: str,
        status: str,
        actor: str,
        reason: str,
        finding: dict[str, Any],
        proposal: str,
        journal: int | None,
    ) -> str:
        body = json.dumps(finding, ensure_ascii=False, sort_keys=True)
        access = finding.get("access", "confidential")
        con.execute(
            "INSERT OR REPLACE INTO decision VALUES (?,?,?,?,?,?,?,?,?)",
            (
                key,
                status,
                self.stamp(),
                actor,
                reason,
                body,
                proposal,
                journal,
                access,
            ),
        )
        return _content(key, status, actor, reason, body, proposal, journal, access)

    def reopen(self, key: str, actor: str, access: str = "confidential") -> None:
        with self.tx() as con:
            if con.execute("DELETE FROM decision WHERE key=? AND status='rejected'", (key,)).rowcount != 1:
                raise StoreError("Only a rejected finding can be opened again.")
            self._log(con, actor, "reopen", key, {"access": access})

    # ── writing pages ──
    def _file(self, path: str, kind: str = "accept") -> Path:
        p = (self.root / path).resolve()
        inside = [self.root / "pages", *([self.root / "sources"] if kind == "import" else [])]
        if not any(p.is_relative_to(x.resolve()) for x in inside):
            raise StoreError("Only files under pages/ can be changed.")
        return p

    def replace_file(self, path: str, data: bytes, kind: str = "accept") -> None:
        """Write next to the file, flush to disk, then swap: a reader sees the old or the new file, never half of one."""
        p = self._file(path, kind)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".fk-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, p)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def accept(
        self,
        key: str,
        actor: str,
        path: str,
        expected_sha: str,
        after: bytes,
        finding: dict[str, Any],
        proposal: str,
        label: str,
        quotes: list[str],
        again: bool = False,
    ) -> int:
        """Write an accepted correction. ``expected_sha`` is the file the person was looking at."""
        if not actor.strip():
            raise StoreError("Say who decides: the name is kept in the log.")
        with self.writing():
            before = self._file(path).read_bytes()
            if sha(before) != expected_sha:
                raise StoreError("The page changed since this correction was prepared. Look at it again.")
            had = self.decisions().get(key)
            if had is not None and not (again and had["status"] == "accepted"):
                raise StoreError("This finding is already decided.")
            with self.tx() as con:
                jid = self._intent(
                    con,
                    actor,
                    key,
                    path,
                    before,
                    after,
                    {"finding": finding, "proposal": proposal, "label": label, "quotes": quotes, "kind": "accept"},
                )
            self.replace_file(path, after)
            self._finish(jid)
            return jid

    def _intent(
        self, con: sqlite3.Connection, actor: str, key: str, path: str, before: bytes, after: bytes, data: dict[str, Any]
    ) -> int:
        cur = con.execute(
            "INSERT INTO journal (at, actor, key, path, before, after, state, data) VALUES (?,?,?,?,?,?,'pending',?)",
            (self.stamp(), actor, key, path, before, after, json.dumps(data, ensure_ascii=False, sort_keys=True)),
        )
        return int(cur.lastrowid or 0)

    def _finish(self, jid: int, how: str = "") -> None:
        with self.tx() as con:
            actor, key, path, before, after, data = con.execute(
                "SELECT actor, key, path, before, after, data FROM journal WHERE id=?", (jid,)
            ).fetchone()
            d = json.loads(data)
            con.execute("UPDATE journal SET state='done' WHERE id=?", (jid,))
            info = {"page": path, "before": sha(before), "after": sha(after), "journal": jid, **({"note": how} if how else {})}
            if d["kind"] == "accept":
                mark = self._decide(con, key, "accepted", actor, "", d["finding"], d["proposal"], jid)
                self._log(
                    con,
                    actor,
                    "accept",
                    key,
                    {
                        **info,
                        "decision": mark,
                        "evidence": d["finding"].get("evidence", []),
                        "related": d["finding"].get("related", []),
                        "title": d["finding"].get("title", ""),
                        "change": d["label"],
                        "sources": d["quotes"],
                        "access": d["finding"].get("access", "confidential"),
                    },
                )
            elif d["kind"] == "import":
                self._log(con, actor, "import", path, {**info, "new": d["new"], "access": d["access"]})
            else:
                con.execute("UPDATE journal SET state='reverted' WHERE id=?", (d["of"],))
                con.execute("DELETE FROM decision WHERE key=? AND journal=?", (key, d["of"]))
                more = {k: d[k] for k in ("evidence", "related") if k in d}
                self._log(
                    con, actor, "revert", key, {**info, **more, "of": d["of"], "reason": d["reason"], "access": d["access"]}
                )

    def bring(self, path: str, data: bytes, actor: str, access: str) -> int:
        """Write an imported file. One that replaces another is a change like any other: kept, logged, revertable."""
        if not actor.strip():
            raise StoreError("Say who imports: the name is kept in the log.")
        with self.writing():
            p = self._file(path, "import")
            new = not p.exists()
            before = b"" if new else p.read_bytes()
            with self.tx() as con:
                jid = self._intent(con, actor, path, path, before, data, {"kind": "import", "new": new, "access": access})
            self.replace_file(path, data, "import")
            self._finish(jid)
            return jid

    def _logged(self, jid: int, path: str, before: bytes, after: bytes) -> bool:
        """The log has this write, with these contents."""
        for r in self.audit(1_000_000):
            if r.data.get("journal") == jid and "after" in r.data:
                return (r.data["page"], r.data["before"], r.data["after"]) == (path, sha(before), sha(after))
        return False

    def revert(self, jid: int, actor: str, reason: str) -> int:
        """Take a change back. If the page was edited since, only the corrected passage is restored, and only where it
        still stands between the same lines and under the same headings; otherwise the revert is refused."""
        with self.writing():
            row = self.con.execute("SELECT key, path, before, after, state, data FROM journal WHERE id=?", (jid,)).fetchone()
            if row is None or json.loads(row[5])["kind"] not in ("accept", "import"):
                raise StoreError("There is no such change.")
            key, path, before, after, state, data = row
            d = json.loads(data)
            kind = d["kind"]
            access = d.get("access") or d.get("finding", {}).get("access", "confidential")
            if state != "done":
                raise StoreError("This change is already reverted." if state == "reverted" else "This change was never written.")
            if d.get("new"):
                raise StoreError("This import made a new file. Take the file away by hand; nothing is deleted here.")
            if not self._logged(jid, path, before, after) or not self.verify()["ok"]:
                raise StoreError("The record of this change is not the one of the log: nothing is written from it.")
            now = self._file(path, kind).read_bytes()
            target = before if now == after else _unpatch(now, before, after) if kind == "accept" else None
            if target is None:
                raise StoreError("The corrected passage was edited since: restore it by hand.")
            more = {k: x for k in ("evidence", "related") if (x := d.get("finding", {}).get(k))}
            with self.tx() as con:
                new = self._intent(
                    con, actor, key, path, now, target,
                    {"kind": "revert", "of": jid, "reason": reason.strip()[:500], "access": access, "of_kind": kind, **more},
                )  # fmt: skip
            self.replace_file(path, target, kind)
            self._finish(new)
            return new

    def recover(self) -> list[str]:
        """Finish or cancel writes that a crash interrupted."""
        out = []
        for jid, path, before, after, data in self.con.execute(
            "SELECT id, path, before, after, data FROM journal WHERE state='pending' ORDER BY id"
        ).fetchall():
            d = json.loads(data)
            try:
                now = self._file(path, "import" if "import" in (d["kind"], d.get("of_kind")) else "accept").read_bytes()
            except (OSError, StoreError):
                now = b""
            if now == after:
                self._finish(jid, "confirmed after an interrupted write")
                out.append(f"{path}: confirmed")
                continue
            state = "aborted" if now == before else "conflict"
            with self.tx() as con:
                con.execute("UPDATE journal SET state=? WHERE id=?", (state, jid))
                self._log(
                    con,
                    "system",
                    "recover",
                    path,
                    {
                        "journal": jid,
                        "page": path,
                        "access": d.get("access") or d.get("finding", {}).get("access", "confidential"),
                        "state": state,
                        "note": "the write did not happen"
                        if state == "aborted"
                        else "the file is neither the old nor the new version",
                    },
                )
            out.append(f"{path}: {state}")
        return out

    def journal(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.con.execute("SELECT id, at, actor, key, path, state, data FROM journal ORDER BY id DESC").fetchall()
        return [
            {"id": r[0], "at": r[1], "actor": r[2], "key": r[3], "path": r[4], "state": r[5], "data": json.loads(r[6])}
            for r in rows
        ]

    def change(self, jid: int) -> tuple[bytes, bytes] | None:
        with self.lock:
            row = self.con.execute("SELECT before, after FROM journal WHERE id=?", (jid,)).fetchone()
        return (row[0], row[1]) if row else None

    # ── minutes ──
    def log_minutes(self, key: str, actor: str, by_hand: float, spent: float, access: str = "confidential") -> None:
        if not (0 <= by_hand <= 480 and 0 <= spent <= 480):
            raise StoreError("Minutes go from 0 to 480.")
        with self.tx() as con:
            con.execute(
                "INSERT INTO minutes (at, actor, key, by_hand, spent) VALUES (?,?,?,?,?)",
                (self.stamp(), actor, key, by_hand, spent),
            )
            self._log(con, actor, "minutes", key, {"by_hand": by_hand, "spent": spent, "access": access})

    def minutes(self, since: str = "") -> list[dict[str, Any]]:
        with self.lock:
            rows = self.con.execute(
                "SELECT at, actor, key, by_hand, spent FROM minutes WHERE at >= ? ORDER BY id", (since,)
            ).fetchall()
        return [dict(zip(("at", "actor", "key", "by_hand", "spent"), r, strict=True)) for r in rows]


def _headings(lines: list[bytes], at: int) -> list[bytes]:
    """The Markdown headings a line stands under."""
    out: list[bytes] = []
    level = 7
    for x in reversed(lines[:at]):
        n = len(x) - len(x.lstrip(b"#"))
        if 0 < n < level and x[n : n + 1] in (b" ", b"\t"):
            out.append(x.strip())
            level = n
    return out


def _unpatch(now: bytes, before: bytes, after: bytes) -> bytes | None:
    """Undo before->after inside a file that changed elsewhere, or None. Whole lines only: the corrected lines must stand
    once, unchanged, between the same neighbours and under the same headings as when they were written."""
    old, new, cur = before.splitlines(True), after.splitlines(True), now.splitlines(True)
    hunks = [h for h in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes() if h[0] != "equal"]
    places: list[tuple[int, int, list[bytes]]] = []
    for _, i1, i2, j1, j2 in hunks:
        a = max(0, j1 - 2)
        z = min(len(new), j2 + 2) if j2 < len(new) else len(new)
        block = new[a:z]
        if not b"".join(block).strip() or j1 == j2:
            return None
        hits = [k for k in range(len(cur) - len(block) + 1) if cur[k : k + len(block)] == block]
        twins = [k for k in range(len(new) - len(block) + 1) if new[k : k + len(block)] == block]
        if len(hits) != 1 or len(twins) != 1 or _headings(cur, hits[0] + j1 - a) != _headings(new, j1):
            return None
        s = hits[0] + (j1 - a)
        places.append((s, s + (j2 - j1), old[i1:i2]))
    out = list(cur)
    for s, e, lines in sorted(places, reverse=True):
        out[s:e] = lines
    return b"".join(out) if places else None
