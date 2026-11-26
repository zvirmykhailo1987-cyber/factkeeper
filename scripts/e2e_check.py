# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""End to end against the real processes, every way in:

1. the console over HTTP: every page, headers, hostile input, a visitor's full cycle (accept, see the page, revert), two
   visitors that must not see each other, confidential words that must not appear, a load burst;
2. the MCP server over its stdio protocol, as another agent would start it;
3. the command line on a copy of the demo workspace.

The server under test is started with FACTKEEPER_REQUESTS_PER_IP=6000: all the requests come from one address.

    python scripts/e2e_check.py --url http://127.0.0.1:8161                                # writes evals/results/e2e.json
    python scripts/e2e_check.py --url http://127.0.0.1:8162 --out e2e-container.json --web-only
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import os
import re
import shutil
import statistics
import subprocess  # nosec B404 - runs this repo's own CLI and MCP server
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
ENV = {
    **os.environ,
    "PYTHONPATH": str(ROOT / "src"),
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1",
    "FACTKEEPER_REPLAY_ONLY": "1",
}
CANARY = re.compile(r"CANARY-|9,900|7,450|4,310")  # words that stand only in the confidential pages and mail of the demo
results: list[dict[str, Any]] = []


def check(name: str, ok: bool, info: str = "") -> bool:
    results.append({"check": name, "ok": bool(ok), "info": info})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({info})" if info else ""), flush=True)
    return bool(ok)


def token(page: str) -> str:
    m = re.search(r'name="csrf" value="([0-9a-f]+)"', page)
    return m.group(1) if m else ""


def visitor(base: str) -> httpx.Client:
    # the demo's cookie is marked Secure; on plain http the client has to carry it itself
    c = httpx.Client(base_url=base, timeout=60)
    r = c.get("/")
    m = re.search(r"fk_session=([0-9a-f]{32}\.[0-9a-f]{32})", r.headers.get("set-cookie", ""))
    c.cookies.clear()
    if m:
        c.headers["cookie"] = f"fk_session={m.group(1)}"
    return c


