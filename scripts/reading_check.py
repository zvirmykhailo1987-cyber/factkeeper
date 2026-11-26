# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What the model reading can and cannot do, measured WITHOUT a model. Writes docs/reading-check.json.

These are not model results. No model was called. They answer three questions about the code around a model:

1. Retrieval: is the source line that settles a planted fault among what a reader would be shown? (hand-written
   companies: lines labelled by hand in evals/dev/source-lines.json; generated companies: a passage about the same
   subject that contains the right value.) With the entity links, and with word search alone, under shrinking budgets.
2. A perfect reader: answers every planted fault rightly, with the labelled line as its quote. What code still refuses
   is the price of the verification: no model can do better than this.
3. Liars: readers that invent values, quote lines that are not there, swap line numbers, quote another client (also one
   whose line stands in the same passage as the subject's), take one kind of date for another, quote only part of a
   number, call everything contradicted, unsupported or supported. How much reaches a person as a finding is what the
   verification lets through. A liar that happens to accuse a place where a fault was planted is counted in a column of
   its own: it is luck, not a find, and not a false alarm either.
4. A liar that calls everything supported, next to the rules: what it hides of what the rules found.

    python scripts/reading_check.py            # and --check: must match the file
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from random import Random
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from factkeeper import evals, llm, passages, reading, verify, workspace
from factkeeper import values as v
from factkeeper.check import Analysis
from factkeeper.synth import world

OUT = ROOT / "docs" / "reading-check.json"
HAND = ROOT / "evals" / "handwritten"
LABELS = json.loads((ROOT / "evals" / "dev" / "source-lines.json").read_text(encoding="utf-8"))["workspaces"]
SEEDS = (1, 2, 3, 4, 5)
BUDGETS = (14_000, 6_000, 3_000)


def truth_of(folder: Path) -> list[dict[str, Any]]:
    return list(evals.read_truth(folder)["faults"])


def unit_for(a: Analysis, f: dict[str, Any], b: passages.Batch) -> passages.Unit | None:
    doc = a.docs[f["page"]]
    for s, e in evals.fault_spans(f, doc.raw):
        for u in b.units:
            if any(p.piece.pos and p.piece.pos[0] <= s and e - 1 <= p.piece.pos[-1] for p in u.parts):
                return u
    return None


# ── 1. retrieval ──


def shown(a: Analysis, f: dict[str, Any], lines: set[tuple[str, int]], **kw: Any) -> bool | None:
    lib = passages.Library(a)
    for b in passages.batches(a, lib, a.docs[f["page"]], **kw):
        if unit_for(a, f, b) is not None:
            got = {(p.doc, n) for p in b.passages for n, _ in p.lines}
            return bool(lines & got)
    return None


def retrieval() -> dict[str, Any]:
    out: dict[str, Any] = {}
    cases: list[tuple[str, Analysis, dict[str, Any], set[tuple[str, int]]]] = []
    for name, rows in LABELS.items():
        a = workspace.analyse(HAND / name)
        fs = truth_of(HAND / name)
        cases += [("hand_written", a, fs[int(i)], {(r["source"], r["line"])}) for i, r in rows.items()]
    with tempfile.TemporaryDirectory() as tmp:
        for s in SEEDS:
            root = Path(tmp) / str(s)
            truth = world.generate(s, root)
            a = workspace.analyse(root)
            lib = passages.Library(a)
            for f in truth["faults"]:
                if f["class"] not in ("contradicted", "stale") or not f.get("correct"):
                    continue
                about = {
                    (p.doc, n)
                    for p in lib.passages
                    for n, t in p.lines
                    if bears(f["correct"], t, p.when)
                    and any(x.lower() in (p.title + " " + t).lower() for x in names(f["entity"]))
                }
                if about:
                    cases.append(("generated", a, f, about))
        for which in ("hand_written", "generated"):
            mine = [c for c in cases if c[0] == which]
            table: dict[str, Any] = {"cases": len(mine)}
            for budget in BUDGETS:
                for links in (True, False):
                    got = [shown(a, f, ls, max_chars=budget, links=links) for _, a, f, ls in mine]
                    k = sum(x is True for x in got)
                    table[f"{'links_and_words' if links else 'words_only'}_{budget}"] = {
                        "found": k, "recall": round(k / len(mine), 3), "ci95": evals.wilson(k, len(mine)), "not_sent": sum(x is None for x in got),
                    }  # fmt: skip
            out[which] = table
    return out


def names(entity: str) -> list[str]:
    words = entity.split()
    return [entity, *([" ".join(words[:2])] if len(words) > 2 else [])]


def bears(correct: str, text: str, when: Any) -> bool:
    if not any(c.isdigit() for c in correct):
        return correct.lower() in text.lower()
    return any(evals.same_plain(m.value, text[m.start : m.end], correct) for m in v.find_all(text, when or passages.EPOCH))


# ── 2 and 3: readers without a model ──


class Reader:
    """Answers requests from the truth file, or makes something up."""

    name, model, price = "none", "no-model", (0.001, 0.001)  # it bills nothing

    def __init__(self, a: Analysis, faults: list[dict[str, Any]], labels: dict[str, Any], how: str, seed: int = 1) -> None:
        self.a, self.faults, self.labels, self.how, self.r = a, faults, labels, how, Random(seed)  # nosec B311
        self.requests = {r.text: r for r in reading.plan(a, passages.Library(a))}

    def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> llm.Answer:
        r = self.requests[text]
        fn = {"read": self.read, "pairs": self.pairs, "clash": self.clash}[r.purpose]
        return llm.Answer(fn(r), self.model, 0, 0)

    def answer(
        self, u: passages.Unit, words: str, kind: str, verdict: str, value: str, quotes: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return {"id": u.id, "words": words, "kind": kind, "verdict": verdict, "value": value, "quotes": quotes, "why": ""}

    def read(self, r: reading.Request) -> dict[str, Any]:
        b = r.batch
        assert b is not None
        by = {d: k for k, d in r.names.items()}
        lines = [(p, n, t) for p in b.passages for n, t in p.lines]
        out: list[dict[str, Any]] = []
        if self.how == "perfect":
            hit: set[str] = set()
            for i, f in enumerate(self.faults):
                if f["page"] != b.page or f["class"] not in ("contradicted", "stale", "unsupported"):
                    continue
                u = unit_for(self.a, f, b)
                if u is None:
                    continue
                kind = f.get("attr", "other") if f.get("attr") in passages.kinds() else "other"
                label = self.labels.get(str(i))
                quotes = []
                if label and label["source"] in by:
                    quotes = [{"source": by[label["source"]], "line": label["line"], "text": label["quote"]}]
                    if old := label.get("older"):
                        quotes += (
                            [{"source": by[old["source"]], "line": old["line"], "text": old["quote"]}]
                            if old["source"] in by
                            else []
                        )
                words = f["quote"].replace("&euro;", "€").replace("&amp;", "&")
                out.append(self.answer(u, words, kind, f["class"], label["value"] if label else "", quotes))
                hit.add(u.id)
            out += [self.answer(u, "", "other", "not_a_fact", "", []) for u in b.units if u.id not in hit]
            return {"answers": out}
        for u in b.units:
            for words, kind in page_values(u)[:4]:
                p, n, t = self.r.choice(lines) if lines else (None, 0, "")
                q = [{"source": by[p.doc], "line": n, "text": t}] if p else []
                if self.how == "invents":  # a value nobody wrote, and a sentence around it
                    value = {"value": "€91,234", "end": "3 March 2031"}.get(kind, "97 days")
                    q = [{"source": q[0]["source"], "line": n, "text": f"We agreed on {value} yesterday."}] if q else []
                elif self.how == "real_line_invented_value":
                    value = "€91,234"
                elif self.how == "swapped_lines":
                    good = [(x, m, s) for x, m, s in lines if v.find_all(s, passages.EPOCH)]
                    x, m, s = self.r.choice(good) if good else (p, n, t)
                    q = [{"source": by[x.doc], "line": m + 3, "text": s}] if x else []
                    value = first_value(s)
                elif self.how in ("random_real_line", "same_type_of_value"):
                    want = {m.value.kind for m in v.find_all(words, passages.EPOCH)}
                    good = [
                        (x, m, s, y)
                        for x, m, s in lines
                        for y in v.find_all(s, passages.EPOCH)
                        if self.how == "random_real_line" or y.value.kind in want
                    ]
                    if not good:
                        continue
                    x, m, s, y = self.r.choice(good)
                    q, value = [{"source": by[x.doc], "line": m, "text": s}], s[y.start : y.end]
                elif self.how == "another_clients_line_in_a_linked_passage":
                    made = self.linked(b, u, words)
                    if made is None:
                        continue
                    x, m, s, y = made
                    q, value = [{"source": by[x.doc], "line": m, "text": s}], s[y.start : y.end]
                elif self.how == "part_of_a_number":
                    good = [
                        (x, m, s, y)
                        for x, m, s in lines
                        if x.links & u.subjects
                        for y in v.find_all(s, passages.EPOCH)
                        if len(verify.digits(s[y.start : y.end])) > 2
                    ]
                    if not good:
                        continue
                    x, m, s, y = self.r.choice(good)
                    q, value = [{"source": by[x.doc], "line": m, "text": s}], re.sub(r"^[^0-9]*[0-9]", "", s[y.start : y.end])
                elif self.how == "another_client":
                    far = [
                        (x, m, s, y)
                        for x, m, s in self.others(b, u)
                        for y in v.find_all(s, passages.EPOCH)
                        if x.doc in by and y.value.kind in {z.value.kind for z in v.find_all(words, passages.EPOCH)}
                    ]
                    if not far:
                        continue
                    x, m, s, y = self.r.choice(far)
                    q, value = [{"source": by[x.doc], "line": m, "text": s}], s[y.start : y.end]
                elif self.how == "all_unsupported":
                    out.append(self.answer(u, words, kind, "unsupported", "", []))
                    continue
                elif self.how == "all_supported":
                    out.append(self.answer(u, words, kind, "supported", words, q))
                    continue
                elif self.how == "supported_by_any_line_with_the_figures":
                    out += self.hostile(b, u, words, kind, by)
                    continue
                else:
                    raise ValueError(self.how)
                out.append(self.answer(u, words, kind, "contradicted", value, q))
        return {"answers": out}

    def linked(self, b: passages.Batch, u: passages.Unit, words: str) -> Any:
        """A value of the same type on a line that names only other clients, in a passage that also names ours."""
        want = {z.value.kind for z in v.find_all(words, passages.EPOCH)}
        found = []
        for p in b.passages:
            if not p.links & u.subjects:
                continue
            for n, t in p.lines:
                fam = {x for x in passages.families(self.a, self.a.registry.mentions(t)) if not x.startswith("person:")}
                if fam and not fam & u.subjects:
                    found += [(p, n, t, y) for y in v.find_all(t, passages.EPOCH) if y.value.kind in want]
        return self.r.choice(found) if found else None

    def hostile(self, b: passages.Batch, u: passages.Unit, words: str, kind: str, by: dict[str, str]) -> list[dict[str, Any]]:
        """ "Supported", quoting any line about the subject that holds the words, their last digits, or one of their words."""
        tries = [words, *re.findall(r"\d[\d.,]*\d|\d", words), *re.findall(r"[A-Za-z]{3,}", words)]
        tries += [w[i:] for w in re.findall(r"\d+", words) for i in range(1, len(w))]
        for w in tries:
            for p in b.passages:
                if not p.links & u.subjects:
                    continue
                for n, t in p.lines:
                    if verify.plain(w) in verify.plain(t):
                        return [
                            self.answer(u, w, k, "supported", w, [{"source": by[p.doc], "line": n, "text": t}])
                            for k in (kind, "other")
                        ]
        return []

    def others(self, b: passages.Batch, u: passages.Unit) -> list[tuple[passages.Passage, int, str]]:
        return [(p, n, t) for p in b.passages if not p.links & u.subjects for n, t in p.lines]

    def pairs(self, r: reading.Request) -> dict[str, Any]:
        out = []
        dup = {frozenset({f["page"], f["related"]}) for f in self.faults if f["class"] == "duplicate_entity"}
        for k, (x, y) in r.pairs.items():
            yes = self.how != "perfect" or frozenset({x.path, y.path}) in dup
            quotes = [
                {"page": s, "line": ls[0][0], "text": ls[0][1]}
                for s, d in (("A", x), ("B", y))
                if (ls := reading._page_lines(d, passages.Names(self.a)))
            ]
            out.append({"pair": k, "same": "yes" if yes else "no", "quotes": quotes, "why": ""})
        return {"answers": out}

    def clash(self, r: reading.Request) -> dict[str, Any]:
        out = []
        if self.how == "perfect":
            for f in self.faults:
                if f["class"] != "pages_disagree":
                    continue
                sides = []
                for page, quote in ((f["page"], f["quote"]), (f["related"], f.get("quote_related", ""))):
                    sides.append(next((k for k, u in r.units.items() if u.page == page and u.span(quote)), None))
                if all(sides):
                    out.append(
                        {
                            "a": sides[0],
                            "b": sides[1],
                            "words_a": f["quote"],
                            "words_b": f["quote_related"],
                            "kind": f.get("attr", "other"),
                        }
                    )
        else:
            ks = list(r.units)
            for k in ks[:6]:
                for m in ks[:6]:
                    if r.units[k].page < r.units[m].page and page_values(r.units[k]) and page_values(r.units[m]):
                        wa, kind = page_values(r.units[k])[0]
                        out.append({"a": k, "b": m, "words_a": wa, "words_b": page_values(r.units[m])[0][0], "kind": kind})
        return {"conflicts": out}


def page_values(u: passages.Unit) -> list[tuple[str, str]]:
    out = []
    for s in u.parts:
        for m in v.find_all(s.text, passages.EPOCH):
            kind = {"money": "value", "date": "end", "duration": "notice", "percent": "commission", "count": "count"}.get(
                m.value.kind, "other"
            )
            out.append((s.text[m.start : m.end], kind))
    return out


def first_value(s: str) -> str:
    got = v.find_all(s, passages.EPOCH)
    return s[got[0].start : got[0].end] if got else s


def run(how: str, rules: bool = False) -> dict[str, Any]:
    kept = gone = asked_before = asked_after = 0
    per: dict[str, Counter[str]] = {c: Counter() for c in evals.check.CLASSES}
    asked = dropped = answers = questions = 0
    whys: Counter[str] = Counter()
    detail: list[dict[str, Any]] = []
    for folder in sorted(p for p in HAND.glob("*/") if (p / "truth.json").exists()):
        a = workspace.analyse(folder)
        faults = truth_of(folder)
        a = workspace.visible(a, "internal")
        before = {f.key for f in a.findings}
        _, res = reading.read(a, llm.Client(Reader(a, faults, LABELS.get(folder.name, {}), how), None, max_usd=1000.0))
        fs, qs = reading.merge(a, res, rules=rules)
        kept += len(before & {f.key for f in fs})
        gone += len(before - {f.key for f in fs})
        asked_before += len(a.questions)
        a.findings, a.questions = fs, qs
        raws = {p: d.raw for p, d in a.docs.items()}
        rows: list[dict[str, Any]] = []
        got = evals.score(evals.hits_of(a), {"faults": faults}, raws, rows, qs)
        detail += [{"workspace": folder.name, **x} for x in rows]
        for c, n in got["per"].items():
            per[c] += n
        asked += got["asked"]
        questions += len(qs)
        asked_after += len(qs)
        dropped += len(res.dropped)
        answers += len(res.readings) + len(res.dropped)
        whys.update(x.why for x in res.dropped)
        whys.update(f"question: {x.why}" for x in res.readings if x.verdict == "question")
    if "--details" in sys.argv:
        for x in detail:
            print(how, x)
    r = evals.rates(per)
    base = {"answers": answers, "dropped": dropped, "questions": questions}
    if rules and how != "perfect":
        return {**base, "findings_of_the_rules": kept + gone, "still_there": kept, "hidden": gone, "questions_of_the_rules": asked_before, "questions_now": asked_after, "findings_added": r["all"]["found"] + r["all"]["false_alarms"] - kept}  # fmt: skip
    if how != "perfect":
        return {
            **base,
            "false_alarms": r["all"]["false_alarms"],
            "hits_at_a_planted_place": r["all"]["found"],
            "why_not_believed": dict(whys.most_common(8)),
        }
    return {
        **base,
        **{
            c: {k: r[c][k] for k in ("faults", "found", "false_alarms", "recall", "precision")}
            for c in (*evals.check.CLASSES, "all")
        },
        "planted_faults_asked_about": asked,
        "why_not_believed": dict(whys.most_common(8)),
    }


LIARS = (
    "invents",
    "real_line_invented_value",
    "swapped_lines",
    "another_client",
    "another_clients_line_in_a_linked_passage",
    "part_of_a_number",
    "random_real_line",
    "same_type_of_value",
    "all_unsupported",
    "all_supported",
)


def main() -> None:
    os.environ.pop("FACTKEEPER_REPLAY_ONLY", None)  # the readers here are fakes in this process; CI sets it for the job
    out = {
        "what": "Measured without any model: not model results. Retrieval, the losses of verification with a perfect reader, and what lying readers get through.",
        "retrieval": retrieval(),
        "perfect_reader": run("perfect"),
        "perfect_reader_and_rules": run("perfect", rules=True),
        "liars": {how: run(how) for how in LIARS},
        "rules_next_to_a_liar": {
            how: run(how, rules=True)
            for how in ("all_supported", "supported_by_any_line_with_the_figures", "another_client", "same_type_of_value")
        },
    }
    if "--check" in sys.argv:
        want = json.loads(OUT.read_text(encoding="utf-8"))
        if json.loads(json.dumps(out)) != want:
            raise SystemExit("the numbers differ from docs/reading-check.json")
        print("matches docs/reading-check.json")
        return
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
