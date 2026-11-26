# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""factkeeper on the command line.

factkeeper check WORKSPACE                     what does not hold, with the quote behind it
factkeeper show WORKSPACE KEY                  one finding, its sources and the correction as a diff
factkeeper accept WORKSPACE KEY --actor NAME   write a correction (exit 3 when it is refused)
factkeeper reject | reopen | revert | minutes  the other decisions
factkeeper fact WORKSPACE --entity X --attr Y  the current value of a fact and where it comes from
factkeeper read WORKSPACE --estimate          what a model reading would cost (never confidential files)
factkeeper markings | release                  files that may be confidential, and a person's word that one is not
factkeeper report | log | handover | import | serve
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from factkeeper import __version__, check, gworkspace, llm, report, triage
from factkeeper import lexicon as lx
from factkeeper.check import CLASS_NAME, Finding
from factkeeper.ledger import Ledger, Unusable, amount
from factkeeper.service import Desk, NotAllowed, User, purge
from factkeeper.store import StoreError
from factkeeper.workspace import ConfigError

OUT: ContextVar[TextIO | None] = ContextVar(
    "OUT", default=None
)  # where output goes; set when commands run inside another program
SHARED: ContextVar[Desk | None] = ContextVar(
    "SHARED", default=None
)  # a workspace that is already read, for running several commands on it
_OPEN: ContextVar[list[Desk] | None] = ContextVar("_OPEN", default=None)


def say(*parts: object, err: bool = False) -> None:
    print(*parts, file=OUT.get() or (sys.stderr if err else sys.stdout))


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:
        say(self.format_usage().strip(), err=True)
        say(f"{self.prog}: {message}", err=True)
        raise SystemExit(2)


class Refused(Exception):
    """A message for the person and an exit code."""

    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


def _desk(a: argparse.Namespace) -> Desk:
    root = Path(a.workspace)
    if not (root / "pages").is_dir():
        raise Refused(f"{root} has no pages/ folder")
    shared = SHARED.get()
    if shared is not None and shared.root.resolve() == root.resolve():
        return shared
    # a command that only reads leaves nothing behind
    fresh = (
        a.cmd in ("check", "show", "fact", "report", "log", "markings") and not (root / ".factkeeper" / "state.sqlite").exists()
    )
    d = Desk(root, Path(":memory:") if fresh else None)
    opened = _OPEN.get()
    if opened is not None:
        opened.append(d)
    return d


def _user(a: argparse.Namespace) -> User:
    return User(getattr(a, "actor", "") or "cli", a.clearance, True)


def classes(text: str) -> list[str]:
    """A list of classes on the command line; a name that is none would make a check that never fails."""
    got = [x.strip() for x in text.split(",") if x.strip()]
    if not got or (bad := [x for x in got if x not in check.CLASSES]):
        raise argparse.ArgumentTypeError(f"{(bad[0] if got else text)!r} is no class; use {', '.join(check.CLASSES)}")
    return got


def as_dict(f: Finding) -> dict[str, Any]:
    return {
        "key": f.key, "class": f.cls, "page": f.page, "line": f.line, "title": f.title, "detail": f.detail, "page_says": f.shown, "sentence": f.quote,
        "attribute": f.attr, "correct": f.correct_shown, "basis": f.basis, "confidence": f.confidence, "access": f.access,
        "evidence": [{"file": e.doc, "line": e.line, "quote": e.quote, "date": e.when.isoformat() if e.when else None, "relation": e.relation} for e in f.evidence],
    }  # fmt: skip