def wait(base: str) -> None:
    for _ in range(120):
        try:
            if httpx.get(base + "/health", timeout=5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit("the server did not become ready")


def web(base: str) -> None:
    wait(base)
    c = visitor(base)
    summary = c.get("/api/summary").json()
    found = c.get("/api/findings").json()
    check(
        "API: the summary counts what the list holds",
        summary["open"] == len(found) == sum(summary["by_class"].values()),
        f"{len(found)} open",
    )
    truth = json.loads((ROOT / "data/demo/truth.json").read_text(encoding="utf-8"))
    planted = [f for f in truth["faults"] if f["class"] in ("contradicted", "stale")]
    got = {(f["page"], f["attribute"].split(":")[0]) for f in found if f["class"] in ("contradicted", "stale")}
    hit = [f for f in planted if (f["page"], f["attr"]) in got]
    check("API: the planted wrong values of the demo are reported", len(hit) == len(planted), f"{len(hit)} of {len(planted)}")
    home = c.get("/").text
    wrong = sum(summary["by_class"][x] for x in ("contradicted", "stale"))
    check(
        "the overview shows the same number",
        re.search(rf"{wrong} statements? (?:are|is) wrong today", home) is not None,
        f"{wrong} wrong",
    )

    src = re.findall(r'href="(/view\?path=sources[^"]+)"', c.get("/sources").text)
    pgs = re.findall(r'href="(/view\?path=pages[^"]+)"', c.get("/pages").text)
    ents = re.findall(r'href="(/entity\?id=[^"]+)"', c.get("/entities").text)
    pages = [
        "/", "/findings", "/findings?cls=stale", "/findings?status=rejected", "/questions", "/pages", "/sources", "/entities", "/entities?kind=org", "/entities?kind=person",
        "/report", "/report?audience=public", "/handover", "/log", "/add", "/quality", "/status",
        *[f"/findings/{f['key']}" for f in found], *[html.unescape(x) for x in {*src, *pgs, *ents}],
    ]  # fmt: skip
    bad, leaks, slow = [], [], []
    for p in pages:
        t0 = time.perf_counter()
        r = c.get(p)
        ms = (time.perf_counter() - t0) * 1000
        slow.append(ms)
        if r.status_code != 200 or "script-src 'none'" not in r.headers.get("content-security-policy", ""):
            bad.append(f"{p}:{r.status_code}")
        if re.search(r"<script|\son\w+=|javascript:", r.text, re.I):
            bad.append(f"{p}:script")
        outside = re.findall(r'(?:src|href|action)="(https?://[^"]+)"', r.text)
        if outside:
            bad.append(f"{p}:{outside[0]}")
        if CANARY.search(r.text):
            leaks.append(p)
    check(
        f"{len(pages)} pages answer, with CSP, no script, no outside address",
        not bad,
        "; ".join(bad[:4]) or f"slowest {max(slow):.0f} ms",
    )
    check("an editor never sees a confidential word, on any page", not leaks, "; ".join(leaks[:4]))
    files = [
        c.get("/report.md"),
        c.get("/report.md?audience=public"),
        c.get("/handover.zip"),
        c.get("/api/findings"),
        c.get("/api/summary"),
    ]
    check(
        "files and API answer without a confidential word", all(r.status_code == 200 and not CANARY.search(r.text) for r in files)
    )
    check(
        "unknown addresses are 404 pages",
        [c.get(p).status_code for p in ("/no/such", "/findings/0000", "/view?path=../../etc/passwd", "/changes/999")]
        == [404] * 4,
    )
    check(
        "numbers of any size are answered, not stumbled over",
        [
            c.get(p).status_code
            for p in ("/changes/99999999999999999999999", "/findings?page_n=99999999999999999999999", "/pages?page_n=%C2%B2")
        ]
        == [400, 200, 200],
    )
    check(
        "another name for this machine, or a session somebody chose, is not taken",
        httpx.get(base + "/api/summary", headers={"host": "evil.example"}).status_code == 400
        and "a" * 32 not in httpx.get(base + "/", headers={"cookie": "fk_session=" + "a" * 32}).headers.get("set-cookie", ""),
    )
    hostile = "<img src=x onerror=alert(1)>'\"{{7*7}}"
    r = c.get("/findings", params={"q": hostile, "cls": hostile})
    check("hostile search text is escaped", r.status_code == 200 and "<img src=x" not in r.text and "&lt;img" in r.text)

    # a visitor's cycle
    a, b = visitor(base), visitor(base)
    f = next(x for x in found if x["class"] == "contradicted" and x["page"].endswith(".md"))
    path = f"/findings/{f['key']}"
    p = a.get(path).text
    form = {
        "csrf": token(p),
        "proposal": re.search(r'name="proposal" value="([^"]+)"', p).group(1),
        "sha": re.search(r'name="sha" value="([^"]+)"', p).group(1),
        "digest": re.search(r'name="digest" value="([^"]+)"', p).group(1),
    }  # type: ignore[union-attr]
    check("a form without its token is refused", a.post(path + "/accept", data={**form, "csrf": "0" * 64}).status_code == 403)
    check("another visitor's token is refused", b.post(path + "/accept", data=form).status_code == 403)
    check(
        "a correction that was not the one shown is refused",
        a.post(path + "/accept", data={**form, "digest": "0" * 64}).status_code == 409,
    )
    r = a.post(path + "/accept", data=form)
    check("accepting writes the page", r.status_code == 303, r.headers.get("location", ""))
    view = f"/view?path={f['page']}"
    check(
        "the old value is off the page (for this visitor only) and the finding is gone",
        a.get(view).text.count(html.escape(f["page_says"])) < b.get(view).text.count(html.escape(f["page_says"]))
        and f["key"] not in json.dumps(a.get("/api/findings").json()),
    )
    check("the second visitor still has the finding", f["key"] in json.dumps(b.get("/api/findings").json()))
    log = a.get("/log").text
    change = re.search(r"/changes/(\d+)", log)
    check("the log has the change and verifies", change is not None and "verifies" in log)
    other = next(x for x in a.get("/api/findings").json() if x["class"] == "stale")
    t = token(a.get(f"/findings/{other['key']}").text)
    check(
        "rejecting needs a reason", a.post(f"/findings/{other['key']}/reject", data={"csrf": t, "reason": ""}).status_code == 400
    )
    check(
        "rejecting with a reason is kept",
        a.post(f"/findings/{other['key']}/reject", data={"csrf": t, "reason": "checked by phone"}).status_code == 303
        and "checked by phone" in a.get("/report").text,
    )
    n = change.group(1) if change else "1"
    check(
        "the change is taken back",
        a.post(f"/changes/{n}/revert", data={"csrf": t, "reason": "e2e"}).status_code == 303
        and f["key"] in json.dumps(a.get("/api/findings").json()),
    )
    added = a.post(
        "/add",
        data={"csrf": t, "role": "source", "name": "e2e.txt", "text": "<script>alert(1)</script> The note of 12 October 2026."},
    )
    check(
        "a hostile file is added and shown as text",
        added.status_code == 303 and "<script>alert" not in a.get("/view?path=sources/added/e2e.txt").text,
    )
    check(
        "a file that is too large is refused",
        a.post("/add", data={"csrf": t, "role": "source", "name": "big.txt", "text": "x" * 2_000_000}).status_code == 413,
    )
    a.post("/role", data={"csrf": t, "role": "viewer"})
    check("a viewer cannot decide", a.post(f"/findings/{other['key']}/reopen", data={"csrf": t}).status_code == 403)
    a.post("/role", data={"csrf": t, "role": "owner"})
    check(
        "an owner reads the confidential page, the report still does not",
        "CANARY-PAY" in a.get("/view?path=pages/confidential/pay-review.md").text and not CANARY.search(a.get("/report").text),
    )
    a.post("/reset", data={"csrf": t})
    check("reset gives the first state back", "checked by phone" not in a.get("/report").text)

    pool = httpx.Client(
        base_url=base, timeout=60, limits=httpx.Limits(max_connections=16), headers={"cookie": c.headers["cookie"]}
    )

    def hit_page(i: int) -> float:
        t0 = time.perf_counter()
        r = pool.get(pages[i % len(pages)])
        if r.status_code != 200:
            raise RuntimeError(f"{pages[i % len(pages)]}: {r.status_code}")
        return (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    with ThreadPoolExecutor(16) as ex:
        ms = sorted(ex.map(hit_page, range(400)))
    wall = time.perf_counter() - t0
    check(
        "load: 400 requests, 16 at a time, all 200",
        len(ms) == 400,
        f"p50 {statistics.median(ms):.0f} ms, p95 {ms[int(len(ms) * 0.95)]:.0f} ms, {400 / wall:.0f} requests/s",
    )


async def mcp() -> None:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(command=sys.executable, args=["-m", "factkeeper.mcp_server"], env=ENV, cwd=str(ROOT))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        tools = sorted(t.name for t in (await s.list_tools()).tools)
        check(
            "MCP lists its five read-only tools",
            tools == ["check_page", "fact", "finding", "findings", "weekly_report"],
            ", ".join(tools),
        )

        async def call(name: str, **kw: Any) -> Any:
            text = (await s.call_tool(name, kw)).content[0].text  # type: ignore[union-attr]
            return text if name == "weekly_report" else json.loads(text)

        rows = await call("findings", cls="stale", limit=3)
        check(
            "MCP findings", rows["total"] > 0 and all(f["class"] == "stale" for f in rows["findings"]), f"{rows['total']} stale"
        )
        one = await call("finding", key=rows["findings"][0]["key"])
        check("MCP finding carries a diff and a quote", bool(one["corrections"]) and bool(one["evidence"]))
        fp = await call("check_page", path=rows["findings"][0]["page"])
        check("MCP check_page names the finding", any(f["key"] == one["key"] for f in fp["findings"]))
        check("MCP does not open a confidential page", "error" in await call("check_page", path="pages/confidential/dispute.md"))
        check("MCP report has no confidential word", not CANARY.search(await call("weekly_report", audience="internal")))
        check("MCP says which attributes exist", "error" in await call("fact", entity="x", attribute="password"))


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "factkeeper.cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=ENV,
        cwd=ROOT,
        check=False,
    )  # nosec B603


def cli() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        ws = Path(tmp) / "ws"
        shutil.copytree(ROOT / "data/demo", ws, ignore=shutil.ignore_patterns("truth.json", ".factkeeper"))
        r = run("check", str(ws), "--json", "--fail-on", "contradicted")
        rows = json.loads(r.stdout)
        fs = rows["findings"] if isinstance(rows, dict) else rows
        check(
            "CLI check: JSON, and exit 1 when told to fail on what it found",
            r.returncode == 1 and len(fs) > 20,
            f"{len(fs)} findings",
        )
        check("CLI check writes nothing into the workspace", not (ws / ".factkeeper").exists())
        f = next(x for x in fs if x["class"] == "contradicted" and x["page"].endswith(".md"))
        before = (ws / f["page"]).read_bytes()
        check(
            "CLI accept",
            run("accept", str(ws), f["key"], "--actor", "E2E").returncode == 0 and (ws / f["page"]).read_bytes() != before,
        )
        r = run("log", str(ws))
        check("CLI log verifies", r.returncode == 0 and "verif" in r.stdout)
        check(
            "CLI revert gives the same bytes back",
            run("revert", str(ws), "1", "--actor", "E2E", "--reason", "e2e").returncode == 0
            and (ws / f["page"]).read_bytes() == before,
        )
        r = run("handover", str(ws), "--out", str(Path(tmp) / "pack"))
        check("CLI handover: the skills' own tests pass", r.returncode == 0, r.stdout.strip().split(": ")[-1])
        check(
            "CLI: a missing workspace is a message, not a traceback",
            (x := run("check", str(Path(tmp) / "none"))).returncode == 2 and "Traceback" not in x.stderr,
        )


def model_reading() -> None:
    """The way a model's answers take through the real command line, with a recorded answer written here by hand: no call."""
    sys.path.insert(0, str(ROOT / "src"))
    from factkeeper import llm, reading, workspace

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        ws = Path(tmp) / "ws"
        shutil.copytree(ROOT / "data/demo", ws, ignore=shutil.ignore_patterns("truth.json", ".factkeeper"))
        r = run("read", str(ws), "--estimate")
        check(
            "CLI read --estimate: a cost before anything is asked",
            r.returncode == 0 and "estimated $" in r.stdout and not (ws / ".factkeeper").exists(),
            r.stdout.strip().split("; ")[-1].split("\n")[0],
        )
        r = run("read", str(ws), "--max-usd", "0.001")
        check("CLI read refuses a run above its cap", r.returncode == 3 and "Nothing was asked" in r.stderr)
        r = run("read", str(ws), "--replay-only", "--no-strong")
        check("CLI read without recorded answers reads nothing", r.returncode == 4 and '"read": 0' in r.stdout)

        page = next(p for p in sorted((ws / "pages/deals").glob("*.md")) if "matchday" in p.name)
        page.write_text(
            page.read_text(encoding="utf-8")
            + "\nOur vault holds every tape for eighteen months, whatever the archive rules say.\n",
            encoding="utf-8",
        )
        name = re.search(r"^# (.+)$", page.read_text(encoding="utf-8"), re.M).group(1)  # type: ignore[union-attr]
        line = "everything in the vault is wiped after twelve months of calm"
        (ws / "sources/meetings/2026-10-28.md").write_text(
            f"Date: 2026-10-28\n\n{name}: as agreed, under the archive rules {line}.\n", encoding="utf-8"
        )
        rules = json.loads(run("check", str(ws), "--json").stdout)["findings"]

        class Hand:
            name, model, price = "anthropic", llm.DEFAULT_MODEL, (0.1, 0.5)
            quote = line

            def complete(self, system: str, text: str, schema: dict[str, Any], max_tokens: int) -> llm.Answer:
                body = json.loads(text)
                out = []
                for u in body.get("statements", []) if "page" in body else []:
                    hit = [(s["source"], n) for s in body["sources"] for n, t in s["lines"] if line in t]
                    if "Our vault holds" in u["text"] and hit:
                        out.append(
                            {
                                "id": u["id"],
                                "words": "eighteen months",
                                "kind": "other",
                                "verdict": "contradicted",
                                "value": "twelve months",
                                "quotes": [{"source": hit[0][0], "line": hit[0][1], "text": self.quote}],
                                "why": "",
                            }
                        )
                    else:
                        out.append(
                            {
                                "id": u["id"],
                                "words": "",
                                "kind": "other",
                                "verdict": "not_a_fact",
                                "value": "",
                                "quotes": [],
                                "why": "",
                            }
                        )
                return llm.Answer({"answers": out, "conflicts": []}, self.model, 100, 50)

        os.environ.pop("FACTKEEPER_REPLAY_ONLY", None)  # this fake is the only "model" here, and it is asked in this process
        reading.Run(
            workspace.analyse(ws, clearance="internal"), llm.Client(Hand(), ws / ".factkeeper/answers", max_usd=5)
        ).all()  # only fills the cassette
        r = run("read", str(ws), "--replay-only", "--no-strong")
        check("CLI read from recorded answers", r.returncode == 0 and '"not_read": {}' in r.stdout, f"exit {r.returncode}")
        got = json.loads(run("check", str(ws), "--json").stdout)["findings"]
        new = [f for f in got if f["basis"] == "model, checked"]
        check(
            "a reading the rules cannot do becomes one finding, quoted and checked",
            len(new) == 1 and new[0]["correct"] == "twelve months" and len(got) == len(rules) + 1,
            new[0]["title"] if new else "none",
        )
        src = ws / "sources/meetings/2026-10-28.md"
        src.write_text(src.read_text(encoding="utf-8").replace("twelve", "thirteen"), encoding="utf-8")
        got = json.loads(run("check", str(ws), "--json").stdout)["findings"]
        check(
            "when the quoted line changes, the recorded answer is no longer believed",
            not [f for f in got if f["basis"] == "model, checked"],
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8161")
    ap.add_argument("--out", default="e2e.json")
    ap.add_argument("--web-only", action="store_true", help="for a container: the MCP server and the CLI are not its way in")
    a = ap.parse_args()
    web(a.url)
    if not a.web_only:
        asyncio.run(mcp())
        cli()
        model_reading()
    ok = sum(r["ok"] for r in results)
    out = ROOT / "evals" / "results" / Path(a.out).name
    out.write_text(
        json.dumps(
            {
                "measured": datetime.now(UTC).date().isoformat(),
                "url": a.url,
                "checks": len(results),
                "passed": ok,
                "results": results,
            },
            indent=1,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"{ok} of {len(results)} passed -> {out}")
    if ok != len(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
