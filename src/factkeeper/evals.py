# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Score the checker against workspaces whose faults are known.

    python -m factkeeper.evals                 # dev seeds + the hand-written set -> evals/results/latest.json
    python -m factkeeper.evals --verify        # CI: the same numbers must come out again
    python -m factkeeper.evals --score FOLDER  # any folder in the format of evals/HOLDOUT_FORMAT.md
    python -m factkeeper.evals --model ...     # the same with a model reading, see model_evals.py

A finding is right when its class, its page and its place are right (for a claim: the span it points at overlaps
the faulty text; for a missing field: the field; for a pair: both pages). Everything else it reports is a false
alarm. The baseline is the cheap alternative: exact strings, with no understanding of values, time or wording.
"""

from __future__ import annotations

import argparse
import csv
import difflib
import html
import json
import math
import re
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import InvalidOperation
from pathlib import Path
from typing import Any

from factkeeper import check, propose, workspace
from factkeeper import lexicon as lx
from factkeeper import values as v
from factkeeper.extract import same_name
from factkeeper.ledger import amount
from factkeeper.paths import EVALS

CLAIM_CLASSES = ("contradicted", "stale", "unsupported", "pages_disagree")


@dataclass
class Hit:
    cls: str
    page: str
    spans: list[tuple[int, int]]
    attr: str = ""
    related: str = ""
    finding: check.Finding | None = None


def wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 3), round(min(1.0, c + h), 3)]


def hits_of(a: check.Analysis) -> list[Hit]:
    out = []
    for f in a.findings:
        spans = [(f.start, f.end)] + [(e.start, e.end) for e in f.evidence if e.relation == "also here"]
        out.append(Hit(f.cls, f.page, spans, f.attr, f.related[0] if f.related else "", f))
    return out


def fault_spans(fault: dict[str, Any], raw: str) -> list[tuple[int, int]]:
    q = fault.get("quote", "")
    if not q:
        return []
    variants = {q, q.replace("&", "&amp;").replace("€", "&euro;")}
    out = [(m.start(), m.end()) for x in variants for m in re.finditer(re.escape(x), raw)]
    if fault.get("line_has"):
        out = [
            (a, b)
            for a, b in out
            if fault["line_has"] in raw[raw.rfind("\n", 0, a) + 1 : (raw.find("\n", b) if raw.find("\n", b) >= 0 else len(raw))]
        ]
    return out


def matches(h: Hit, fault: dict[str, Any], raws: dict[str, str]) -> bool:
    if h.cls != fault["class"]:
        return False
    if h.cls in ("duplicate_entity", "pages_disagree"):
        if {h.page, h.related} != {fault["page"], fault["related"]}:
            return False
        if h.cls == "duplicate_entity":
            return True
        own = fault_spans(fault, raws.get(fault["page"], ""))
        other = fault_spans({"quote": fault.get("quote_related", "")}, raws.get(fault["related"], ""))
        here = own if h.page == fault["page"] else other
        return not here or any(a < e and s < b for a, b in h.spans for s, e in here)
    if h.page != fault["page"]:
        return False
    if h.cls == "missing_field":
        return bool(h.attr == fault["attr"])
    if h.cls == "orphan":
        return True
    return any(a < e and s < b for a, b in h.spans for s, e in fault_spans(fault, raws.get(h.page, "")))


def same_place(h: Hit, fault: dict[str, Any], raws: dict[str, str]) -> bool:
    return (
        any(a < e and s < b for a, b in h.spans for s, e in fault_spans(fault, raws.get(h.page, ""))) and h.page == fault["page"]
    )


def asked_about(fault: dict[str, Any], questions: list[check.Question], raws: dict[str, str]) -> bool:
    """A question to a person points at the faulty text: not a finding, but not silence either."""
    spans = fault_spans(fault, raws.get(fault["page"], ""))
    for q in questions:
        if q.page != fault["page"]:
            continue
        if q.claim is not None:
            if any(q.claim.start < e and s < q.claim.end for s, e in spans):
                return True
        elif fault["class"] in ("missing_field", "duplicate_entity"):
            if (fault["class"] == "missing_field") == bool(q.attr) and q.attr == fault.get("attr", ""):
                return True
        elif any(
            raws[q.page].count("\n", 0, s) + 1 == q.line
            and (not q.shown or q.shown in fault["quote"] or fault["quote"] in q.shown)
            for s, _ in spans
        ):
            return True
    return False


def score(
    hits: list[Hit],
    truth: dict[str, Any],
    raws: dict[str, str],
    detail: list[dict[str, Any]] | None = None,
    questions: list[check.Question] | None = None,
    analysis: check.Analysis | None = None,
) -> dict[str, Any]:
    faults = truth["faults"]
    used: set[int] = set()
    found: set[int] = set()
    pairs: list[tuple[int, int]] = []
    for i, f in enumerate(faults):
        for j, h in enumerate(hits):
            if j not in used and matches(h, f, raws):
                used.add(j)
                found.add(i)
                pairs.append((i, j))
                break
    per: dict[str, Counter[str]] = {c: Counter() for c in check.CLASSES}
    other_class = asked = 0
    for i, f in enumerate(faults):
        per[f["class"]]["tp" if i in found else "fn"] += 1
        if i not in found:
            asked += asked_about(f, questions or [], raws)
            near = [h.cls for h in hits if same_place(h, f, raws)]
            other_class += bool(near)
            if detail is not None:
                detail.append({"what": "missed", "seen_as": near, **f})
    for j, h in enumerate(hits):
        if j not in used:
            per[h.cls]["fp"] += 1
            if detail is not None:
                detail.append(
                    {
                        "what": "false alarm",
                        "class": h.cls,
                        "page": h.page,
                        "attr": h.attr,
                        "title": h.finding.title if h.finding else "",
                        "quote": h.finding.quote if h.finding else "",
                    }
                )
    fixes = {"asked": 0, "right": 0, "offered": 0, "written_right": 0, "refused": 0}
    for i, j in pairs:
        f, h = faults[i], hits[j]
        if f["class"] in ("contradicted", "stale") and f.get("correct") and h.finding is not None:
            fixes["asked"] += 1
            ok = h.finding.correct is not None and same_plain(h.finding.correct, h.finding.correct_shown, f["correct"])
            fixes["right"] += ok
            if analysis is not None:
                text, why = written(analysis, h.finding)
                if why:
                    fixes["refused"] += 1
                else:
                    fixes["offered"] += 1
                    well = says(text, f["correct"], bool(getattr(analysis.cfg, "day_first", True)))
                    fixes["written_right"] += well
                    if detail is not None and not well:
                        detail.append({"what": "wrongly written", "got": text, **f})
            if detail is not None and not ok:
                detail.append({"what": "wrong correction", "got": h.finding.correct_shown, **f})
    return {"per": per, "other_class": other_class, "fixes": fixes, "asked": asked}


# ── what would be on disk ──


def written(a: check.Analysis, f: check.Finding) -> tuple[str, str]:
    """(the text that would stand at the place after the correction is written, why there is no correction)"""
    options, why = propose.proposals(a, f)
    if not options or f.claim is None:
        return "", why or "no correction"
    p, raw = options[0], a.docs[options[0].path].raw
    here = [e for e in p.edits if f.start <= e.start and e.end <= f.end]
    new = propose.Proposal(p.id, p.label, p.path, here).apply(raw)
    text = new[f.start : len(new) - (len(raw) - f.end)]
    text = html.unescape(re.sub(r"<[^<>]*>", "", text))
    # the unit may stand outside the value: "Fee (TEUR): 48"
    return " ".join(re.sub(r"[*_`\u200b\ufeff]", "", text).split()), ""


_MONTH = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]


def says(text: str, want: str, day_first: bool) -> bool:
    """Does the text say what the truth file says? A second, simpler reader than the one that wrote the text."""
    t = text.lower().strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", want):
        y, mo, d = (int(x) for x in want.split("-"))
        if m := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t):
            return (int(m[1]), int(m[2]), int(m[3])) == (y, mo, d)
        if m := re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", t):
            a, b, c = int(m[1]), int(m[2]), int(m[3])
            if b > 12 or (not day_first and a <= 12):
                a, b = b, a
            return (c if c > 99 else 2000 + c, b, a) == (y, mo, d)
        nums = [int(x) for x in re.findall(r"\d+", t)]
        name = next((i for i, n in enumerate(_MONTH, 1) if re.search(rf"\b{n[:3]}(?:t|{n[3:]})?\b", t)), 0)
        years = [n for n in nums if n > 999] or [2000 + n for n in nums[-1:] if len(nums) > 1]
        return name == mo and (years == [y] or not years) and (d in nums or len([n for n in nums if n < 100]) == 0)
    number = re.search(r"\d+(?:[.,]\d+)*", want)
    if number and re.search(r"\d", t):
        n = v.parse_number(number.group(0))
        m = re.search(r"\d[\d.,'’ \u00a0\u202f]*\d|\d", t)
        got = v.parse_number(m.group(0)) if m else None
        if n is None or got is None or m is None:
            return False
        tail = re.match(r"\s?(k|m|t|mio|mn|tsd|thousand|million)(?=eur|€|\b)", t[m.end() :])
        if tail:
            got = v.parse_number(m.group(0), tail[1] if tail[1] in v._MULT else "k") or got
            got *= 1_000_000 if tail[1] in ("m", "mio", "mn", "million") else 1000
        per = re.search(r"(?:/|per |a )\s?(month|mo|year|yr|annum)", t[m.end() :])
        same = {
            n,
            *([n / 12, n * 12] if per else []),
            *([n * 30, n / 30, n * 7, n / 7] if re.search(r"day|week|month", t) else []),
        }
        return any(abs(got - x) <= (1 if per else 0) for x in same)
    if number:
        return any(v.parse_words(m.group(0)) == v.parse_number(number.group(0)) for m in re.finditer(v.WORD_NUMBER, t))
    if "exclusive" in want.lower():
        return "exclusive" in t and t.startswith(("non", "not")) == want.lower().startswith("non")
    if same_name(text, want) or t == want.lower():
        return True
    said, told = lx.status_of(text), lx.status_of(want)
    return (bool(said) and said == (told or want)) or (lx.regions(text) or (0, 0, ""))[2] == (lx.regions(want) or (0, 0, "-"))[2]


def same_plain(value: v.Value, shown: str, want: str) -> bool:
    """The correction against the truth file's plain text ('2026-03-01', '48000', 'Jonas Keller')."""
    if isinstance(value, v.DateRange):
        try:
            d = date.fromisoformat(want)
        except ValueError:
            return False
        return value.lo <= d <= value.hi
    if isinstance(value, v.Text):
        if value.of == "person":
            return same_name(shown, want)
        if value.of == "status":
            return value.norm == (lx.status_of(want) or want)
        return (
            value.norm in (want.lower(), (lx.regions(want) or (0, 0, ""))[2], lx.role_norm(want))
            or shown.lower() == want.lower()
            or ((value.norm == "no") == want.lower().startswith("non") and value.norm in ("yes", "no"))
        )
    m = re.search(r"\d+(?:[.,]\d+)*", want)
    if m is None:
        return False
    try:
        n = v.parse_number(m.group(0))
    except InvalidOperation:
        return False
    if n is None:
        return False
    if isinstance(value, v.Money):
        return (
            abs(value.amount - n) <= value.tol
            or (value.period == "year" and abs(value.amount - 12 * n) <= 12)
            or (value.period == "month" and abs(12 * value.amount - n) <= 12)
        )
    if isinstance(value, v.Duration):
        return abs(value.days - n) <= 2
    return value.n == n


