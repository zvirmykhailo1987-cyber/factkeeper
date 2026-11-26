# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Which question first? Questions about one fact are one group, and groups are put in the order a person should look.

Points are given for what the question already knows (a source that disagrees says more than a source that was not
found), for what a wrong answer would cost (money, deadlines and people before the number of episodes), for how many
pages say it, and for how soon a date comes. No question is ever left out: the rest is further down the same list.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from factkeeper import values as v
from factkeeper.check import Analysis, Question
from factkeeper.entities import page_kind

FIRST = 10  # groups shown open
TOPIC = {"disputed": 60, "reading": 40, "unclear": 15, "no_source": 0}
COST = {
    "value": 30, "rate": 28, "end": 30, "notice": 26, "notice_by": 30, "renewal": 26, "payment_terms": 22, "payment_due": 26, "start": 16, "kill_fee": 20, "penalty": 20, "deposit": 16, "bonus": 16, "commission": 18, "discount": 14,
    "exclusivity": 20, "territory": 16, "status": 22, "owner": 16, "contact": 16, "signatory": 10, "delivery": 24, "launch": 20, "term": 20, "budget": 14, "role": 6, "producer": 8, "decided_on": 6, "decided_by": 6, "signed": 8,
}  # fmt: skip
PAGE = {"deal": 14, "org": 12, "decision": 6, "person": 4}
SOON_DAYS = 120


@dataclass
class Group:
    """Questions that one look at the sources answers."""

    title: str
    topic: str
    questions: list[Question]
    score: float
    why: list[str] = field(default_factory=list)  # what put it where it is, in words


def points(a: Analysis, q: Question, today: date | None) -> tuple[float, list[str]]:
    why: list[str] = []
    score = float(TOPIC.get(q.topic, 10))
    if q.topic == "disputed":
        why.append("the sources do not agree")
    elif q.topic == "reading":
        why.append("a model read something")
    if q.evidence:
        score += 25
        why.append("a source is quoted")
    attr = q.attr.split(":")[0]
    cost = COST.get(attr, 8 if attr == "count" else 4)
    score += cost
    if cost >= 20:
        why.append("money, a deadline or the state of a deal")
    doc = a.docs.get(q.page)
    if doc is not None:
        score += PAGE.get(page_kind(doc), 0)
    said = q.claim.value if q.claim is not None else None
    if (
        isinstance(said, v.DateRange)
        and today is not None
        and attr in ("end", "renewal", "notice_by", "delivery", "launch", "payment_due")
    ):
        days = (said.lo - today).days
        if 0 <= days <= SOON_DAYS:
            score += 25 * (1 - days / SOON_DAYS) + 10
            why.append(f"{days} days away")
        elif days < -200:
            score -= 12  # long past: nobody is waiting for it
    if isinstance(said, v.Money) and said.amount >= 10_000:
        score += 8
    return score, why


def groups(a: Analysis, questions: list[Question], today: date | None = None) -> list[Group]:
    """One group for one fact of one subject, however many pages say it; statements without a source are grouped by page,
    because a person goes through such a page once."""
    got: dict[tuple[str, ...], list[Question]] = defaultdict(list)
    for q in questions:
        if q.topic == "no_source" and COST.get(q.attr.split(":")[0], 0) < 20:
            got["page", q.page].append(q)
        elif q.entity and q.attr and not q.attr.startswith("other"):
            got["fact", a.registry.family(q.entity) if q.entity in a.registry.entities else q.entity, q.attr].append(q)
        else:
            got["one", q.page, str(q.line), q.attr, q.shown].append(q)
    out = []
    for key, qs in got.items():
        scored = sorted(((points(a, q, today), q) for q in qs), key=lambda x: (-x[0][0], x[1].page, x[1].line))
        (top, why), first = scored[0]
        pages = len({q.page for q in qs})
        if key[0] == "fact" and pages > 1:
            top += 6 * min(4, pages - 1)
            why = [*why, f"on {pages} pages"]
        if key[0] == "page":
            top += min(6, len(qs) - 1)
        out.append(Group(_title(a, key, first, len(qs)), first.topic, [q for _, q in scored], round(top, 2), why))
    out.sort(key=lambda g: (-g.score, g.questions[0].page, g.questions[0].line))
    return out


def _title(a: Analysis, key: tuple[str, ...], q: Question, n: int) -> str:
    from factkeeper import lexicon as lx

    doc = a.docs.get(q.page)
    if key[0] == "page" and n > 1:
        return f"{doc.title if doc else q.page}: {n} statements without a source"
    e = a.registry.entities.get(q.entity)
    name = e.name if e else doc.title if doc else q.page
    what = lx.name_of(q.attr) if q.attr else ""
    return " ".join(f"{name}: {what} {' '.join(q.shown.split())[:60]}".split())
