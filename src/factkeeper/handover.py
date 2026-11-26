# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The handover pack: skills an assistant can use, with tests, and one-page guides for people.

The pack is filled in for one workspace, its tests are run against that workspace, and the result goes into the pack.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from factkeeper import check, workspace
from factkeeper import lexicon as lx
from factkeeper.service import Desk, User

HERE = Path(__file__).resolve().parent / "handover"
SKILLS = ("check-a-page", "answer-from-sources", "weekly-report")


def _facts(root: Path, desk: Desk | None = None) -> dict[str, str]:
    """What the templates need to know about this workspace."""
    full = desk.analysis if desk is not None else workspace.analyse(root)
    a = desk.view(User("handover", "internal")) if desk is not None else workspace.visible(full, "internal")
    faulty = next((f.page for f in a.findings if f.cls in ("contradicted", "stale", "unsupported")), "")
    secret = next(
        (d.path for d in full.pages() if d.access == "confidential"), "pages/none.md"
    )  # only to test that it is refused
    ent = next(
        (
            a.registry.entities[e].name
            for (e, at), f in sorted(a.facts.items())
            if at == "end" and f.current is not None and e in a.registry.entities
        ),
        "",
    )
    cfg = workspace.read_config(root)
    req = {**check.REQUIRED, **cfg.required}
    folders = sorted({"/".join(d.path.split("/")[:2]) for d in a.pages() if d.path.count("/") >= 2})
    return {
        "workspace": root.as_posix(), "faulty_page": faulty, "confidential_page": secret, "entity": ent,
        "attributes": ", ".join(sorted(lx.NAMES)), "required": "; ".join(f"{k}: {', '.join(x)}" for k, x in sorted(req.items())),
        "page_folders": ", ".join(folders) or "pages/",
    }  # fmt: skip


def fill(text: str, facts: dict[str, str]) -> str:
    return re.sub(r"\{(workspace|attributes|required|page_folders)\}", lambda m: facts[m.group(1)], text)


def check_skill(name: str, text: str) -> list[str]:
    """Problems of one SKILL.md: front matter, length, and commands that do not exist."""
    from factkeeper import cli

    bad = []
    m = re.match(r"---\nname: (.+)\ndescription: (.+)\n---\n", text)
    if not m:
        return ["front matter needs name and description"]
    if m.group(1) != name:
        bad.append(f"name {m.group(1)!r} is not the folder name")
    if not 40 <= len(m.group(2)) <= 1024:
        bad.append("description should be 40 to 1024 characters")
    known = set(cli.COMMANDS)
    for c in re.findall(r"`factkeeper (\w+)", text):
        if c not in known:
            bad.append(f"unknown command: factkeeper {c}")
    for placeholder in re.findall(r"\{[a-z_]+\}", text):
        bad.append(f"placeholder left: {placeholder}")
    return bad


def run_case(case: dict[str, Any], facts: dict[str, str]) -> str:
    """'' when the case passes, otherwise what went wrong. Runs the command line in this process."""
    from factkeeper import cli

    argv = [re.sub(r"\{(\w+)\}", lambda m: facts[m.group(1)], x) for x in case["run"]]
    out = io.StringIO()
    try:
        code = cli.run(argv, out)
    except SystemExit as exc:  # argparse refuses an unknown option
        code = exc.code if isinstance(exc.code, int) else 2
    text = out.getvalue()
    if code != case.get("exit", 0):
        return f"exit {code}, expected {case.get('exit', 0)}"
    for s in case.get("contains", []):
        if s not in text:
            return f"missing {s!r}"
    for s in case.get("absent", []):
        if s in text:
            return f"must not contain {s!r}"
    for key, want in case.get("json", {}).items():
        got = json.loads(text).get(key)
        if (want == "nonempty") != bool(got):
            return f"{key} is {'empty' if not got else 'not empty'}"
    return ""


def build(root: Path, desk: Desk | None = None) -> tuple[dict[str, str], dict[str, Any]]:
    """({path: text} of the pack, test results)"""
    from factkeeper import cli

    own = desk or Desk(
        root, root / ".factkeeper" / "state.sqlite" if (root / ".factkeeper" / "state.sqlite").exists() else Path(":memory:")
    )
    token = cli.SHARED.set(own)  # the workspace is read once, not once per test
    try:
        return _build(root, own)
    finally:
        cli.SHARED.reset(token)
        if desk is None:
            own.close()


def _build(root: Path, desk: Desk) -> tuple[dict[str, str], dict[str, Any]]:
    facts = _facts(root, desk)
    pack: dict[str, str] = {}
    results: list[dict[str, Any]] = []
    for name in SKILLS:
        text = fill((HERE / "skills" / name / "SKILL.md").read_text(encoding="utf-8"), facts)
        pack[f"skills/{name}/SKILL.md"] = text
        cases = (HERE / "skills" / name / "tests" / "cases.json").read_text(encoding="utf-8")
        pack[f"skills/{name}/tests/cases.json"] = cases
        for problem in check_skill(name, text) or [""]:
            results.append({"skill": name, "test": "SKILL.md is valid", "ok": not problem, "info": problem})
        for case in json.loads(cases):
            why = run_case(case, facts)
            results.append({"skill": name, "test": case["name"], "ok": not why, "info": why})
    for g in sorted((HERE / "guides").glob("*.md")):
        pack[f"guides/{g.name}"] = fill(g.read_text(encoding="utf-8"), facts)
    res = {"passed": sum(r["ok"] for r in results), "total": len(results), "tests": results}
    pack["test-results.json"] = json.dumps(res, indent=1, ensure_ascii=False) + "\n"
    pack["README.md"] = (
        "# Handover pack\n\nskills/: copy each folder into the assistant's skills folder. guides/: one page each, for people.\n\n"
        f"Tests run against the workspace when this pack was built: {res['passed']} of {res['total']} passed (test-results.json).\n"
    )
    return pack, res


def zipped(pack: dict[str, str]) -> bytes:
    """The same pack gives the same bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(pack):
            info = zipfile.ZipInfo(path, (2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            z.writestr(info, pack[path], zipfile.ZIP_DEFLATED)
    return buf.getvalue()