def rates(per: dict[str, Counter[str]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    total: Counter[str] = Counter()
    for c in check.CLASSES:
        n = per[c]
        total += n
        out[c] = _row(n)
    out["all"] = _row(total)
    return out


def _row(n: Counter[str]) -> dict[str, Any]:
    tp, fp, fn = n["tp"], n["fp"], n["fn"]
    p, r = tp / (tp + fp) if tp + fp else None, tp / (tp + fn) if tp + fn else None
    return {
        "faults": tp + fn, "found": tp, "missed": fn, "false_alarms": fp,
        "precision": round(p, 3) if p is not None else None, "precision_ci95": wilson(tp, tp + fp),
        "recall": round(r, 3) if r is not None else None, "recall_ci95": wilson(tp, tp + fn),
    }  # fmt: skip


# ── the naive baseline ─────────────────────────────────────────────────────────────────────────

_TOKEN = re.compile(r"(?:€|EUR|\$|£)?\s?\d[\d.,]*(?:k|%)?|\d{4}-\d{2}-\d{2}", re.I)


def baseline(root: Path) -> list[Hit]:
    """What a script of an afternoon would do: look each number of a page up in the sources as a string."""
    docs, _, _ = workspace.load(root)
    pages = [d for d in docs.values() if d.role == "page"]
    sources = "\n".join(d.raw for d in docs.values() if d.role == "source")
    squashed = re.sub(r"\s+", " ", sources)
    out: list[Hit] = []
    titles: dict[str, str] = {}
    for d in sorted(pages, key=lambda x: x.path):
        for s in d.statements:
            if s.front and s.label in ("updated", "id", "type", "access", "source_of_truth", "client", "title"):
                continue
            for m in _TOKEN.finditer(s.text):
                tok = m.group(0).strip(" .,")
                if len(re.sub(r"\D", "", tok)) >= 2 and tok not in squashed:
                    out.append(Hit("contradicted", d.path, [s.piece.raw_span(m.start(), max(m.start() + 1, m.end()))]))
        if d.meta.get("type") in ("client", "deal"):
            need = {"client": ("owner", "status", "contact"), "deal": ("value", "start", "end", "owner", "status")}[
                d.meta["type"]
            ]
            low = d.raw.lower()
            out += [Hit("missing_field", d.path, [], a) for a in need if a not in low]
        t = d.title.lower().strip()
        if t in titles:
            out.append(Hit("duplicate_entity", d.path, [], "", titles[t]))
        titles[t] = d.path
        name = d.path.rsplit("/", 1)[-1]
        if not any(name in o.raw for o in pages if o is not d) and "index" not in name:
            out.append(Hit("orphan", d.path, []))
    return out


_WORDS = {
    "value": r"fee|price|worth|value|total|amount|€|eur\b", "end": r"\bend|expir|until|runs? (?:to|till)|through", "start": r"\bstart|begin|from\b|effective|commenc", "notice": r"notice",
    "payment_terms": r"payment|payable|invoice|net \d", "launch": r"launch|premier|live|on air", "delivery": r"deliver|master", "signed": r"sign", "commission": r"commission|share",
    "discount": r"discount", "bonus": r"bonus", "deposit": r"deposit", "term": r"\bterm\b",
}  # fmt: skip
_OF = {
    "value": "money", "bonus": "money", "deposit": "money", "end": "date", "start": "date", "launch": "date", "delivery": "date", "signed": "date",
    "notice": "duration", "payment_terms": "duration", "term": "duration", "commission": "percent", "discount": "percent",
}  # fmt: skip


def fair_baseline(a: check.Analysis) -> list[Hit]:
    """A fairer one, as the audit asked for: it may use this tool's readers of documents and values, and looks, for each
    value of a page, at the newest source that names the client and has a word for the same kind of fact. No entities, no
    wording (offers, denials), no timeline."""
    rows = []
    for d in a.sources():
        low = d.raw.lower()
        for s in d.statements:
            got = [m.value for m in v.find_all(s.text, d.when or date(2026, 1, 1))]
            if got:
                rows.append((d.when or date(1970, 1, 1), low, f"{s.label} {s.text}".lower(), got))
    out: list[Hit] = []
    for d in a.pages():
        for s in d.statements:
            if s.front and s.label in ("updated", "id", "type", "access", "client", "title", "aliases"):
                continue
            about = s.key or d.meta.get("client") or d.meta.get("account") or d.title
            names = [
                w.lower()
                for w in re.findall(r"[^\W\d_]{4,}", about)
                if w.lower() not in ("deal", "page", "client", "notes", "contract", "with")
            ]
            for m in v.find_all(s.text, d.when or date(2026, 1, 1)) if names else []:
                near = f"{s.label} {s.text[max(0, m.start - 45) : m.end + 25]}".lower()
                attr = next((k for k, rx in _WORDS.items() if _OF[k] == m.value.kind and re.search(rx, near)), "")
                same_kind = [
                    (w, x)
                    for w, low, text, got in rows
                    if attr
                    and names[0] in low
                    and re.search(_WORDS[attr], text)
                    and not re.search(r"\?|propos|offer|would|could|might|draft|not ", text)
                    for x in got
                    if x.kind == m.value.kind
                ]
                if not same_kind:
                    continue
                newest = max(w for w, _ in same_kind)
                eq = [(w, check.same(a.registry, m.value, x) is True) for w, x in same_kind]
                if any(ok for w, ok in eq if w == newest):
                    continue
                cls = "stale" if any(ok for _, ok in eq) else "contradicted"
                if cls == "contradicted" or sum(w == newest for w, _ in eq) == 1:
                    out.append(Hit(cls, d.path, [s.piece.raw_span(m.start, max(m.start + 1, m.end))]))
        need = {"client": ("owner", "status", "contact"), "deal": ("value", "start", "end", "owner", "status")}.get(
            d.meta.get("type", ""), ()
        )
        words = {"owner": "owner|lead|manager|handled", "status": "status|stage|active|signed|paused|ended", "contact": "contact|their side|speak to", "value": "value|fee|price|worth|total|€|eur", "start": "start|begin|from|term", "end": "end|expir|until|term"}  # fmt: skip
        out += [Hit("missing_field", d.path, [], x) for x in need if not re.search(words[x], d.raw.lower())]
        stem = d.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        linked = any(stem in o.raw.lower() or d.title.lower() in o.raw.lower() for o in a.pages() if o is not d)
        if not linked and stem not in ("index", "readme", "home"):
            out.append(Hit("orphan", d.path, []))
    ps = a.pages()
    for i, x in enumerate(ps):
        for y in ps[i + 1 :]:
            if (
                x.meta.get("type") == y.meta.get("type")
                and difflib.SequenceMatcher(None, x.title.lower(), y.title.lower()).ratio() >= 0.88
            ):
                out.append(Hit("duplicate_entity", y.path, [], "", x.path))
    return out


# ── running ────────────────────────────────────────────────────────────────────────────────────


def evaluate(root: Path, truth: dict[str, Any], detail: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    workspace.CACHE.items.clear()
    a = workspace.analyse(root)
    ms = (time.perf_counter() - t0) * 1000
    raws = {p: d.raw for p, d in a.docs.items()}
    unknown = [f for f in truth["faults"] if f["class"] not in check.CLASSES]
    if unknown:
        raise SystemExit(f"unknown class in truth: {unknown[0]['class']!r}; use {', '.join(check.CLASSES)}")
    got = score(hits_of(a), truth, raws, detail, a.questions, a)
    base = score(baseline(root), truth, raws)
    fair = score(fair_baseline(a), truth, raws)
    judged = Counter(x.verdict for x in a.verdicts)
    flagged = sum(judged[k] for k in ("contradicted", "stale", "unsupported"))
    return {
        "got": got,
        "base": base,
        "fair": fair,
        "ms": ms,
        "files": len(a.docs),
        "judged": judged,
        "questions": len(a.questions),
        "flagged": flagged,
        "checked": sum(judged.values()) - judged["not_checked"],
    }


def pool(runs: list[dict[str, Any]], which: str) -> dict[str, Any]:
    per: dict[str, Counter[str]] = defaultdict(Counter)
    fixes: Counter[str] = Counter()
    other = 0
    for x in runs:
        for c, n in x[which]["per"].items():
            per[c] += n
        fixes.update(x[which]["fixes"])
        other += x[which]["other_class"]
    out: dict[str, Any] = {"classes": rates({c: per[c] for c in check.CLASSES}), "right_place_other_class": other}
    if which not in ("base", "fair"):
        out["missed_but_asked_about"] = sum(x[which]["asked"] for x in runs)
        out["corrections"] = {
            "compared": fixes["asked"], "right": fixes["right"], "ci95": wilson(fixes["right"], fixes["asked"]),
            "offered": fixes["offered"], "written_right": fixes["written_right"], "refused": fixes["refused"],
        }  # fmt: skip
    return out


def summary(runs: list[dict[str, Any]]) -> dict[str, Any]:
    judged: Counter[str] = Counter()
    for x in runs:
        judged += x["judged"]
    return {
        "workspaces": len(runs), "files": sum(x["files"] for x in runs), "page_claims": sum(judged.values()),
        "verdicts": dict(sorted(judged.items())), "questions_for_a_person": sum(x["questions"] for x in runs),
        "factkeeper": pool(runs, "got"), "baseline": pool(runs, "base"), "fair_baseline": pool(runs, "fair"),
        "cost": {"model_calls": 0, "usd": 0, "note": "rules only"},
    }  # fmt: skip


def latency(runs: list[dict[str, Any]]) -> dict[str, float]:
    ms = sorted(x["ms"] for x in runs)
    per_file = sorted(x["ms"] / max(1, x["files"]) for x in runs)
    return {
        "median_ms_per_workspace": round(statistics.median(ms)),
        "max_ms": round(ms[-1]),
        "median_ms_per_file": round(statistics.median(per_file), 1),
    }


def read_truth(folder: Path) -> dict[str, Any]:
    t = json.loads((folder / "truth.json").read_text(encoding="utf-8"))
    if not isinstance(t.get("faults"), list):
        raise SystemExit("truth.json needs a list called 'faults'")
    for i, f in enumerate(t["faults"]):
        for k in (
            "class",
            "page",
            *(("related",) if f.get("class") in ("duplicate_entity", "pages_disagree") else ()),
            *(("attr",) if f.get("class") == "missing_field" else ()),
        ):
            if not f.get(k):
                raise SystemExit(f"truth.json: fault {i} has no {k!r}")
        if f["class"] in CLAIM_CLASSES:
            if not f.get("quote"):
                raise SystemExit(f"truth.json: fault {i} ({f['class']}) needs a 'quote' copied from the page")
            raw = (folder / f["page"]).read_text(encoding="utf-8")
            if not fault_spans(f, raw):
                raise SystemExit(f"truth.json: fault {i}: the quote {f['quote']!r} is not in {f['page']}")
    out: dict[str, Any] = t
    return out


def seeds() -> list[int]:
    return [int(x) for x in json.loads((EVALS / "dev" / "seeds.json").read_text(encoding="utf-8"))["seeds"]]


def run_dev(detail: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    from factkeeper.synth import world

    synth: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        for s in seeds():
            root = Path(tmp) / str(s)
            truth = world.generate(s, root)
            rows: list[dict[str, Any]] = []
            synth.append(evaluate(root, truth, rows))
            if detail is not None:
                detail += [{"seed": s, **x} for x in rows]
    hand = []
    for folder in sorted((EVALS / "handwritten").glob("*/")):
        if (folder / "truth.json").exists():
            rows = []
            hand.append(evaluate(folder, read_truth(folder), rows))
            if detail is not None:
                detail += [{"seed": folder.name, **x} for x in rows]
    res = {"dev_synthetic": {"seeds": seeds(), **summary(synth)}, "dev_handwritten": summary(hand)}
    return res, {"dev_synthetic": latency(synth), "dev_handwritten": latency(hand) if hand else {}}


def _n(n: float | None) -> str:
    return "  -  " if n is None else f"{n:.3f}"


def table(s: dict[str, Any]) -> str:
    lines = [f"{'class':18} {'faults':>6} {'found':>6} {'recall':>7} {'false':>6} {'prec.':>6}   baseline recall / prec."]
    for c in (*check.CLASSES, "all"):
        x, b = s["factkeeper"]["classes"][c], s["baseline"]["classes"][c]
        lines.append(
            f"{c:18} {x['faults']:6} {x['found']:6} {_n(x['recall']):>7} {x['false_alarms']:6} {_n(x['precision']):>6}   {_n(b['recall'])} / {_n(b['precision'])}"
        )
    fair = s["fair_baseline"]["classes"]["all"]
    lines.append(f"fairer baseline: {fair['found']} of {fair['faults']}, {fair['false_alarms']} false alarms")
    fixes = s["factkeeper"]["corrections"]
    lines.append(
        f"corrections: value right {fixes['right']} of {fixes['compared']}; offered {fixes['offered']}, written right {fixes['written_right']}, refused {fixes['refused']}; questions left to a person: {s['questions_for_a_person']}; page claims: {s['page_claims']}"
    )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Score factkeeper on workspaces with known faults (rules only).")
    ap.add_argument("--verify", action="store_true", help="fail when the numbers differ from evals/results/latest.json")
    ap.add_argument("--score", type=Path, help="score an outside folder (evals/HOLDOUT_FORMAT.md)")
    ap.add_argument("--out", type=Path, help="with --score: write the result here as JSON")
    ap.add_argument("--details", type=Path, help="write every miss and false alarm as CSV")
    ap.add_argument("--model", action="store_true", help="with a model reading (costs money; see --estimate and --probe first)")
    ap.add_argument("--estimate", action="store_true", help="with --model: what a full run would cost, without a call")
    ap.add_argument(
        "--probe", type=int, default=0, metavar="N", help="with --model: read N pages and project the cost of a full run"
    )
    ap.add_argument("--max-usd", type=amount, default=1.0, dest="max_usd", help="with --model: never spend more than this")
    ap.add_argument("--partial", action="store_true", help="with --model: read what fits under the cap")
    ap.add_argument("--replay-only", action="store_true", help="with --model: only answers already recorded")
    ap.add_argument("--no-strong", action="store_true", help="with --model: never ask the stronger model")
    ap.add_argument("--cassette", type=Path, help="with --model: where answers are kept (evals/llm_cache)")
    a = ap.parse_args()
    if a.model:
        from factkeeper import model_evals

        raise SystemExit(model_evals.main(a))
    detail: list[dict[str, Any]] = []
    if a.score:
        folders = [a.score] if (a.score / "truth.json").exists() else sorted(p.parent for p in a.score.glob("*/truth.json"))
        if not folders:
            raise SystemExit(f"no truth.json in {a.score} or one level below")
        runs = [evaluate(f, read_truth(f), detail) for f in folders]
        res: dict[str, Any] = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "folders": [f.name for f in folders],
            **summary(runs),
            "latency": latency(runs),
        }
        print(table(res))
        if a.out:
            a.out.write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    else:
        nums, lat = run_dev(detail)
        latest = EVALS / "results" / "latest.json"
        if a.verify:
            want = json.loads(latest.read_text(encoding="utf-8"))
            got = json.loads(json.dumps(nums))
            diff = [k for k in got if got[k] != want.get(k)]
            if diff:
                raise SystemExit(f"numbers differ from {latest.name} in: {', '.join(diff)} (re-run the evals)")
            print("evals match", latest.name)
            return
        res = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "mode": "rules only", **nums, "latency": lat}
        latest.parent.mkdir(parents=True, exist_ok=True)
        latest.write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        for name in ("dev_synthetic", "dev_handwritten"):
            print(f"\n{name}  ({res[name]['workspaces']} workspaces, {res[name]['files']} files)")
            print(table(res[name]))
        print("latency:", lat, "\n->", latest)
    if a.details:
        keys = sorted({k for x in detail for k in x})
        with a.details.open("w", encoding="utf-8", newline="") as fh:
            wr = csv.DictWriter(fh, keys)
            wr.writeheader()
            wr.writerows(detail)


if __name__ == "__main__":
    main()