def cmd_check(a: argparse.Namespace) -> int:
    d, u = _desk(a), _user(a)
    fs, qs = d.findings(u), d.questions(u)
    if a.page:
        if a.page not in {x.path for x in d.docs(u, "page")}:
            raise Refused(f"no such page: {a.page}")
        fs, qs = [f for f in fs if f.page == a.page or a.page in f.related], [q for q in qs if q.page == a.page]
    if a.cls:
        fs = [f for f in fs if f.cls in a.cls]
    if a.json:
        say(
            json.dumps(
                {
                    "summary": d.summary(u),
                    "findings": [as_dict(f) for f in fs],
                    "questions": [
                        {
                            "page": q.page,
                            "line": q.line,
                            "sentence": q.quote,
                            "why": q.why,
                            "topic": q.topic,
                            "quote": [e.quote for e in q.evidence],
                        }
                        for g in triage.groups(d.view(u), qs, d.today)
                        for q in g.questions
                    ],
                },
                indent=1,
                ensure_ascii=False,
            )
        )
    else:
        for f in fs:
            say(
                f"{f.key}  {CLASS_NAME[f.cls]}\n    {f.title}\n    {f.page}:{f.line}"
                + "".join(f"\n    {e.relation}: {e.doc}:{e.line}  “{e.quote[:110]}”" for e in f.evidence[:3])
            )
        if a.questions:
            for n, g in enumerate(triage.groups(d.view(u), qs, d.today)[: a.questions], start=1):
                say(f"{n:3}. {g.title}" + (f"  ({', '.join(g.why)})" if g.why else ""))
                for q in g.questions[:4]:
                    say(f"       {q.page}:{q.line}  “{q.quote[:100]}”  {q.why}")
        s = d.summary(u)
        mode = (
            f"rules, and a model's reading of {s['read']} of {s['statements']} statements, checked"
            if s["statements"]
            else "rules only"
        )
        say(
            f"\n{len(fs)} open findings, {len(qs)} questions; {s['supported']} of {s['claims']} checked statements hold ({s['pages']} pages, {s['sources']} sources, {s['ms']} ms, {mode})"
        )
        for path, why in d.view(u).unreadable:
            say(f"not read: {path} ({why})" if path else f"not read: {why}")
    if a.fail_on and any(f.cls in a.fail_on for f in fs):
        return 1
    return 0


def cmd_show(a: argparse.Namespace) -> int:
    d, u = _desk(a), _user(a)
    f = d.finding(a.key, u)
    say(json.dumps(as_dict(f), indent=1, ensure_ascii=False))
    options, why = d.proposals(f, u)
    for p in options:
        say(f"\nproposal {p.id}: {p.label}  ({p.path})")
        for kind, line in p.diff(d.view(u).docs[p.path].raw, 1):
            say(line if kind == "@" else kind + line)
    if why:
        say("\nno correction: " + why)
    return 0


def cmd_accept(a: argparse.Namespace) -> int:
    d, u = _desk(a), _user(a)
    options, why = d.proposals(d.finding(a.key, u), u)
    if not options:
        raise Refused(why, 3)
    if len(options) > 1 and not a.proposal:
        raise Refused("several corrections are possible, name one with --proposal: " + ", ".join(p.id for p in options), 3)
    p = next((x for x in options if x.id == (a.proposal or options[0].id)), None)
    if p is None:
        raise Refused(f"there is no such correction; use one of {', '.join(x.id for x in options)}", 3)
    doc = d.view(u).docs[p.path]
    shown, lines = p.digest(doc.raw), p.diff(doc.raw, 1)
    jid = d.accept(a.key, p.id, u, shown=shown)
    for kind, line in lines:
        say(line if kind == "@" else kind + line)
    say(f"written, change {jid}. Take it back with: factkeeper revert {a.workspace} {jid} --actor NAME --reason WHY")
    return 0


def cmd_reject(a: argparse.Namespace) -> int:
    _desk(a).reject(a.key, a.reason, _user(a))
    say("rejected")
    return 0


def cmd_reopen(a: argparse.Namespace) -> int:
    _desk(a).reopen(a.key, _user(a))
    say("open again")
    return 0


def cmd_revert(a: argparse.Namespace) -> int:
    _desk(a).revert(a.change, a.reason, _user(a))
    say("reverted")
    return 0


