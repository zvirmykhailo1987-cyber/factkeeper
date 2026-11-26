# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The model layer with fakes, command line, MCP tools, handover pack, evaluation, and the lines modules must not cross."""

from __future__ import annotations

import ast
import asyncio
import io
import json
import re
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from conftest import DEMO, INDEX, PAGE, ROOT, swap

from factkeeper import check, cli, evals, handover, llm, mcp_server, workspace
from factkeeper.synth import world

DEAL = "pages/deals/otter.md"
SRC = ROOT / "src" / "factkeeper"


# ── the model layer ──


class Fake:
    name, model, price = "fake", "m", (1.0, 2.0)

    def __init__(self, *answers: Any) -> None:
        self.answers, self.seen = list(answers), []  # type: ignore[var-annotated]

    def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> llm.Answer:
        self.seen.append(text)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return llm.Answer(a, "m-1", 100, 50)


def test_a_read_only_disk_does_not_lose_an_answer(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("x")
    ans, meta = llm.Client(Fake({"a": 1}), blocked).ask("p", "v", "s", "t", {})
    assert ans == {"a": 1} and meta["cassette"] == "not written"


def test_anthropic_provider_with_a_fake_client(monkeypatch: pytest.MonkeyPatch) -> None:
    import anthropic

    def client(**kw: Any) -> Any:
        msg = SimpleNamespace(
            stop_reason="end_turn",
            model="m",
            usage=SimpleNamespace(input_tokens=3, output_tokens=4),
            content=[SimpleNamespace(type="text", text='{"a": 1}')],
        )
        for k, x in kw.items():
            setattr(msg, k, x)
        calls: list[dict[str, Any]] = []

        def create(**k: Any) -> Any:
            calls.append(k)
            return msg

        return SimpleNamespace(messages=SimpleNamespace(create=create), calls=calls)

    c = client()
    p = llm.AnthropicProvider("claude-haiku-5-5", c)
    assert p.complete("s", "t", {"type": "object", "properties": {"a": {"type": "integer", "minimum": 0}}}, 10) == llm.Answer(
        {"a": 1}, "m", 3, 4
    )
    assert c.calls[0]["thinking"] == {"type": "disabled"}  # thinking counts inside max_tokens and cut nearly every answer
    s5 = client()
    llm.AnthropicProvider("claude-sonnet-5-5", s5).complete("s", "t", {"type": "object", "properties": {}}, 10)
    assert s5.calls[0]["thinking"] == {"type": "between_tools"}  # Sonnet 5.5 refuses "disabled"
    sent = c.calls[0]["output_config"]["format"]["schema"]
    assert sent["additionalProperties"] is False and sent["required"] == ["a"] and "minimum" not in sent["properties"]["a"]
    for kw, why in (
        ({"stop_reason": "refusal"}, "refused"),
        ({"stop_reason": "max_tokens"}, "cut"),
        ({"content": [SimpleNamespace(type="text", text="[1]")]}, "not an object"),
        ({"content": [SimpleNamespace(type="text", text="{")]}, "malformed"),
    ):
        with pytest.raises(llm.LLMUnavailable, match=why):
            llm.AnthropicProvider("claude-haiku-5-5", client(**kw)).complete("s", "t", {}, 10)

    def boom(**_: Any) -> Any:
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://x.example"))

    with pytest.raises(llm.LLMUnavailable, match="APIConnectionError"):
        llm.AnthropicProvider("claude-haiku-5-5", SimpleNamespace(messages=SimpleNamespace(create=boom))).complete(
            "s", "t", {}, 10
        )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(llm.LLMUnavailable, match="no API key"):
        llm.AnthropicProvider().complete("s", "t", {}, 10)


def test_gemini_provider_with_a_fake_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("FACTKEEPER_GEMINI_PRICE_IN", "FACTKEEPER_GEMINI_PRICE_OUT", "FACTKEEPER_GEMINI_MODEL", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(llm.LLMUnavailable, match="PRICE"):
        llm.GeminiProvider("g")
    monkeypatch.setenv("FACTKEEPER_GEMINI_PRICE_IN", "1")
    monkeypatch.setenv("FACTKEEPER_GEMINI_PRICE_OUT", "2")
    for bad in ("", "a/b", "x y"):
        with pytest.raises(llm.LLMUnavailable, match="MODEL"):
            llm.GeminiProvider(bad or None)
    seen: list[httpx.Request] = []
    reply: dict[str, Any] = {
        "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"a": '}, {"text": "1}"}]}}],
        "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 9},
    }

    def answer(status: int, body: Any) -> httpx.MockTransport:
        def handle(r: httpx.Request) -> httpx.Response:
            seen.append(r)
            return httpx.Response(status, json=body)

        return httpx.MockTransport(handle)

    with pytest.raises(llm.LLMUnavailable, match="no API key"):
        llm.GeminiProvider("g-1", answer(200, reply)).complete("s", "t", {}, 5)
    monkeypatch.setenv("GEMINI_API_KEY", "test-value")
    p = llm.GeminiProvider("g-1", answer(200, reply))
    assert p.complete(
        "s", "t", {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "integer"}}}, 5
    ) == llm.Answer({"a": 1}, "g-1", 7, 9)
    body = json.loads(seen[0].content)
    assert (
        seen[0].headers["x-goog-api-key"] == "test-value"
        and "test-value" not in str(seen[0].url)
        and body["generationConfig"]["responseSchema"] == {"type": "OBJECT", "properties": {"a": {"type": "INTEGER"}}}
    )
    for status, b in (
        (500, {}),
        (200, {"candidates": []}),
        (200, {"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]}),
    ):
        with pytest.raises(llm.LLMUnavailable) as e:
            llm.GeminiProvider("g-1", answer(status, b)).complete("s", "t", {}, 5)
        assert "test-value" not in str(e.value)
    monkeypatch.setenv("FACTKEEPER_PROVIDER", "gemini")
    monkeypatch.setenv("FACTKEEPER_GEMINI_MODEL", "g-2")
    assert llm.provider_from_env().name == "gemini"
    monkeypatch.delenv("FACTKEEPER_PROVIDER")
    assert llm.provider_from_env().name == "anthropic"


# ── command line ──


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    try:
        code = cli.run(list(argv), out)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, out.getvalue()


def test_cli_walk(make: Callable[..., Path], tmp_path: Path) -> None:
    root = make({DEAL: swap("€48,000", "€49,000").replace("60 days", "90 days"), "sources/x.md": b"a\x00"})
    ws = str(root)
    code, text = run("check", ws)
    assert (
        code == 0
        and "2 open findings" in text
        and "not read: sources/x.md" in run("check", ws, "--clearance", "confidential")[1]
        and not (root / ".factkeeper").exists()
    )
    assert run("check", ws, "--fail-on", "contradicted")[0] == 1 and run("check", ws, "--fail-on", "stale")[0] == 0
    data = json.loads(run("check", ws, "--json", "--class", "contradicted")[1])
    key, other = (f["key"] for f in data["findings"])
    assert run("check", ws, "--page", DEAL, "--json")[0] == 0 and run("check", ws, "--page", "pages/no.md")[0] == 2
    code, text = run("show", ws, key)
    assert code == 0 and "proposal fix" in text and "+" in text
    assert run("show", ws, "0" * 16)[0] == 2
    assert run("accept", ws, key)[0] == 2  # a name is required
    assert run("accept", ws, key, "--actor", "Anna")[0] == 0 and run("accept", ws, key, "--actor", "Anna")[0] == 2
    assert run("reject", ws, other, "--actor", "Anna", "--reason", " ")[0] == 3
    assert run("reject", ws, other, "--actor", "Anna", "--reason", "no")[0] == 0
    assert run("reopen", ws, other, "--actor", "Anna")[0] == 0
    assert run("minutes", ws, key, "--actor", "Anna", "--by-hand", "10", "--spent", "2")[0] == 0
    assert "8 minutes saved" in run("report", ws)[1] and json.loads(run("report", ws, "--json")[1])["time"]["saved"] == 8
    code, text = run("log", ws)
    assert code == 0 and "the log verifies; 4 entries" in text
    head = re.search(r"head (\w+)", text).group(1)  # type: ignore[union-attr]
    assert run("log", ws, "--expect", head)[0] == 0 and run("log", ws, "--expect", "f" * 64)[0] == 1
    assert (
        run("revert", ws, "1", "--actor", "Anna", "--reason", "x")[0] == 0 and run("revert", ws, "1", "--actor", "Anna")[0] == 3
    )
    assert json.loads(run("fact", ws, "--entity", "Otter Cup Film", "--attr", "end")[1])["facts"][0]["value"] == "31 January 2027"
    assert run("fact", ws, "--entity", "x", "--attr", "nonsense")[0] == 2
    assert (
        run("check", str(tmp_path / "nothing"))[0] == 2
        and run("report", ws, "--audience", "confidential")[0] == 2
        and run("nonsense")[0] == 2
    )
    assert run("--version")[0] == 0


def test_cli_import(tmp_path: Path) -> None:
    src = tmp_path / "ex"
    src.mkdir()
    (src / "A page.html").write_text("<h1>A</h1>", encoding="utf-8")
    (src / "x.png").write_bytes(b"1")
    assert run("import", str(tmp_path / "new"), "--pages", str(src))[0] == 2  # a name is required
    code, text = run("import", str(tmp_path / "new"), "--pages", str(src), "--actor", "Anna")
    assert code == 0 and "1 new, 0 replaced, 0 unchanged, 1 skipped" in text and (tmp_path / "new/pages/A-page.html").exists()
    assert run("import", str(tmp_path / "new"), "--pages", str(tmp_path / "missing"), "--actor", "A")[0] == 2


def test_cli_refuses_to_choose_between_two_sides(make: Callable[..., Path]) -> None:
    other = "---\ntype: guide\n---\n\n# Who\n\nThe Otter Cup Film is produced by Jon Weiss.\n"
    root = make({DEAL: PAGE + "\nProducer: Mia Stone\n", "pages/who.md": other, "pages/index.md": INDEX + "[w](who.md)\n"})
    key = json.loads(run("check", str(root), "--json")[1])["findings"][0]["key"]
    code, text = run("accept", str(root), key, "--actor", "A")
    assert code == 3 and "take-other" in text
    assert run("accept", str(root), key, "--actor", "A", "--proposal", "keep-this")[0] == 0


def test_cli_main_exits_with_the_code(monkeypatch: pytest.MonkeyPatch, make: Callable[..., Path]) -> None:
    monkeypatch.setattr("sys.argv", ["factkeeper", "check", str(make()), "--fail-on", "stale"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 0


# ── MCP ──


def test_mcp_tools_read_and_hide(make: Callable[..., Path], monkeypatch: pytest.MonkeyPatch) -> None:
    root = make({DEAL: swap("€48,000", "€49,000"), "pages/secret/p.md": "# P CANARY\n"})
    monkeypatch.setenv("FACTKEEPER_WORKSPACE", str(root))
    monkeypatch.setattr(mcp_server, "_desk", None)
    assert mcp_server.fact("Otter Cup Film", "value")["facts"][0]["value"] == "€48,000 in total" and "error" in mcp_server.fact(
        "x", "nonsense"
    )
    page = mcp_server.check_page(DEAL)
    assert page["findings"][0]["class"] == "contradicted"
    for hidden in ("pages/secret/p.md", "pages/no.md", "sources/crm/deals.csv", "../factkeeper.toml"):
        assert mcp_server.check_page(hidden) == {"error": "no such page"}
    rows = mcp_server.findings()
    assert rows["total"] == 1 and "error" in mcp_server.findings("x") and "CANARY" not in json.dumps(rows)
    one = mcp_server.finding(rows["findings"][0]["key"])
    assert any(x.startswith("+") and "48,000" in x for x in one["corrections"][0]["diff"]) and mcp_server.finding("0") == {
        "error": "no such finding"
    }
    assert "## Next" in mcp_server.weekly_report() and "49,000" not in mcp_server.weekly_report("public")
    monkeypatch.setenv("FACTKEEPER_MCP_LEVEL", "public")
    assert mcp_server.findings()["total"] == 0 and "49,000" not in mcp_server.weekly_report("internal")
    assert not (root / ".factkeeper").exists()
    tools = asyncio.run(mcp_server.server.list_tools())
    assert sorted(t.name for t in tools) == ["check_page", "fact", "finding", "findings", "weekly_report"] and all(
        t.annotations.read_only_hint for t in tools
    )  # type: ignore[union-attr]


# ── handover pack ──


def test_handover_pack_is_filled_tested_and_reproducible(demo_copy: Path) -> None:
    pack, res = handover.build(demo_copy)
    assert (
        res["passed"] == res["total"] == 11
        and len([p for p in pack if p.endswith("SKILL.md")]) == 3
        and len([p for p in pack if p.startswith("guides/")]) == 4
    )
    assert "CANARY" not in "".join(t for p, t in pack.items() if not p.endswith("cases.json")) and not re.search(
        r"\{(workspace|attributes|required|page_folders)\}", "".join(t for p, t in pack.items() if not p.endswith("cases.json"))
    )
    a, b = handover.zipped(pack), handover.zipped(handover.build(demo_copy)[0])
    assert a == b and sorted(zipfile.ZipFile(io.BytesIO(a)).namelist()) == sorted(pack)
    for g in (p for p in pack if p.startswith("guides/")):
        assert len(pack[g].splitlines()) <= 45, g  # one page


def test_handover_notices_a_broken_skill(demo_copy: Path, tmp_path: Path) -> None:
    assert handover.check_skill("a", "no front matter") == ["front matter needs name and description"]
    text = "---\nname: b\ndescription: short\n---\n\n`factkeeper fly` {workspace}\n"
    assert handover.check_skill("a", text) == [
        "name 'b' is not the folder name",
        "description should be 40 to 1024 characters",
        "unknown command: factkeeper fly",
        "placeholder left: {workspace}",
    ]
    facts = handover._facts(demo_copy)
    assert handover.run_case({"run": ["check", "{workspace}"], "exit": 1}, facts) == "exit 0, expected 1"
    assert "missing" in handover.run_case({"run": ["check", "{workspace}"], "contains": ["zzz"]}, facts)
    assert "must not contain" in handover.run_case({"run": ["check", "{workspace}"], "absent": ["open findings"]}, facts)
    assert (
        handover.run_case(
            {"run": ["fact", "{workspace}", "--entity", "Nobody", "--attr", "end"], "json": {"facts": "nonempty"}}, facts
        )
        == "facts is empty"
    )
    code, text = run("handover", str(demo_copy), "--out", str(tmp_path / "p"), "--zip", str(tmp_path / "p.zip"))
    assert (
        code == 0
        and "11 of 11" in text
        and (tmp_path / "p/skills/check-a-page/SKILL.md").exists()
        and (tmp_path / "p.zip").stat().st_size > 1000
    )


# ── evaluation ──


def test_wilson() -> None:
    assert evals.wilson(0, 0) is None and evals.wilson(10, 10) == [0.722, 1.0] and evals.wilson(0, 10) == [0.0, 0.278]


def faults(make: Callable[..., Path]) -> tuple[Path, dict[str, Any]]:
    root = make({DEAL: swap("€48,000", "€49,000").replace("60 days", "90 days"), "pages/x.md": "# Loose\n"})
    return root, {
        "faults": [
            {"class": "contradicted", "page": DEAL, "attr": "value", "quote": "€49,000", "correct": "48000"},
            {"class": "stale", "page": DEAL, "attr": "notice", "quote": "90 days", "correct": "60"},
            {"class": "orphan", "page": "pages/gone.md"},
        ]
    }


def test_scoring_counts_hits_misses_false_alarms_and_wrong_class(make: Callable[..., Path]) -> None:
    root, truth = faults(make)
    rows: list[dict[str, Any]] = []
    r = evals.evaluate(root, truth, rows)
    c = evals.rates(r["got"]["per"])
    assert (
        c["contradicted"]["found"],
        c["contradicted"]["false_alarms"],
        c["stale"]["missed"],
        c["orphan"]["missed"],
        c["orphan"]["false_alarms"],
    ) == (1, 1, 1, 1, 1)
    assert r["got"]["other_class"] == 1 and r["got"]["fixes"] == {
        "asked": 1,
        "right": 1,
        "offered": 1,
        "written_right": 1,
        "refused": 0,
    }
    assert (
        c["all"]["precision"] == round(1 / 3, 3) and c["all"]["recall"] == round(1 / 3, 3) and c["unsupported"]["recall"] is None
    )
    assert {x["what"] for x in rows} == {"missed", "false alarm"}


def test_truth_files_are_checked_before_scoring(make: Callable[..., Path]) -> None:
    root, _ = faults(make)
    for bad, why in (
        ({"faults": "x"}, "list"),
        ({"faults": [{"class": "contradicted", "page": DEAL}]}, "quote"),
        ({"faults": [{"class": "contradicted", "page": DEAL, "quote": "not there"}]}, "not in"),
        ({"faults": [{"class": "missing_field", "page": DEAL}]}, "attr"),
        ({"faults": [{"page": DEAL}]}, "class"),
        ({"faults": [{"class": "duplicate_entity", "page": DEAL}]}, "related"),
    ):
        (root / "truth.json").write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(SystemExit, match=why):
            evals.read_truth(root)
    with pytest.raises(SystemExit, match="unknown class"):
        evals.evaluate(root, {"faults": [{"class": "odd", "page": DEAL}]})


def test_score_an_outside_folder(
    make: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, truth = faults(make)
    (root / "truth.json").write_text(json.dumps(truth), encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["evals", "--score", str(root.parent), "--out", str(tmp_path / "o.json"), "--details", str(tmp_path / "d.csv")],
    )
    evals.main()
    out = json.loads((tmp_path / "o.json").read_text(encoding="utf-8"))
    assert (
        out["workspaces"] >= 1
        and "offered 1, written right 1, refused 0" in capsys.readouterr().out
        and "false alarm" in (tmp_path / "d.csv").read_text(encoding="utf-8")
    )
    monkeypatch.setattr("sys.argv", ["evals", "--score", str(tmp_path / "d.csv")])
    with pytest.raises(SystemExit, match="no truth"):
        evals.main()


def test_published_numbers_are_reproduced_on_a_few_seeds(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    latest = json.loads((ROOT / "evals/results/latest.json").read_text(encoding="utf-8"))
    assert (
        latest["mode"] == "rules only"
        and latest["dev_synthetic"]["cost"]["model_calls"] == 0
        and latest["dev_synthetic"]["seeds"] == evals.seeds()
    )
    monkeypatch.setattr(evals, "seeds", lambda: [3])
    nums, _ = evals.run_dev()
    a = nums["dev_synthetic"]["factkeeper"]["classes"]["all"]
    assert a["recall"] >= 0.8 and a["precision"] >= 0.95 and nums["dev_handwritten"] == latest["dev_handwritten"]
    assert a["found"] > 3 * nums["dev_synthetic"]["baseline"]["classes"]["all"]["found"] / 2
    folder = tmp_path / "results"
    (folder / "results").mkdir(parents=True)
    monkeypatch.setattr(evals, "run_dev", lambda detail=None: (nums, {"dev_synthetic": {}, "dev_handwritten": {}}))
    monkeypatch.setattr(evals, "EVALS", folder)
    monkeypatch.setattr("sys.argv", ["evals"])
    evals.main()
    monkeypatch.setattr("sys.argv", ["evals", "--verify"])
    evals.main()
    changed = json.loads((folder / "results/latest.json").read_text(encoding="utf-8"))
    changed["dev_synthetic"]["page_claims"] += 1
    (folder / "results/latest.json").write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(SystemExit, match="differ"):
        evals.main()


@pytest.mark.parametrize(
    ("value", "shown", "want", "ok"),
    [("2026-03-01", "x", "2026-03-01", True), ("2026-03-01", "x", "2026-03-02", False), ("2026-03-01", "x", "soon", False)],
)
def test_same_plain_dates(value: str, shown: str, want: str, ok: bool) -> None:
    from datetime import date

    from factkeeper import values as v

    d = date.fromisoformat(value)
    assert evals.same_plain(v.DateRange(d, d), shown, want) is ok


def test_same_plain_other_values() -> None:
    from decimal import Decimal as D

    from factkeeper import values as v

    assert (
        evals.same_plain(v.Money(D(48000)), "", "48000")
        and not evals.same_plain(v.Money(D(48000)), "", "49000")
        and evals.same_plain(v.Money(D(1400), "EUR", "month"), "", "16800")
        and not evals.same_plain(v.Money(D(1)), "", "many")
    )
    assert (
        evals.same_plain(v.Duration(D(2), "week"), "", "14")
        and evals.same_plain(v.Percent(D(15)), "", "15")
        and evals.same_plain(v.Count(D(8), "film"), "", "8 film")
    )
    assert (
        evals.same_plain(v.Text("J. Keller", "x", "person"), "J. Keller", "Jonas Keller")
        and evals.same_plain(v.Text("x", "ended", "status"), "x", "terminated")
        and not evals.same_plain(v.Text("x", "active", "status"), "x", "ended")
    )
    assert (
        evals.same_plain(v.Text("non-exclusive", "no"), "non-exclusive", "non-exclusive")
        and evals.same_plain(v.Text("the Nordics", "nordics"), "the Nordics", "Nordics")
        and evals.same_plain(v.Text("x", "content head", "role"), "x", "Head of Content")
    )


def test_generator_is_deterministic_and_matches_the_committed_demo(tmp_path: Path) -> None:
    world.generate(7, tmp_path / "a", extras=True)
    files = sorted(p.relative_to(tmp_path / "a").as_posix() for p in (tmp_path / "a").rglob("*") if p.is_file())
    committed = sorted(p.relative_to(DEMO).as_posix() for p in DEMO.rglob("*") if p.is_file() and ".factkeeper" not in p.parts)
    assert files == committed
    assert all((tmp_path / "a" / f).read_bytes() == (DEMO / f).read_bytes() for f in files)


# ── lines that must not be crossed ──


def imports(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            out |= {node.module, *(f"{node.module}.{a.name}" for a in node.names)}
        elif isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
    return out


def test_generator_and_checker_do_not_know_each_other() -> None:
    for p in (SRC / "synth").glob("*.py"):
        assert {i for i in imports(p) if i.startswith("factkeeper")} <= {"factkeeper.synth", "factkeeper.synth.words"}, p
    for name in ("values", "documents", "entities", "lexicon", "extract", "check", "propose", "workspace", "service"):
        assert not any("synth" in i for i in imports(SRC / f"{name}.py")), name


def test_only_one_module_can_reach_the_network_and_none_reads_env_files() -> None:
    for p in SRC.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        if p.name != "llm.py":
            assert (
                not {
                    i for i in imports(p) if i.split(".")[0] in ("httpx", "requests", "urllib3", "socket", "smtplib", "anthropic")
                }
                and "urllib.request" not in text
            ), p
        if p.name == "llm.py":  # the project's own git-ignored file, and only in the function for it
            assert len(re.findall(r"[.]env(?![a-z])", text)) == 2 and "print(" not in text
        else:
            assert not re.search(r"""['"/]\.env""", text), p


def test_every_source_file_has_its_licence_header() -> None:
    for folder in ("src", "tests", "scripts"):
        for p in (ROOT / folder).rglob("*.py"):
            assert p.read_text(encoding="utf-8").startswith(
                "# SPDX-License-Identifier: MIT\n# Copyright (c) 2026 Mykhailo Zvir\n"
            ), p


def test_demo_workspace_reads_without_errors_and_has_every_class(demo_copy: Path) -> None:
    a = workspace.analyse(demo_copy)
    assert {f.cls for f in a.findings} == set(check.CLASSES) - {
        "unsupported"
    } and a.unreadable == []  # rules ask, they do not accuse
    assert (
        sorted(q.topic for q in a.questions).count("no_source") == 6 and len(a.questions) == 20
    )  # eleven fees of the deal sheet without a period
    shutil.rmtree(demo_copy / ".factkeeper", ignore_errors=True)


def test_one_finding_answers_one_fault_and_a_wrong_correction_is_not_right(make: Callable[..., Path]) -> None:
    root, truth = faults(make)
    real = next(f for f in truth["faults"] if f["class"] == "contradicted")
    wrong = {**real, "correct": "51234"}
    ok, not_ok = (
        {"asked": 1, "offered": 1, "refused": 0, "right": 1, "written_right": 1},
        {"asked": 1, "offered": 1, "refused": 0, "right": 0, "written_right": 0},
    )
    for planted, fixes in (([real, real], ok), ([wrong], not_ok)):
        got = evals.evaluate(root, {"faults": planted})["got"]
        assert got["per"]["contradicted"]["tp"] == 1 and got["per"]["contradicted"]["fn"] == len(planted) - 1
        assert got["fixes"] == fixes


@pytest.mark.parametrize(
    "text, want, good",
    [
        ("31.03.2027", "2027-03-31", True), ("03/04/2027", "2027-04-03", True), ("03/04/2027", "2027-03-04", False), ("31 March 2027", "2027-03-31", True), ("March 31, 2027", "2027-03-31", True), ("2027-03-31", "2027-03-31", True),
        ("31 May 2027", "2027-03-31", False), ("28000 TEUR", "28000", False), ("28 TEUR", "28000", True), ("€28k", "28000", True), ("28.000,00 EUR", "28000", True), ("EUR 28,500", "28000", False), ("2 weeks", "14", True), ("60 days", "90", False),
        ("ninety days", "90", True), ("Mia Stone", "Mia Stone", True), ("Jon Weiss", "Mia Stone", False), ("on hold", "paused", True), ("active", "paused", False), ("non-exclusive", "non-exclusive", True), ("exclusive", "non-exclusive", False),
    ],
)  # fmt: skip
def test_the_second_reader_of_what_was_written(text: str, want: str, good: bool) -> None:
    assert evals.says(text, want, True) == good


def test_month_first_is_read_month_first() -> None:
    assert evals.says("03/04/2027", "2027-03-04", False) and not evals.says("03/04/2027", "2027-04-03", False)


def test_the_fairer_baseline_reads_values_and_nothing_else(make: Callable[..., Path]) -> None:
    root = make({DEAL: swap("60 days", "90 days")})
    hits = evals.fair_baseline(workspace.analyse(root))
    assert [h.page for h in hits if h.cls == "contradicted"] == [DEAL]
    offer = make(
        {
            DEAL: PAGE,
            "sources/meetings/2026-06-01.md": "Date: 2026-06-01\n\nOtter Cup Film: the notice period is never 90 days.\n",
        }
    )
    assert [h.cls for h in evals.fair_baseline(workspace.analyse(offer)) if h.cls in ("stale", "contradicted")] == [
        "stale"
    ]  # it cannot tell
