# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The same evaluation with a model reading: rules only, model only, rules and model, side by side.

    python -m factkeeper.evals --model --estimate              # what a full run would cost; no call
    python -m factkeeper.evals --model --probe 10              # read 10 pages, print the real cost and the projected total
    python -m factkeeper.evals --model --max-usd 2             # the full run -> evals/results/model.json
    python -m factkeeper.evals --model --replay-only --verify  # CI: the recorded answers must give the recorded numbers
    python -m factkeeper.evals --model --score FOLDER --out result.json   # an outside folder, e.g. a blind test

Every answer is kept in a cassette (evals/llm_cache), so a run can be repeated without a call. The key is read from the
environment of this process, or from the project's own git-ignored .env.local, and is never printed.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factkeeper import evals, llm, reading, workspace
from factkeeper.check import Analysis
from factkeeper.ledger import Ledger
from factkeeper.passages import Library
from factkeeper.paths import EVALS

CASSETTE = Path(os.environ.get("FACTKEEPER_CASSETTE", EVALS / "llm_cache"))
RESULT = EVALS / "results" / "model.json"
MODES = ("rules", "model", "rules_and_model")
Clients = tuple[llm.Client, llm.Client | None]


def clients(
    max_usd: float,
    replay_only: bool,
    cassette: Path | None = None,
    strong: bool = True,
    recorded: dict[str, str] | None = None,
    ledger: Ledger | None = None,
) -> Clients:
    """The cheap model and the strong one, sharing one cap. With ``recorded`` (names from a result file) nothing is asked.

    Without a ledger of the caller's, the cap is over every run that ever used this cassette folder."""
    cassette = cassette or CASSETTE
    ledger = ledger or Ledger(None if replay_only else cassette / "spend.sqlite", max_usd)
    if replay_only:
        who = recorded or {"provider": "anthropic", "model": llm.DEFAULT_MODEL, "strong_model": llm.STRONG_MODEL}
        first = llm.Client(llm.Recorded(who["provider"], who["model"]), cassette, replay_only=True, ledger=ledger)
        second = (
            llm.Client(llm.Recorded(who["provider"], who["strong_model"]), cassette, replay_only=True, ledger=ledger)
            if who["strong_model"] and strong
            else None
        )
        return first, second
    llm.load_local_env()
    first = llm.Client(llm.provider_from_env(), cassette, ledger=ledger)
    gemini = os.environ.get("FACTKEEPER_PROVIDER") == "gemini"
    if not strong or not llm.STRONG_MODEL or gemini:  # Gemini prices come from the environment for one model only
        return first, None
    return first, llm.Client(llm.provider_from_env(llm.STRONG_MODEL), cassette, ledger=ledger)


def sets() -> dict[str, list[str]]:
    """Which companies are scored together: the hand-written ones by when the rules first saw them."""
    return {k: list(x) for k, x in json.loads((EVALS / "dev" / "first-seen.json").read_text(encoding="utf-8"))["sets"].items()}


@contextmanager
def folders() -> Iterator[dict[str, list[tuple[str, Path, dict[str, Any]]]]]:
    from factkeeper.synth import world

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        out: dict[str, list[tuple[str, Path, dict[str, Any]]]] = defaultdict(list)
        for name, members in sets().items():
            for m in members:
                if m.startswith("seed-"):
                    root = Path(tmp) / m
                    out[name].append((m, root, world.generate(int(m[5:]), root)))
                else:
                    root = EVALS / "handwritten" / m
                    out[name].append((m, root, evals.read_truth(root)))
        yield out


def outside(folder: Path) -> dict[str, list[tuple[str, Path, dict[str, Any]]]]:
    roots = [folder] if (folder / "truth.json").exists() else sorted(p.parent for p in folder.glob("*/truth.json"))
    if not roots:
        raise SystemExit(f"no truth.json in {folder} or one level below")
    return {"outside": [(p.name, p, evals.read_truth(p)) for p in roots]}


