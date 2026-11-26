# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What model calls may cost, kept so that a cap cannot be overrun.

Before a call its worst case is reserved, in one step that several threads and processes cannot do at the same time.
After the call the reservation is replaced by what the answer really cost, whatever became of the answer. A call whose
cost is not known (no usage in the answer, an error, a killed process) stays reserved at its worst case for good. So at
every moment: spent <= recorded <= cap, as long as one call costs at most its worst case; a provider that bills more
than that is noticed at once and nothing more is asked. Amounts are whole billionths of a dollar, rounded up.
"""

from __future__ import annotations

import contextlib
import math
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

NANO = 1_000_000_000
MOST = 1_000_000.0  # dollars; a larger number is a mistake
_SCHEMA = """
CREATE TABLE IF NOT EXISTS spend (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, run TEXT NOT NULL, model TEXT NOT NULL, worst INTEGER NOT NULL CHECK (worst > 0),
  billed INTEGER NOT NULL CHECK (billed >= 0), state TEXT NOT NULL CHECK (state IN ('reserved','known','unknown','not sent')))
"""


class BadAmount(ValueError):
    """Not an amount of money a cap or a price can be."""


class OverBudget(RuntimeError):
    """The next call could cost more than what is left, so it is not made."""


class Unusable(RuntimeError):
    """The record of spending cannot be read or written: then nothing is asked."""


def amount(x: object, what: str = "the cap", least: float = 0.0) -> float:
    """A finite, non-negative number of dollars, or BadAmount."""
    if isinstance(x, bool) or not isinstance(x, int | float | str):
        raise BadAmount(f"{what} must be a number of dollars")
    try:
        n = float(x)
    except (ValueError, OverflowError) as exc:
        raise BadAmount(f"{what} must be a number of dollars") from exc
    if not math.isfinite(n) or n < least or n > MOST:
        raise BadAmount(f"{what} must be a number of dollars from {least:g} to {MOST:,.0f}")
    return n


def nano(usd: float) -> int:
    """Rounded up: never less than what it stands for."""
    return math.ceil(amount(usd, "an amount") * NANO)


class Ledger:
    def __init__(self, path: Path | None = None, cap: float = 0.5, run_cap: float | None = None) -> None:
        """``cap``: over everything in this file, every run and process. ``run_cap``: over this run alone."""
        self.cap = math.floor(amount(cap) * NANO)
        self.run_cap = min(self.cap, math.floor(amount(run_cap, "the cap of a run") * NANO)) if run_cap is not None else self.cap
        self.path, self.run = path, uuid.uuid4().hex[:12]
        self.lock = threading.RLock()
        self._memory: sqlite3.Connection | None = None
        self._mine: dict[int, int] = {}  # what this run has on record, should the file be taken away under it

    @contextlib.contextmanager
    def _tx(self, write: bool = True) -> Iterator[sqlite3.Connection]:
        with self.lock:
            con = None
            try:
                if self.path is None:
                    if self._memory is None:
                        self._memory = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
                    con = self._memory
                else:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    con = sqlite3.connect(self.path, isolation_level=None, timeout=30)
                    con.execute("PRAGMA synchronous=FULL")
                con.execute("BEGIN IMMEDIATE")
                con.execute(_SCHEMA)
                try:
                    yield con
                except BaseException:
                    con.execute("ROLLBACK")
                    raise
                con.execute("COMMIT")
            except (sqlite3.Error, OSError) as exc:
                raise Unusable(f"the record of spending cannot be used ({type(exc).__name__}): nothing is asked") from exc
            finally:
                if con is not None and self.path is not None:
                    con.close()

    @staticmethod
    def _sum(con: sqlite3.Connection, run: str = "") -> int:
        where, args = ("WHERE run=?", (run,)) if run else ("", ())
        # a row still 'reserved' belongs to a call in the air, or to a process that died in it: its worst case counts
        row = con.execute(
            f"SELECT COALESCE(SUM(CASE state WHEN 'reserved' THEN worst ELSE billed END), 0) FROM spend {where}",  # nosec B608
            args,
        ).fetchone()
        return int(row[0])

    def reserve(self, model: str, worst: float) -> int:
        w = max(1, nano(worst))
        with self._tx() as con:
            over = con.execute("SELECT COUNT(*) FROM spend WHERE billed > worst").fetchone()[0]
            if over:
                raise OverBudget(
                    "an earlier call was billed more than its worst case, so the cap cannot be promised any more: nothing is asked until a person looks"
                )
            left = min(self.cap - self._sum(con), self.run_cap - max(self._sum(con, self.run), sum(self._mine.values())))
            if w > left:
                raise OverBudget(f"up to ${w / NANO:.4f} for the next call, ${max(0, left) / NANO:.4f} left")
            cur = con.execute(
                "INSERT INTO spend (at, run, model, worst, billed, state) VALUES (?,?,?,?,0,'reserved')",
                (datetime.now(UTC).isoformat(timespec="seconds"), self.run, model, w),
            )
            rid = int(cur.lastrowid or 0)
            while rid in self._mine:  # the file was replaced: its numbers start again
                rid += 1
                con.execute("UPDATE spend SET id=? WHERE id=(SELECT MAX(id) FROM spend)", (rid,))
            self._mine[rid] = w
            return rid

    def settle(self, rid: int, usd: float | None) -> float:
        """What the call cost; None when that is not known: then its worst case. Returns what is recorded."""
        with self._tx() as con:
            row = con.execute("SELECT worst FROM spend WHERE id=?", (rid,)).fetchone()
            worst = int(row[0]) if row else self._mine.get(rid, 0)
            billed, state = (worst, "unknown") if usd is None else (nano(min(usd, MOST)), "known")
            self._mine[rid] = billed
            con.execute("UPDATE spend SET billed=?, state=? WHERE id=? AND state='reserved'", (billed, state, rid))
        return billed / NANO

    def release(self, rid: int) -> None:
        """Nothing left this machine: the reservation is given back."""
        with self._tx() as con:
            con.execute("UPDATE spend SET billed=0, state='not sent' WHERE id=? AND state='reserved'", (rid,))
            self._mine[rid] = 0

    @property
    def total(self) -> float:
        """Recorded over every run, reservations included."""
        if self.path is not None and not self.path.exists():
            return 0.0
        with self._tx() as con:
            return self._sum(con) / NANO

    @property
    def spent(self) -> float:
        """Recorded in this run."""
        if self.path is not None and not self.path.exists():
            return 0.0
        with self._tx() as con:
            return self._sum(con, self.run) / NANO

    @property
    def left(self) -> float:
        return max(0.0, min(self.cap / NANO - self.total, self.run_cap / NANO - self.spent))