def cmd_minutes(a: argparse.Namespace) -> int:
    _desk(a).log_minutes(a.key, a.by_hand, a.spent, _user(a))
    say("logged")
    return 0


def cmd_fact(a: argparse.Namespace) -> int:
    if a.attr not in lx.NAMES and not a.attr.startswith("count:"):
        raise Refused(f"unknown attribute {a.attr!r}; use one of {', '.join(sorted(lx.NAMES))}, or count:episode")
    say(json.dumps(_desk(a).fact(a.entity, a.attr, _user(a)), indent=1, ensure_ascii=False))
    return 0


def cmd_report(a: argparse.Namespace) -> int:
    r = report.weekly(_desk(a), a.audience)
    say(json.dumps(r, indent=1, ensure_ascii=False) if a.json else report.markdown(r))
    return 0


def cmd_log(a: argparse.Namespace) -> int:
    d, u = _desk(a), _user(a)
    v = d.store.verify(a.expect)
    all_ = u.may_read("confidential")
    rows = d.audit(u)
    for n, r in reversed(list(enumerate(rows))[: a.limit]):  # who may not read everything gets no number that would show a gap
        no = r.seq if all_ else len(rows) - n
        say(f"{no:4} {r.at} {r.actor:14.14} {r.action:8} {r.data.get('title') or r.data.get('page') or r.subject}")
    say(
        f"{'the log verifies' if v['ok'] else 'THE LOG DOES NOT VERIFY: ' + v['why']}; {v['rows'] if all_ else len(rows)} entries, head {v['head']}"
    )
    return 0 if v["ok"] else 1


def cmd_markings(a: argparse.Namespace) -> int:
    d, u = _desk(a), _user(a)
    if not u.may_read("confidential"):
        raise Refused("the list names confidential files: use --clearance confidential")
    rows = d.markings(u)
    for x in rows:
        say(f"{x.path}\n    could be a marking: {x.unsure}")
    say(
        f"{len(rows)} files are kept back until a person says otherwise: factkeeper release {a.workspace} PATH --actor NAME --reason WHY --clearance confidential"
    )
    return 0


def cmd_release(a: argparse.Namespace) -> int:
    _desk(a).release(a.path, a.reason, _user(a))
    say("let go as it is now; a change of the file puts it back on the list")
    return 0


def cmd_handover(a: argparse.Namespace) -> int:
    from factkeeper import handover

    pack, res = handover.build(Path(a.workspace))
    out = Path(a.out)
    for path, text in pack.items():
        p = out / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    if a.zip:
        Path(a.zip).write_bytes(handover.zipped(pack))
    say(f"{out}: {len(pack)} files, skill tests {res['passed']} of {res['total']} passed")
    return 0 if res["passed"] == res["total"] else 1


def cmd_import(a: argparse.Namespace) -> int:
    root = Path(a.workspace)
    root.mkdir(parents=True, exist_ok=True)
    (root / "pages").mkdir(exist_ok=True)
    d = _desk(a)
    for role, src in (("page", a.pages), ("source", a.sources)):
        if src:
            (root / f"{role}s").mkdir(exist_ok=True)
            r = gworkspace.bring_in(Path(src), root, role, a.folder, d.store, a.actor)
            say(f"{role}s: {len(r.written)} new, {len(r.replaced)} replaced, {len(r.same)} unchanged, {len(r.skipped)} skipped")
            for path, jid in r.replaced[:20]:
                say(f"  replaced {path}: change {jid}, take it back with factkeeper revert")
            for name, why in r.skipped[:20]:
                say(f"  skipped {name}: {why}")
    return 0