def score(a: Analysis, res: reading.Result, truth: dict[str, Any], mode: str) -> dict[str, Any]:
    fs, qs = (a.findings, a.questions) if mode == "rules" else reading.merge(a, res, rules=mode == "rules_and_model")
    raws = {p: d.raw for p, d in a.docs.items()}
    view = Analysis(a.docs, a.registry, a.claims, a.verdicts, fs, qs, a.facts, a.unreadable)
    got = evals.score(evals.hits_of(view), truth, raws, None, qs, a if mode == "rules" else None)
    return {**got, "questions": len(qs)}


def one(root: Path, truth: dict[str, Any], cl: Clients) -> dict[str, Any]:
    workspace.CACHE.items.clear()
    a = workspace.analyse(root)
    before = (cl[0].spent, cl[0].calls + (cl[1].calls if cl[1] else 0))
    _, res = reading.read(workspace.visible(a, "internal"), *cl)
    out: dict[str, Any] = {m: score(a, res, truth, m) for m in MODES}
    out["baseline"] = evals.score(evals.baseline(root), truth, {p: d.raw for p, d in a.docs.items()})
    out["reading"] = res.summary()
    out["spent"] = cl[0].spent - before[0]
    out["calls"] = cl[0].calls + (cl[1].calls if cl[1] else 0) - before[1]
    return out


def table(runs: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"workspaces": len(runs)}
    for m in MODES:
        p = evals.pool([{"got": r[m]} for r in runs], "got")
        out[m] = {**p, "questions_for_a_person": sum(r[m]["questions"] for r in runs)}
    out["baseline"] = evals.pool([{"base": r["baseline"]} for r in runs], "base")
    out["statements"] = sum(r["reading"]["statements"] for r in runs)
    out["read"] = sum(r["reading"]["read"] for r in runs)
    dropped: dict[str, int] = defaultdict(int)
    missed: dict[str, int] = defaultdict(int)
    for r in runs:
        for k, n in r["reading"]["answers_dropped"].items():
            dropped[k] += n
        for k, n in r["reading"]["not_read"].items():
            missed[k] += n
    out["answers_dropped"], out["not_read"] = dict(sorted(dropped.items())), dict(sorted(missed.items()))
    out["escalated"] = sum(r["reading"]["escalated"] for r in runs)
    return out


def show(name: str, t: dict[str, Any]) -> None:
    print(
        f"\n{name}: {t['workspaces']} workspaces, {t['read']} of {t['statements']} statements read, {t['escalated']} read again by the stronger model"
    )
    print(f"{'':18} {'faults':>6} {'found':>6} {'recall':>7} {'false':>6} {'prec.':>6} {'asked':>6} {'questions':>10}")
    for m in (*MODES, "baseline"):
        x = t[m]["classes"]["all"]
        print(
            f"{m:18} {x['faults']:6} {x['found']:6} {evals._n(x['recall']):>7} {x['false_alarms']:6} {evals._n(x['precision']):>6} "
            f"{t[m].get('missed_but_asked_about', 0):6} {t[m].get('questions_for_a_person', 0):10}"
        )


def requests(groups: dict[str, list[tuple[str, Path, dict[str, Any]]]]) -> list[reading.Request]:
    out = []
    for members in groups.values():
        for _, root, _ in members:
            a = workspace.analyse(root, clearance="internal")
            out += reading.plan(a, Library(a))
    return out


