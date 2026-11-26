# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The weekly page: what was done, what comes next, what still conflicts. One page, no invented numbers.

The shareable report never contains anything confidential: not the text, not the title, not a count that would give it
away. Time saved is only what people logged themselves, and the page says so when nobody did.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from factkeeper import check, triage, values
from factkeeper import lexicon as lx
from factkeeper.service import Desk, User

NEXT, CONFLICTS, DUE = 8, 6, 6
DUE_DAYS = 45


def weekly(desk: Desk, audience: str = "internal", week_end: date | None = None) -> dict[str, Any]:
    """``audience``: public or internal. There is no confidential report on purpose."""
    if audience not in ("public", "internal"):
        raise ValueError("the report is for 'public' or 'internal' readers")
    user = User("report", audience, False)
    a = desk.view(user)
    real_today = desk.clock().date()
    end = week_end or real_today
    start = end - timedelta(days=6)

    def in_week(at: str) -> bool:
        return start <= datetime.fromisoformat(at).date() <= end

    rows = desk.audit(user, 1000)  # only what these readers may see, by the level of every file it mentions
    decided = [d for d in desk.decisions(user) if in_week(d["at"])]
    reverts = [r for r in rows if r.action == "revert" and in_week(r.at)]
    added = [r for r in rows if r.action in ("add", "import") and in_week(r.at) and r.subject in a.docs]
    keys = {d["key"] for d in decided}
    mins = [m for m in desk.store.minutes() if in_week(m["at"]) and m["key"] in keys]
    open_ = desk.findings(user)
    conflicts: list[dict[str, Any]] = [
        {"title": f.title, "page": f.page, "line": f.line, "why": f.detail, "key": f.key}
        for f in open_
        if f.cls == "pages_disagree"
    ] + [
        {
            "title": _question_title(a, q),
            "page": q.page,
            "line": q.line,
            "why": q.why[0].upper() + q.why[1:] + ".",
            "key": q.key,
        }
        for g in triage.groups(a, desk.questions(user), desk.today)
        for q in g.questions[:1]
    ]
    todo = [f for f in open_ if f.cls != "pages_disagree"]
    s = desk.summary(user)
    return {
        "title": desk.cfg.title or "Knowledge base", "audience": audience, "from": start.isoformat(), "to": end.isoformat(),
        "done": [{"title": d["finding"].get("title", ""), "page": d["finding"].get("page", ""), "status": d["status"], "by": d["actor"], "reason": d["reason"]} for d in decided],
        "reverted": [{"title": r.data.get("reason", "") or "no reason given", "page": r.data.get("page", ""), "by": r.actor} for r in reverts],
        "added": [r.subject for r in added],
        "next": [{"title": f.title, "class": f.cls, "page": f.page, "line": f.line, "key": f.key} for f in todo[:NEXT]], "next_more": max(0, len(todo) - NEXT),
        "conflicts": conflicts[:CONFLICTS], "conflicts_more": max(0, len(conflicts) - CONFLICTS),
        "due": _due(desk, user), "numbers": {k: s[k] for k in ("pages", "sources", "claims", "supported", "open", "questions")},
        "time": {"logged": len(mins), "saved": round(sum(m["by_hand"] - m["spent"] for m in mins), 1), "by_hand": round(sum(m["by_hand"] for m in mins), 1), "spent": round(sum(m["spent"] for m in mins), 1)},
        "log_head": desk.store.verify()["head"][:16],
    }  # fmt: skip


def _question_title(a: check.Analysis, q: check.Question) -> str:
    e = a.registry.entities.get(q.entity)
    return f"{e.name if e else q.entity}: {lx.name_of(q.attr)} {q.shown}".strip()


def _due(desk: Desk, user: User) -> list[dict[str, str]]:
    """Dates the sources give for the coming weeks: ends, notice deadlines, deliveries, launches."""
    a, today = desk.view(user), desk.today
    out = []
    for (eid, attr), f in a.facts.items():
        if attr not in ("end", "notice_by", "renewal", "delivery", "launch", "payment_due") or f.current is None or f.disputed:
            continue
        val = f.current.value
        if (
            not isinstance(val, values.DateRange)
            or not today <= val.lo <= today + timedelta(days=DUE_DAYS)
            or not user.may_read(a.docs[f.current.doc].access)
        ):
            continue
        st = a.facts.get((eid, "status"))
        if (
            st is not None
            and st.current is not None
            and isinstance(st.current.value, values.Text)
            and st.current.value.norm in ("ended", "lost")
        ):
            continue
        e = a.registry.entities.get(eid)
        out.append(
            {
                "date": val.lo.isoformat(),
                "what": lx.name_of(attr),
                "entity": e.name if e else eid,
                "source": f"{f.current.doc}:{f.current.line}",
            }
        )
    return sorted(out, key=lambda x: (x["date"], x["entity"]))[:DUE]


def markdown(r: dict[str, Any]) -> str:
    n = r["numbers"]
    out = [
        f"# {r['title']}: week of {r['from']} to {r['to']}",
        "",
        f"{n['supported']} of {n['claims']} checked statements hold · {n['open']} open findings · {n['questions']} questions for a person",
        "",
        "## Done",
        "",
    ]
    out += [
        f"- {'Corrected' if d['status'] == 'accepted' else 'Rejected'}: {_md(d['title'])} ({_md(d['page'])}, {_md(d['by'])}{', ' + _md(d['reason']) if d['reason'] else ''})"
        for d in r["done"]
    ]
    out += [f"- Taken back: {_md(x['page'])} ({_md(x['by'])}: {_md(x['title'])})" for x in r["reverted"]]
    out += [f"- New file: {_md(x)}" for x in r["added"]]
    if not (r["done"] or r["reverted"] or r["added"]):
        out.append("Nothing was decided this week.")
    out += ["", "## Next", ""] + (
        [f"- {check.CLASS_NAME[f['class']]}: {_md(f['title'])} ({_md(f['page'])}:{f['line']})" for f in r["next"]]
        or ["Nothing is open."]
    )
    if r["next_more"]:
        out.append(f"- and {r['next_more']} more")
    out += ["", "## Open conflicts", ""] + (
        [f"- {_md(c['title'])}. {_md(c['why'])} ({_md(c['page'])}:{c['line']})" for c in r["conflicts"]] or ["None."]
    )
    if r["conflicts_more"]:
        out.append(f"- and {r['conflicts_more']} more")
    out += ["", f"## Dates in the next {DUE_DAYS} days", ""] + (
        [f"- {d['date']}: {_md(d['what'])}, {_md(d['entity'])} ({_md(d['source'])})" for d in r["due"]]
        or ["None in the sources."]
    )
    t = r["time"]
    out += [
        "",
        "## Time",
        "",
        f"{t['saved']:g} minutes saved, from {t['logged']} entries people logged themselves ({t['by_hand']:g} by hand, {t['spent']:g} with the tool)."
        if t["logged"]
        else "Nobody logged minutes this week, so no time saved is claimed.",
    ]
    out += ["", f"Last hash of the log: {r['log_head']}. Confidential pages and sources are not in this report.", ""]
    return "\n".join(out)


def _md(s: str) -> str:
    """Text from pages and mails, so that it cannot become links, images or HTML in the report."""
    s = " ".join(str(s).split())
    for c in "\\`*_[]<>|!":
        s = s.replace(c, "\\" + c)
    return s