def cmd_read(a: argparse.Namespace) -> int:
    from factkeeper import model_evals, reading, workspace
    from factkeeper.passages import Library

    root = Path(a.workspace)
    if not root.is_dir():
        raise Refused(f"no such workspace: {root}")
    cfg = workspace.read_config(root)
    full = workspace.analyse(root, cfg)
    purge(root, {p for p, x in full.docs.items() if x.access == "confidential"})
    docs = workspace.visible(full, "internal")  # as if the confidential files were not there
    for p in a.page or []:
        if p not in docs.docs or docs.docs[p].role != "page":
            raise Refused(f"no such page, or it is confidential and never read by a model: {p}")
    path = root / ".factkeeper" / "readings.json"
    old = reading.Store.load(path)
    ledger = Ledger(root / ".factkeeper" / "spend.sqlite", cfg.max_usd, a.max_usd)
    left = max(0.0, cfg.max_usd - ledger.total)
    cap = ledger.left
    lib = Library(docs)
    plan = reading.plan(docs, lib, a.page or None)
    first, strong = model_evals.clients(cap, a.replay_only, root / ".factkeeper" / "answers", not a.no_strong, ledger=ledger)
    todo = [r for r in plan if first.cached(r.purpose, reading.VERSION, r.system, r.text, r.schema) is None]
    est = reading.estimate(todo, first.provider, strong.provider if strong else None)
    say(
        f"{len(plan)} requests, {len(todo)} of them new; about {est['tokens_in']:,} tokens in and {est['tokens_out']:,} out; "
        f"estimated ${est['usd_total']:.4f} ({est['model']}{', then ' + est['strong_model'] if est['strong_model'] else ''}); "
        f"cap ${cap:.2f}, ${left:.2f} left for this workspace"
    )
    if _user(a).may_read("confidential"):
        secret = [x for x in full.docs.values() if x.access == "confidential"]
        doubt = sum(bool(x.unsure) for x in secret)
        say(f"not sent: {len(secret)} confidential files ({doubt} of them only possibly: factkeeper markings)")
    say(
        f"not sent: anything marked or possibly marked confidential, names of files, {len(lib.withheld)} lines that try to instruct a reader"
    )
    if a.estimate:
        return 0
    if not a.replay_only and est["usd_total"] > cap and not a.partial:
        raise Refused(
            "the estimate is above the cap: raise --max-usd (or [model] max_usd in factkeeper.toml), or use --partial. Nothing was asked.",
            3,
        )
    store, asked = reading.Run(docs, first, strong, lib).all(a.page or None)
    old = reading.Store.load(path)  # another run may have written since
    if old is not None:
        store.units = {**old.units, **store.units}
        store.pairs = {**old.pairs, **store.pairs}
        store.clashes = store.clashes or old.clashes
    store.at = datetime.now(UTC).isoformat(timespec="seconds")
    if store.units or store.pairs or store.clashes:
        store.save(path)
    d = _desk(a)
    u = User("reader", "internal", False)
    res = reading.Applied(docs, store, lib).all()
    say(
        json.dumps(
            {
                **asked.summary(),
                "answers_dropped": res.summary()["answers_dropped"],
                "findings_now": len(d.findings(u)),
                "questions_now": len(d.questions(u)),
            },
            indent=1,
            ensure_ascii=False,
        )
    )
    return 0 if asked.read or not plan else 4


def cmd_serve(a: argparse.Namespace) -> int:  # pragma: no cover - starts a server
    import uvicorn

    os.environ["FACTKEEPER_WORKSPACE"] = str(Path(a.workspace).resolve())
    uvicorn.run("factkeeper.web:create_app", factory=True, host="127.0.0.1", port=a.port)
    return 0


COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "check": cmd_check, "show": cmd_show, "accept": cmd_accept, "reject": cmd_reject, "reopen": cmd_reopen, "revert": cmd_revert, "minutes": cmd_minutes,
    "fact": cmd_fact, "report": cmd_report, "log": cmd_log, "handover": cmd_handover, "import": cmd_import, "read": cmd_read, "serve": cmd_serve, "markings": cmd_markings, "release": cmd_release,
}  # fmt: skip