def probe(groups: dict[str, list[tuple[str, Path, dict[str, Any]]]], n: int, cl: Clients) -> dict[str, Any]:
    """Read ``n`` pages for real, one of each company in turn, and project the rest from what they cost."""
    everything = reading.estimate(requests(groups), cl[0].provider, cl[1].provider if cl[1] else None)
    todo: list[tuple[Path, list[str]]] = []
    for members in groups.values():
        for _, root, _ in members:
            a = workspace.analyse(root, clearance="internal")
            todo.append((root, [d.path for d in a.pages() if reading.plan(a, Library(a), [d.path])]))
    picked: dict[Path, list[str]] = defaultdict(list)
    k = 0
    while sum(map(len, picked.values())) < n and any(len(ps) > k for _, ps in todo):
        for root, ps in todo:
            if len(ps) > k and sum(map(len, picked.values())) < n:
                picked[root].append(ps[k])
        k += 1
    planned = usd = 0.0
    read = statements = 0
    why: dict[str, int] = defaultdict(int)
    for root, pages in picked.items():
        a = workspace.analyse(root, clearance="internal")
        planned += reading.estimate(reading.plan(a, Library(a), pages), cl[0].provider)["usd"]
        before = cl[0].spent
        _, res = reading.read(a, *cl, pages=pages)
        usd += cl[0].spent - before
        read += res.read
        statements += res.statements
        for x, m in res.failed.items():
            why[x] += m
        if res.stopped:
            break
    calls = cl[0].calls + (cl[1].calls if cl[1] else 0)
    factor = usd / planned if planned and usd else None
    return {
        "pages": sum(map(len, picked.values())),
        "statements": statements,
        "read": read,
        "not_read": dict(why),
        "calls": calls,
        "usd": round(usd, 5),
        "estimated_usd_for_these_pages": round(planned, 5),
        "full_run_estimated_usd": everything["usd_total"],
        "full_run_projected_usd": round(everything["usd"] * factor, 4) if factor else None,
        "full_run_requests": everything["requests"],
    }


def main(ns: Any, make: Callable[..., Clients] = clients) -> int:
    strong = not ns.no_strong
    with folders() as dev:
        groups = outside(ns.score) if ns.score else dev
        old = json.loads(RESULT.read_text(encoding="utf-8")) if RESULT.exists() and not ns.score else None
        if ns.replay_only and ns.verify and old is None:
            print("no model run has been recorded yet: there is nothing to verify (see README)")
            return 0
        try:
            cl = make(ns.max_usd, ns.replay_only, ns.cassette, strong, old["models"] if old and ns.replay_only else None)
        except llm.LLMUnavailable as exc:
            print(exc)
            return 2
        est = reading.estimate(requests(groups), cl[0].provider, cl[1].provider if cl[1] else None)
        if ns.estimate:
            print(json.dumps(est, indent=1))
            return 0
        if ns.probe:
            print(json.dumps(probe(groups, ns.probe, cl), indent=1))
            return 0
        if not ns.replay_only and est["usd_total"] > cl[0].ledger.left and not ns.partial:
            print(
                f"a full run is estimated at ${est['usd_total']:.2f}, ${cl[0].ledger.left:.2f} is left under the cap of ${ns.max_usd:.2f}: raise --max-usd, or read what fits with --partial. Nothing was asked."
            )
            return 3
        out: dict[str, Any] = {}
        for name, members in groups.items():
            out[name] = table([one(root, truth, cl) for _, root, truth in members])
            show(name, out[name])
    models = {
        "provider": cl[0].provider.name,
        "model": cl[0].provider.model,
        "strong_model": cl[1].provider.model if cl[1] else "",
    }
    nothing = all(t["read"] == 0 for t in out.values())
    if ns.verify:
        assert old is not None
        bad = [k for k in out if json.loads(json.dumps(out[k])) != old["sets"].get(k)]
        if bad:
            print(f"numbers differ from {RESULT.name} in: {', '.join(bad)}")
            return 1
        print("the recorded answers give the recorded numbers")
        return 0
    usd = round(cl[0].spent, 5)
    print(f"\ncost: ${usd}, {cl[0].calls + (cl[1].calls if cl[1] else 0)} calls; estimated before: ${est['usd_total']}")
    if nothing:
        print("no statement was read, so nothing is written")
        return 2
    res = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "models": models,
        "replayed": bool(ns.replay_only),
        "estimated_usd": est["usd_total"],
        "usd": usd,
        "calls": cl[0].calls + (cl[1].calls if cl[1] else 0),
        "sets": out,
    }
    to = ns.out or (None if ns.score else RESULT)
    if to:
        to.parent.mkdir(parents=True, exist_ok=True)
        to.write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        print("->", to)
    return 0
