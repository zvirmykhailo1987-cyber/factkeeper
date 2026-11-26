# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""A month of use. Writes docs/simulation.json.

On 20 August a company's pages are written, with some mistakes in them. From then on nobody edits a page; contracts,
e-mails and CRM rows keep arriving on their own dates, for 31 days. Three things are compared:

- nobody checks: the pages stay as they were and the year moves on under them;
- a careful reviewer: on working days looks at up to 8 findings about wrong values, accepts a correction only when it
  is what the synthetic world says, rejects it otherwise;
- a hasty reviewer: same time, accepts the first correction offered without reading it.

A statement counts as wrong when the value it holds is not the value of the synthetic world on that day. This is kept
in a ledger next to the tool, not read back by the tool's own reader. In the second week one accepted change is reverted
by mistake and put back; on day 16 the process is stopped and started again. The worlds are synthetic and have the same author
as the checker, so the numbers show that the cycle works, not how it would go in a real company.

    python scripts/simulate.py            # three worlds, writes docs/simulation.json
    python scripts/simulate.py --check    # the first world only, must match the file
"""

from __future__ import annotations

import csv
import io
import json
import statistics
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from factkeeper import documents, evals
from factkeeper.check import Finding
from factkeeper.service import Desk, User
from factkeeper.synth import world as w

OUT = ROOT / "docs" / "simulation.json"
SEEDS = (101, 102, 103)  # not among the development seeds (evals/dev/seeds.json)
DAY0, DAYS, PER_DAY = date(2026, 8, 20), 31, 8
CLIENTS = 12
EDITOR = User("reviewer", "confidential")


@dataclass
class Item:
    """One statement on a page: what it says, and what is true over time."""

    page: str
    label: str
    attr: str
    truth: list[tuple[date, str]]
    held: str | None = None  # None: some wrong value
    where: str = ""  # text its line must contain, when a page has several statements of the kind

    def true_on(self, day: date) -> str:
        return [x for when, x in self.truth if when <= day][-1]

    def wrong(self, day: date) -> bool:
        return self.held != self.true_on(day)


def items_of(world: w.World) -> list[Item]:
    out: list[Item] = []
    deals = {d.id: d for d in world.deals}

    def timeline(d: w.Deal, attr: str) -> list[tuple[date, str]]:
        moves = d.changes + (d.contact_moves if attr == "contact" else [])
        days = [date.min, *sorted(c.when for c in moves if c.attr == attr)]
        return [(day, w._plain(w._at(d, attr, day))) for day in days]

    for page, deal, attr in world.rendered:
        d = deals[deal]
        line = timeline(d, attr)
        out.append(Item(page, d.name, attr, line, where=d.name if page.endswith(".csv") else ""))
        out[-1].held = out[-1].true_on(DAY0)
    for f in world.faults.items:
        if f["class"] not in ("contradicted", "stale"):
            continue
        d = next((x for x in world.deals if x.name == f["entity"]), None)
        line = timeline(d, f["attr"]) if d else [(date.min, f["correct"])]
        out.append(Item(f["page"], f["entity"], f["attr"], line, None, f.get("line_has", "" if d else f["entity"])))
    for when, name, old, new in sorted(world.all_role_ups):
        if when > DAY0:
            out.append(Item("pages/people/team.md", name, "role", [(date.min, old), (when, new)], old, name))
    for x in world.decisions:
        if x["reversed"] and x["reversed"] > DAY0 and x["when"] <= DAY0:
            rows = [(date.min, "active"), (x["reversed"], "ended")]
            out.append(Item("pages/decisions/decision-log.md", x["title"], "status", rows, "active", x["id"]))
    return out


def match(f: Finding, items: list[Item], raw: str) -> Item | None:
    line = raw.split("\n")[f.line - 1]
    for i in items:
        if i.page == f.page and i.attr == f.attr.split(":")[0] and (not i.where or i.where in line):
            return i
    return None


@dataclass
class Inbox:
    """The sources of the year; each is put into the folder on its own date."""

    files: list[tuple[date, str, bytes]]
    crm: dict[str, list[list[str]]] = field(default_factory=dict)
    first: dict[str, list[str]] = field(default_factory=dict)  # a CRM row as it was entered, until somebody edits it

    @classmethod
    def of(cls, world: w.World) -> Inbox:
        files, crm = [], {}
        first: dict[str, list[str]] = {}
        for d in world.deals:
            entered = d.start_facts["signed"] + timedelta(days=1)
            f = d.start_facts
            first[d.id] = [
                d.id,
                d.name,
                d.client.name,
                "Closed won",
                str(f["value"]),
                f["owner"],
                f["signed"].isoformat(),
                entered.isoformat(),
            ]
        for c in world.clients:
            main = c.deals[0]
            for name in (c.name, c.legal):
                first[name] = [
                    name,
                    c.domain,
                    c.sector,
                    c.contacts[0],
                    main.start_facts["owner"],
                    main.start_facts["signed"].isoformat(),
                ]
        for path, text in sorted(world.out.items()):
            if not path.startswith("sources/"):
                continue
            rows = list(csv.reader(io.StringIO(text))) if path.endswith(".csv") else []
            if rows and "Last modified" in rows[0]:
                crm[path] = rows
                continue
            doc = documents.parse(path, text.encode(), "source", "internal")
            files.append((doc.when or date.min, path, text.encode()))
        return cls(files, crm, first)

    def deliver(self, root: Path, after: date | None, day: date) -> int:
        n = 0
        for when, path, data in self.files:
            if when <= day and (after is None or when > after):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_bytes(data)
                n += 1
        for path, rows in self.crm.items():
            at = rows[0].index("Last modified")
            kept = [rows[0], *[r if r[at] <= day.isoformat() else self.first.get(r[0], r) for r in rows[1:]]]
            buf = io.StringIO()
            csv.writer(buf, lineterminator="\n").writerows(kept)
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(buf.getvalue(), encoding="utf-8", newline="\n")
        return n


def month(seed: int, careful: bool) -> dict[str, Any]:
    world = w.World(seed, clients=CLIENTS, page_day=DAY0)
    items = items_of(world)
    inbox = Inbox.of(world)
    ledger0 = [i.wrong(DAY0) for i in items]
    out: dict[str, Any] = {
        "seed": seed, "reviewer": "careful" if careful else "hasty", "statements": len(items), "wrong_start": sum(ledger0), "days": [],
        "accepted": 0, "rejected": 0, "accepted_wrong": 0, "no_correction_offered": 0, "reverted_and_put_back": 0,
    }  # fmt: skip
    times: list[float] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "company"
        for path, text in world.out.items():
            if not path.startswith("sources/"):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_bytes(text.encode())
        inbox.deliver(root, None, DAY0)
        day = DAY0
        now = [day]
        clock = lambda: datetime(now[0].year, now[0].month, now[0].day, 9, tzinfo=UTC)  # noqa: E731
        desk = Desk(root, now=clock)
        last: tuple[str, int, Item | None, str | None] | None = None
        for n in range(DAYS):
            day = DAY0 + timedelta(days=n + 1)
            now[0] = day
            arrived = inbox.deliver(root, day - timedelta(days=1), day)
            if n == 15:  # the machine is restarted
                desk.close()
                desk = Desk(root, now=clock)
            desk.cfg.as_of = day
            t0 = time.perf_counter()
            desk.refresh()
            times.append(time.perf_counter() - t0)
            queue = [f for f in desk.findings(EDITOR) if f.cls in ("contradicted", "stale")]
            row = {"day": day.isoformat(), "sources": arrived, "queue": len(queue), "accepted": 0, "rejected": 0}
            if day.weekday() < 5:
                seen: set[str] = set()
                for _ in range(PER_DAY):
                    f = next((x for x in desk.findings(EDITOR) if x.cls in ("contradicted", "stale") and x.key not in seen), None)
                    if f is None:
                        break
                    seen.add(f.key)
                    options, _why = desk.proposals(f, EDITOR)
                    if not options:
                        out["no_correction_offered"] += 1
                        continue
                    item = match(f, items, desk.analysis.docs[f.page].raw)
                    right = (
                        item is not None
                        and f.correct is not None
                        and evals.same_plain(f.correct, f.correct_shown, item.true_on(day))
                    )
                    if careful and not right:
                        desk.reject(f.key, "not what was agreed", EDITOR)
                        out["rejected"] += 1
                        row["rejected"] += 1
                        continue
                    was = item.held if item else None
                    jid = desk.accept(f.key, options[0].id, EDITOR)
                    out["accepted"] += 1
                    row["accepted"] += 1
                    if not right:
                        out["accepted_wrong"] += 1
                    if item is not None:
                        item.held = item.true_on(day) if right else None
                    last = (f.key, jid, item, was)
                if n >= 8 and not out["reverted_and_put_back"] and last is not None:
                    key, jid, item, was = last
                    good = item.held if item else None
                    desk.revert(jid, "clicked the wrong one", EDITOR)
                    if item:
                        item.held = was
                    desk.reopen(key, EDITOR) if key in desk.store.decisions() else None
                    options, _why = desk.proposals(desk.finding(key, EDITOR), EDITOR)
                    desk.accept(key, options[0].id, EDITOR)
                    if item:
                        item.held = good
                    out["reverted_and_put_back"] = 1
            row["wrong"] = sum(i.wrong(day) for i in items)
            out["days"].append(row)
        left = [f for f in desk.findings(EDITOR) if f.cls in ("contradicted", "stale")]
        out["open_wrong_value_findings_end"] = len(left)
        out["other_findings_end"] = len(desk.findings(EDITOR)) - len(left)
        out["files"] = len(desk.analysis.docs)
        out["audit_rows"] = desk.store.count()
        out["audit_chain_ok"] = desk.store.verify()["ok"]
        desk.close()
    out["wrong_end_with"] = sum(i.wrong(day) for i in items)
    for i, was in zip(items, ledger0, strict=True):
        i.held = None if was else i.true_on(DAY0)
    out["wrong_end_without"] = sum(i.wrong(day) for i in items)
    out["became_wrong"] = out["wrong_end_without"] - out["wrong_start"]
    out["daily_check_ms_median"] = round(1000 * statistics.median(times))
    return out


def job(x: tuple[int, bool]) -> dict[str, Any]:
    return month(*x)


def main() -> None:
    if "--check" in sys.argv:
        saved = json.loads(OUT.read_text(encoding="utf-8"))
        got = month(SEEDS[0], True)
        want = next(r for r in saved["runs"] if r["seed"] == SEEDS[0] and r["reviewer"] == "careful")
        for r in (got, want):
            r.pop("daily_check_ms_median")
        if got != want:
            raise SystemExit("The month does not match docs/simulation.json:\n" + json.dumps(got, indent=1))
        print("the first world matches docs/simulation.json")
        return
    with ProcessPoolExecutor(3) as ex:
        runs = list(ex.map(job, [(s, c) for c in (True, False) for s in SEEDS]))
    careful, hasty = runs[: len(SEEDS)], runs[len(SEEDS) :]

    def total(rs: list[dict[str, Any]], k: str) -> int:
        return sum(r[k] for r in rs)

    out = {
        "what": f"{len(SEEDS)} synthetic companies, {DAYS} days from {DAY0 + timedelta(days=1)}, sources arriving on their own dates, pages not edited by anybody else. "
        f"A reviewer who knows the truth handles up to {PER_DAY} findings a working day. Rules only. Same author as the checker, so this shows the cycle works, not how a real company would fare.",
        "statements": total(careful, "statements"),
        "wrong_start": total(careful, "wrong_start"),
        "wrong_end_without": total(careful, "wrong_end_without"),
        "wrong_end_with": total(careful, "wrong_end_with"),
        "wrong_end_with_hasty_reviewer": total(hasty, "wrong_end_with"),
        "accepted": total(careful, "accepted"),
        "rejected": total(careful, "rejected"),
        "hasty_accepted_wrong": total(hasty, "accepted_wrong"),
        "longest_queue": max(d["queue"] for r in careful for d in r["days"]),
        "working_days_until_queue_empty": [
            next(
                (
                    i
                    for i, d in enumerate([x for x in r["days"] if date.fromisoformat(x["day"]).weekday() < 5])
                    if d["queue"] == 0
                ),
                None,
            )
            for r in careful
        ],
        "audit_chains_ok": all(r["audit_chain_ok"] for r in runs),
        "model_calls": 0,
        "runs": runs,
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: x for k, x in out.items() if k != "runs"}, indent=1))


if __name__ == "__main__":
    main()