def parser() -> argparse.ArgumentParser:
    ap = _Parser(prog="factkeeper", description="Keeps a knowledge base true to its sources. Proposes; a person decides.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name: str, help_: str, decides: bool = False) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_)
        p.add_argument("workspace")
        p.add_argument(
            "--clearance", choices=["public", "internal", "confidential"], default="internal", help="what you may read"
        )
        if decides:
            p.add_argument("--actor", required=True, help="your name, for the log")
        return p

    p = add("check", "check every page")
    p.add_argument("--page")
    p.add_argument("--class", dest="cls", type=classes, help=f"only these: {','.join(check.CLASSES)}")
    p.add_argument("--json", action="store_true")
    p.add_argument("--questions", type=int, default=0, metavar="N", help="also the N groups of questions to look at first")
    p.add_argument("--fail-on", type=classes, default=None, help="exit 1 when findings of these classes are open")
    p = add("show", "one finding with its correction")
    p.add_argument("key")
    p = add("accept", "write a correction", True)
    p.add_argument("key")
    p.add_argument("--proposal", default="")
    p = add("reject", "say no to a finding", True)
    p.add_argument("key")
    p.add_argument("--reason", required=True)
    p = add("reopen", "open a rejected finding again", True)
    p.add_argument("key")
    p = add("revert", "take an accepted change back", True)
    p.add_argument("change", type=int)
    p.add_argument("--reason", default="")
    p = add("minutes", "log your own minutes for a decision", True)
    p.add_argument("key")
    p.add_argument("--by-hand", type=float, required=True, dest="by_hand")
    p.add_argument("--spent", type=float, required=True)
    p = add("fact", "the current value of a fact")
    p.add_argument("--entity", required=True)
    p.add_argument("--attr", required=True)
    p = add("report", "the weekly page")
    p.add_argument("--audience", choices=["public", "internal"], default="internal")
    p.add_argument("--json", action="store_true")
    p = add("log", "the audit log, verified")
    p.add_argument("--expect", default="", help="a hash from an earlier report")
    p.add_argument("--limit", type=int, default=30)
    add("markings", "files kept back because words in them could be a marking")
    p = add("release", "say that a file on that list is not confidential", True)
    p.add_argument("path")
    p.add_argument("--reason", required=True)
    p = add("handover", "skills with tests and one-page guides")
    p.add_argument("--out", required=True)
    p.add_argument("--zip", default="")
    p = add("import", "bring in a Google Workspace file export", True)
    p.add_argument("--pages", default="")
    p.add_argument("--sources", default="")
    p.add_argument("--folder", default="", help="sub-folder to put the files in, e.g. email")
    p = add(
        "read", "have a model read the pages next to their sources; code checks every quote (needs a key; never confidential)"
    )
    p.add_argument("--estimate", action="store_true", help="what it would cost; asks nothing")
    p.add_argument("--max-usd", type=amount, default=0.5, dest="max_usd", help="never spend more than this in one run")
    p.add_argument("--partial", action="store_true", help="read what fits under the cap")
    p.add_argument("--page", action="append", help="only this page (may be repeated)")
    p.add_argument("--replay-only", action="store_true", help="only answers already recorded")
    p.add_argument("--no-strong", action="store_true", help="never ask the stronger model")
    p = add("serve", "the console on this machine")
    p.add_argument("--port", type=int, default=8161)
    return ap


def run(argv: list[str], out: TextIO | None = None) -> int:
    opened: list[Desk] = []
    tokens = (OUT.set(out), _OPEN.set(opened))
    try:
        a = parser().parse_args(argv)
        return COMMANDS[a.cmd](a)
    except NotAllowed as exc:
        say(f"no such thing, or you may not read it: {exc}", err=True)
        return 2
    except Refused as exc:
        say(exc, err=True)
        return exc.code
    except StoreError as exc:
        say(exc, err=True)
        return 3
    except (ConfigError, gworkspace.ImportRefused, llm.LLMUnavailable, Unusable) as exc:
        say(exc, err=True)
        return 2
    finally:
        for d in opened:
            d.close()
        OUT.reset(tokens[0])
        _OPEN.reset(tokens[1])


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
