# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Are the questions that matter at the top? Measured on our own texts, without a model. Writes docs/questions-check.json.

A question matters when it points at a planted fault. On the hand-written companies the rules ask little, because they
were fixed on them; unseen companies get many more questions (164 on 8 hidden companies). To get lists of that length the
rules are also run with a third of the sources taken away (three draws): then most statements have no source, and the
planted faults that are asked about are somewhere among them. Compared: the order shown (groups, ranked), the order of
the pages (how the list was shown before), and 200 random orders.

    python scripts/questions_check.py            # and --check: must match the file
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from random import Random
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from factkeeper import evals, triage, workspace
from factkeeper.check import Analysis, Question
from factkeeper.passages import EPOCH

OUT = ROOT / "docs" / "questions-check.json"
HAND = ROOT / "evals" / "handwritten"
TOP = (5, 10)
DRAWS = 3


def points_at(q: Question, faults: list[dict[str, Any]], raws: dict[str, str]) -> set[int]:
    return {i for i, f in enumerate(faults) if evals.asked_about(f, [q], raws)}


def first(order: list[list[set[int]]], k: int) -> int:
    """Faults seen by somebody who looks at the first k entries of a list (an entry is a group or a single question)."""
    return len(set().union(*(s for entry in order[:k] for s in entry)) if order else set())


def company(a: Analysis, faults: list[dict[str, Any]], found: set[int], rnd: Random) -> dict[str, Any]:
    raws = {p: d.raw for p, d in a.docs.items()}
    hit = {id(q): points_at(q, faults, raws) - found for q in a.questions}
    today = a.cfg.as_of or max((d.when for d in a.docs.values() if d.when), default=EPOCH)
    groups = [[hit[id(q)] for q in g.questions] for g in triage.groups(a, a.questions, today)]
    pages = [[hit[id(q)]] for q in sorted(a.questions, key=lambda q: (q.page, q.line))]
    out: dict[str, Any] = {
        "questions": len(a.questions),
        "groups": len(groups),
        "faults_asked_about": len(set().union(*hit.values())) if hit else 0,
    }
    for k in TOP:
        out[f"ranked_top_{k}"], out[f"by_page_top_{k}"] = first(groups, k), first(pages, k)
        mean = 0.0
        for _ in range(200):
            rnd.shuffle(pages)
            mean += first(pages, k) / 200
        out[f"random_top_{k}"] = mean
    return out


def measure(keep: float, draw: int) -> dict[str, Any]:
    rnd = Random(draw)  # nosec B311
    total: dict[str, float] = {}
    for root in sorted(p.parent for p in HAND.glob("*/truth.json")):
        faults = list(evals.read_truth(root)["faults"])
        docs, unreadable, cfg = workspace.load(root)
        left = {p: d for p, d in docs.items() if d.role == "page" or rnd.random() < keep}
        a = workspace.analyse_docs(left, unreadable, cfg)
        raws = {p: d.raw for p, d in a.docs.items()}
        hits = evals.hits_of(a)
        found = {i for i, f in enumerate(faults) if any(evals.matches(h, f, raws) for h in hits)}
        for k, n in company(a, faults, found, rnd).items():
            total[k] = total.get(k, 0) + n
    return {k: round(n, 1) if "random" in k else int(n) for k, n in total.items()}


def main() -> None:
    out = {
        "what": "Planted faults a person sees in the first entries of the list of questions, summed over the 11 hand-written companies. Rules only; no model.",
        "all_sources": measure(2.0, 0),
        "a_third_of_the_sources_taken_away": [measure(2 / 3, n) for n in range(1, DRAWS + 1)],
    }
    if "--check" in sys.argv:
        if json.loads(json.dumps(out)) != json.loads(OUT.read_text(encoding="utf-8")):
            raise SystemExit("the numbers differ from docs/questions-check.json")
        print("matches docs/questions-check.json")
        return
    OUT.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
