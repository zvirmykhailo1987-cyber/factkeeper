# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The console: findings with their quotes, corrections a person accepts, and the log of it.

    FACTKEEPER_DEMO=1 python -m factkeeper.web          # the synthetic company, one private copy per visitor
    FACTKEEPER_WORKSPACE=path python -m factkeeper.web  # your own workspace, on this machine

No page runs a script. Everything that comes from a page, a mail or a file name is escaped. Every change needs a POST
with a token bound to the session, and every request is limited in size and number.
"""

from __future__ import annotations

import json
import math
import os
import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlencode

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from factkeeper import __version__, charts, check, cli, documents, handover, report, triage
from factkeeper import lexicon as lx
from factkeeper.check import CLASS_NAME
from factkeeper.paths import DEMO, EVALS, HOME
from factkeeper.service import MAX_UPLOAD, Desk, NotAllowed, User
from factkeeper.sessions import COOKIE, ROLES, Full, RateLimiter, Sessions
from factkeeper.store import StoreError

HERE = Path(__file__).resolve().parent
PAGE = 25
Jid = Annotated[int, PathParam(ge=1, le=2**53)]
MAX_BODY = MAX_UPLOAD + 50_000
templates = Jinja2Templates(directory=str(HERE / "templates"))

KIND = {
    "contract": "Contract",
    "amendment": "Amendment",
    "email": "E-mail",
    "crm": "CRM row",
    "meeting": "Minutes",
    "note": "Note",
    "page": "Page",
    "sheet": "Sheet",
}
VERDICT = {
    "supported": "Supported",
    "weak": "Supported (indirectly)",
    "contradicted": "Contradicted",
    "stale": "Stale",
    "unsupported": "No source",
    "unsure": "Question",
    "not_checked": "Not checked",
}
CLASS_ICON = {
    "contradicted": "x",
    "stale": "clock",
    "unsupported": "ask",
    "pages_disagree": "route",
    "missing_field": "pen",
    "duplicate_entity": "details",
    "orphan": "arrow",
}
CLASS_HELP = {
    "contradicted": "A source gives another value, and no source ever gave the page's value.",
    "stale": "An older source supports the page. A newer one changes the fact.",
    "unsupported": "No source about this subject gives the value.",
    "pages_disagree": "Two pages give different values and no source settles it.",
    "missing_field": "This type of page needs the field, and the page does not give it.",
    "duplicate_entity": "Two pages describe the same client, deal or person.",
    "orphan": "The page cannot be reached from the index.",
}


def num(n: float | None) -> str:
    return "—" if n is None else f"{n:,.0f}".replace(",", " ")


def pct(x: float | None) -> str:
    return "—" if x is None else charts.percent(x)


def day(d: date | str | None) -> str:
    if d is None or d == "":
        return "undated"
    if isinstance(d, str):
        d = datetime.fromisoformat(d).date()
    return f"{d.day} {d:%b %Y}"


def when(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d %b %Y, %H:%M")


templates.env.filters.update(
    num=num, pct=pct, day=day, when=when, quoted=lambda s: quote(str(s), safe=""), basename=posixpath.basename
)
templates.env.globals.update(
    CLASS_NAME=CLASS_NAME,
    CLASS_ICON=CLASS_ICON,
    CLASS_HELP=CLASS_HELP,
    KIND=KIND,
    VERDICT=VERDICT,
    name_of=lx.name_of,
    plural=lx.plural,
    ROLES=ROLES,
)


# ── text with marks ────────────────────────────────────────────────────────────────────────────


def segments(text: str, marks: list[tuple[int, int, str, str, str]]) -> list[dict[str, str]]:
    """Cut a text at marks (start, end, css class, tooltip, link); the first mark wins where two overlap."""
    out: list[dict[str, str]] = []
    at = 0
    for s, e, cls, tip, href in sorted(marks):
        if s < at or e <= s or e > len(text):
            continue
        if s > at:
            out.append({"text": text[at:s], "cls": "", "tip": "", "href": ""})
        out.append({"text": text[s:e], "cls": cls, "tip": tip, "href": href})
        at = e
    if at < len(text):
        out.append({"text": text[at:], "cls": "", "tip": "", "href": ""})
    return out


def excerpt(doc: documents.Doc, line: int, start: int, end: int, cls: str, around: int = 3) -> list[dict[str, Any]]:
    """Lines around a place with the place marked. An HTML page is shown as the statements it was read as."""
    if doc.path.lower().endswith((".html", ".htm")):
        st = [s for s in doc.statements if not s.front]
        i = next((k for k, s in enumerate(st) if s.piece.pos and s.piece.pos[0] <= start <= s.piece.pos[-1]), 0)
        out = []
        for k in range(max(0, i - around), min(len(st), i + around + 1)):
            s = st[k]
            hit = [j for j, p in enumerate(s.piece.pos) if start <= p < end] if end > start else []
            marks = [(hit[0], hit[-1] + 1, cls, "", "")] if hit else []
            label = f"{s.label}: " if s.label else ""
            out.append(
                {
                    "n": k + 1,
                    "segs": ([{"text": label, "cls": "lab", "tip": "", "href": ""}] if label else []) + segments(s.text, marks),
                    "hit": bool(hit),
                }
            )
        return out
    lines = doc.raw.split("\n")
    out = []
    at = sum(len(x) + 1 for x in lines[: max(0, line - 1 - around)])
    for n in range(max(1, line - around), min(len(lines), line + around) + 1):
        raw = lines[n - 1]
        a, b = max(start - at, 0), min(end - at, len(raw))
        marks = [(a, b, cls, "", "")] if end > start and a < b else []
        text = raw.rstrip("\r")
        out.append({"n": n, "segs": segments(text, marks) or [{"text": " ", "cls": "", "tip": "", "href": ""}], "hit": n == line})
        at += len(raw) + 1
    return _trim(out)


def _trim(lines: list[dict[str, Any]], limit: int = 420) -> list[dict[str, Any]]:
    """A line of an export can be very long: keep the part around the mark."""
    for ln in lines:
        total = sum(len(s["text"]) for s in ln["segs"])
        if total <= limit:
            continue
        k = next((i for i, s in enumerate(ln["segs"]) if s["cls"]), 0)
        segs = []
        for i, s in enumerate(ln["segs"]):
            t = s["text"]
            if i < k and len(t) > 160:
                t = "… " + t[-150:]
            elif i >= k and not s["cls"] and len(t) > 200:
                t = t[:190] + " …"
            segs.append({**s, "text": t})
        ln["segs"] = segs
    return lines


def create_app(sessions: Sessions | None = None, background: bool = True) -> FastAPI:
    demo = os.environ.get("FACTKEEPER_DEMO") == "1"
    if sessions is None:
        ws = os.environ.get("FACTKEEPER_WORKSPACE", "")
        if not demo and not ws:
            raise RuntimeError("set FACTKEEPER_WORKSPACE to a workspace folder, or FACTKEEPER_DEMO=1")
        me = User(
            os.environ.get("FACTKEEPER_USER", "local"),
            os.environ.get("FACTKEEPER_CLEARANCE", "internal"),
            os.environ.get("FACTKEEPER_READ_ONLY") != "1",
        )
        if me.clearance not in documents.LEVELS:
            raise RuntimeError(f"FACTKEEPER_CLEARANCE is one of {', '.join(documents.LEVELS)}")
        sessions = Sessions(
            DEMO if demo else Path(ws), demo, user=me, max_open=int(os.environ.get("FACTKEEPER_MAX_SESSIONS", "60"))
        )
    ss = sessions
    secure = os.environ.get("FACTKEEPER_COOKIE_SECURE", "0" if not ss.demo else "1") == "1"
    posts = RateLimiter(
        int(os.environ.get("FACTKEEPER_POSTS_PER_IP", "60")), 600, int(os.environ.get("FACTKEEPER_POSTS_DAILY", "20000"))
    )
    gets = RateLimiter(
        int(os.environ.get("FACTKEEPER_REQUESTS_PER_IP", "600")), 60, int(os.environ.get("FACTKEEPER_REQUESTS_DAILY", "500000"))
    )
    hosts = {h.strip().lower() for h in os.environ.get("FACTKEEPER_HOSTS", "localhost,127.0.0.1,[::1]").split(",") if h.strip()}
    fresh = RateLimiter(
        int(os.environ.get("FACTKEEPER_SESSIONS_PER_IP", "20")), 3600, int(os.environ.get("FACTKEEPER_SESSIONS_DAILY", "2000"))
    )

    @asynccontextmanager
    async def life(_: FastAPI) -> AsyncIterator[None]:
        if not ss.ready.is_set():
            if background:
                ss.start()
            else:
                ss.load()
        yield
        ss.close()

    app = FastAPI(title="factkeeper", docs_url=None, redoc_url=None, openapi_url=None, lifespan=life)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    app.state.sessions = ss

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Any]) -> Response:
        length = request.headers.get("content-length", "")
        too_big = request.method == "POST" and (not length.isdigit() or int(length) > MAX_BODY)
        resp: Response
        host = re.sub(r":\d+$", "", request.headers.get("host", "").lower())
        limited = not request.url.path.startswith(("/static/", "/health"))
        if "*" not in hosts and host not in hosts:  # another name for this machine is how a web page reaches a local console
            resp = PlainTextResponse("This console does not answer to that name. Set FACTKEEPER_HOSTS to the names it has.", 400)
        elif limited and not gets.allow(request.client.host if request.client else "?"):
            resp = PlainTextResponse("Too many requests. Wait a minute.", 429, headers={"Retry-After": "60"})
        elif too_big:  # a body without a length cannot be limited before it is read
            resp = PlainTextResponse("The request is too large.", 413)
        elif request.url.path.startswith(("/static/", "/health")):
            resp = await call_next(request)
        elif not ss.ready.is_set() and request.method == "GET":
            resp = templates.TemplateResponse(
                request, "working.html", {"version": __version__}, status_code=503, headers={"Retry-After": "1"}
            )
        elif ss.error:
            resp = templates.TemplateResponse(
                request,
                "broken.html",
                {"version": __version__, "message": ss.error if not ss.demo else "The demo data could not be read."},
                status_code=500,
            )
        else:
            sid, new = ss.sid(request.cookies.get(COOKIE))
            request.state.sid, request.state.new = sid, new
            resp = await call_next(request)
            if new and "text/html" in resp.headers.get("content-type", ""):
                resp.set_cookie(COOKIE, ss.signed(sid), httponly=True, samesite="strict", secure=secure, max_age=86_400)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if not request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'none'; img-src 'self' data:; style-src 'self'; font-src 'self'; script-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return resp

    # ── helpers ──
    def desk(request: Request) -> Desk:
        return ss.read(request.state.sid)

    def user(request: Request) -> User:
        return ss.who(request.state.sid)

    def page(request: Request, template: str, status: int = 200, **ctx: Any) -> HTMLResponse:
        sid = request.state.sid
        d, u = desk(request), user(request)
        base = {
            "path": request.url.path, "version": __version__, "title_": d.cfg.title or "Knowledge base", "demo": ss.demo, "role": ss.role(sid), "user": u, "csrf": ss.csrf(sid),
            "own": ss.own(sid), "nav": {"open": len(d.findings(u)), "questions": len(d.questions(u))}, "today": d.today, "flash": request.query_params.get("done", ""),
        }  # fmt: skip
        return templates.TemplateResponse(request, template, {**base, **ctx}, status_code=status)

    def posting(request: Request, token: str) -> Desk:
        sid = request.state.sid
        ip = mine(request, token)
        if not user(request).can_decide:
            raise HTTPException(403, "Your role reads only.")
        if ss.demo and not ss.own(sid) and not fresh.allow(ip):
            raise HTTPException(429, "Too many private copies from this address. Try again later.")
        try:
            return ss.write(sid)
        except Full as exc:
            raise HTTPException(503, str(exc)) from exc

    def mine(request: Request, token: str) -> str:
        """The form belongs to this session, and the address has not sent too many."""
        if request.state.new or not ss.csrf_ok(request.state.sid, token):
            raise HTTPException(403, "The form expired. Go back, reload the page and send it again.")
        ip = request.client.host if request.client else "?"
        if not posts.allow(ip):
            raise HTTPException(429, "Too many changes in a short time. Try again in a few minutes.")
        return ip

    def go(to: str, done: str = "") -> Response:
        return Response(
            status_code=303, headers={"Location": to + (("&" if "?" in to else "?") + "done=" + done if done else "")}
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        message = exc.detail if exc.detail != "Not Found" else "There is nothing at this address."
        if request.url.path.startswith("/api/") or not hasattr(request.state, "sid"):
            return JSONResponse({"error": message}, status_code=exc.status_code)
        return page(request, "error.html", status=exc.status_code, code=exc.status_code, message=message)

    @app.exception_handler(RequestValidationError)
    async def bad_input(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "invalid parameter"}, status_code=400)
        return page(
            request, "error.html", status=400, code=400, message="The address or the form has a value that cannot be read."
        )

    @app.exception_handler(NotAllowed)
    async def hidden(request: Request, exc: NotAllowed) -> Response:
        return await http_error(
            request, StarletteHTTPException(404, "There is nothing at this address, or your role may not read it.")
        )

    @app.exception_handler(StoreError)
    async def refused(request: Request, exc: StoreError) -> Response:
        return page(request, "error.html", status=409, code=409, message=str(exc))

    # ── overview ──
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        d, u = desk(request), user(request)
        s = d.summary(u)
        fs = d.findings(u)
        months: Counter[str] = Counter()
        for f in d.view(u).facts.values():
            if f.current is not None and f.current.when and f.history:
                months[f.current.when.strftime("%Y-%m")] += 1
        year = [_month_back(d.today, k) for k in range(11, -1, -1)]
        col = [
            (
                m.strftime("%b"),
                months[m.strftime("%Y-%m")],
                f"{m:%B %Y}: {months[m.strftime('%Y-%m')]} facts changed by a newer source",
            )
            for m in year
        ]
        firsts = [next((f for f in fs if f.cls == c), None) for c in check.CLASSES]
        top = ([f for f in firsts if f is not None] + [f for f in fs if f not in firsts])[:6]
        pages_by = Counter(f.page for f in fs)
        worst = [(p, n) for p, n in pages_by.most_common(6)]
        return page(
            request, "home.html", s=s, top=top, worst=worst,
            by_class=charts.bars([(CLASS_NAME[c].split(":")[0], s["by_class"][c], "stop" if c == "contradicted" else "warn" if c == "stale" else "tool") for c in check.CLASSES], "open findings", "Open findings by class", width=480, label_w=186),
            by_month=charts.columns(col, "facts changed", "Facts that a newer source changed, by month", width=480, height=262), due=report._due(d, u),
        )  # fmt: skip

    # ── findings ──
    @app.get("/findings", response_class=HTMLResponse)
    def findings(request: Request, cls: str = "", status: str = "open", q: str = "", page_n: int = 1) -> HTMLResponse:
        d, u = desk(request), user(request)
        cls = cls if cls in check.CLASSES else ""
        status = status if status in ("open", "accepted", "rejected") else "open"
        q = q.strip()[:100]
        done = d.decisions(u)
        if status == "open":
            rows = d.findings(u)
            rows = [
                f for f in rows if (not cls or f.cls == cls) and (not q or q.lower() in f"{f.title} {f.page} {f.quote}".lower())
            ]
            decided: list[dict[str, Any]] = []
        else:
            rows = []
            decided = [x for x in reversed(done) if x["status"] == status]
            decided = [
                x
                for x in decided
                if (not cls or x["finding"].get("class") == cls) and (not q or q.lower() in json.dumps(x["finding"]).lower())
            ]
        total = len(rows) + len(decided)
        pages = max(1, math.ceil(total / PAGE))
        page_n = min(max(1, page_n), pages)
        cut = slice((page_n - 1) * PAGE, page_n * PAGE)
        params = {k: x for k, x in {"cls": cls, "status": status if status != "open" else "", "q": q}.items() if x}
        counts = Counter(f.cls for f in d.findings(u))
        return page(request, "findings.html", rows=rows[cut], decided=decided[cut], total=total, pages=pages, page_n=page_n, cls=cls, which=status, q=q, counts=counts,
                    tally={"open": len(d.findings(u)), "accepted": sum(x["status"] == "accepted" for x in done), "rejected": sum(x["status"] == "rejected" for x in done)},
                    qs=lambda **kw: "?" + urlencode({k: x for k, x in {**params, **kw}.items() if x}))  # fmt: skip

    def finding_page(request: Request, key: str, error: str = "", code: int = 200) -> HTMLResponse:
        d, u = desk(request), user(request)
        f = d.finding(key, u)
        a = d.view(u)
        options, why = d.proposals(f, u)
        doc = a.docs[f.page]
        views = []
        for e in f.evidence:
            if e.doc not in a.docs:
                continue
            src = a.docs[e.doc]
            s, t = e.start, e.end
            if e.value == "" and e.relation != "also here" and e.end <= e.start and e.shown and (i := src.raw.find(e.shown)) >= 0:
                s, t = i, i + len(e.shown)
            views.append(
                {"e": e, "lines": excerpt(src, e.line, s, t, "src" if e.relation != "also here" else "bad", 2), "doc": src}
            )
        mine = excerpt(
            doc, f.line, f.start, f.end, "bad" if f.cls in ("contradicted", "stale", "unsupported", "pages_disagree") else "soft"
        )
        fact = a.facts.get((a_canon(a, f.entity), f.attr))
        points = []
        if fact is not None and len(fact.claims) > 1:
            seen: set[tuple[Any, ...]] = set()
            for c in fact.claims:
                if c.when is None or c.mode == "negated":
                    continue
                k = (c.when, check.told(c), c.mode)
                if k in seen:
                    continue
                seen.add(k)
                now = fact.current is not None and check.same(a.registry, c.value, fact.current.value) and c.mode == "asserted"
                points.append(
                    {
                        "when": c.when,
                        "value": check.told(c),
                        "kind": KIND[a.docs[c.doc].kind],
                        "state": "now" if now else "offer" if c.mode == "proposed" else "earlier",
                    }
                )
        diffs = [
            {"p": p, "diff": p.diff(a.docs[p.path].raw, 1), "sha": d.file_sha(p.path), "digest": p.digest(a.docs[p.path].raw)}
            for p in options
        ]
        return page(request, "finding.html", status=code, f=f, mine=mine, views=views, diffs=diffs, why=why, error=error, decision=d.decision(key, u), back=d.came_back(key, u), doc=doc,
                    tl=charts.timeline(points, f"What the sources say over time: {f.title}") if len(points) > 1 else "", others=[x for x in d.findings(u) if x.page == f.page and x.key != key][:5])  # fmt: skip

    @app.get("/findings/{key}", response_class=HTMLResponse)
    def finding(request: Request, key: str) -> Response:
        d, u = desk(request), user(request)
        if d.view(u).finding(key) is None and (dec := d.decision(key, u)) is not None:
            return page(
                request, "decided.html", dec=dec, entry=next((j for j in d.store.journal() if j["id"] == dec["journal"]), None)
            )
        return finding_page(request, key)

    @app.post("/findings/{key}/accept")
    def accept(
        request: Request, key: str, csrf: str = Form(""), proposal: str = Form(""), sha: str = Form(""), digest: str = Form("")
    ) -> Response:
        d = posting(request, csrf)
        try:
            if not digest:
                raise StoreError("The form does not say which correction was shown. Look at the finding again.")
            d.accept(key, proposal[:40], user(request), sha[:64], digest[:64])
        except StoreError as exc:
            return finding_page(request, key, str(exc), 409)
        return go(f"/findings/{quote(key)}", "accepted")

    @app.post("/findings/{key}/reject")
    def reject(request: Request, key: str, csrf: str = Form(""), reason: str = Form("")) -> Response:
        d = posting(request, csrf)
        try:
            d.reject(key, reason[:500], user(request))
        except StoreError as exc:
            return finding_page(request, key, str(exc), 400)
        return go(f"/findings/{quote(key)}", "rejected")

    @app.post("/findings/{key}/reopen")
    def reopen(request: Request, key: str, csrf: str = Form("")) -> Response:
        posting(request, csrf).reopen(key, user(request))
        return go(f"/findings/{quote(key)}", "reopened")

    @app.post("/findings/{key}/minutes")
    def minutes(
        request: Request, key: str, csrf: str = Form(""), by_hand: float = Form(...), spent: float = Form(...)
    ) -> Response:
        d = posting(request, csrf)
        if d.decision(key, user(request)) is None:
            raise HTTPException(409, "Minutes are logged for a decision. Decide first.")
        d.log_minutes(key, by_hand, spent, user(request))
        return go(f"/findings/{quote(key)}", "minutes")

    @app.get("/questions", response_class=HTMLResponse)
    def questions(request: Request) -> HTMLResponse:
        d, u = desk(request), user(request)
        a = d.view(u)

        def row(q: check.Question) -> dict[str, Any]:
            at = (q.claim.start, q.claim.end) if q.claim else (0, 0)
            return {
                "q": q,
                "lines": excerpt(a.docs[q.page], q.line, *at, "soft", 1),
                "ev": [e for e in q.evidence if e.doc in a.docs],
            }

        rows = [
            {"g": g, "rows": [row(q) for q in g.questions[:8]], "more": g.questions[8:]}
            for g in triage.groups(a, d.questions(u), d.today)
        ]
        return page(
            request,
            "questions.html",
            first=rows[: triage.FIRST],
            rest=rows[triage.FIRST :],
            total=len(d.questions(u)),
            FIRST=triage.FIRST,
        )

    # ── pages and sources ──
    @app.get("/pages", response_class=HTMLResponse)
    def pages_(request: Request) -> HTMLResponse:
        return listing(request, "page")

    @app.get("/sources", response_class=HTMLResponse)
    def sources_(request: Request) -> HTMLResponse:
        return listing(request, "source")

    def listing(request: Request, role: str) -> HTMLResponse:
        d, u = desk(request), user(request)
        q = request.query_params.get("q", "").strip()[:100]
        kind = request.query_params.get("kind", "")
        fs = Counter(f.page for f in d.findings(u))
        verdicts: dict[str, Counter[str]] = defaultdict(Counter)
        for x in d.view(u).verdicts:
            verdicts[x.claim.doc][x.verdict] += 1
        used: Counter[str] = Counter()
        for x in d.view(u).verdicts:
            for e in x.evidence:
                used[e.doc] += 1
        rows: list[dict[str, Any]] = []
        for doc in d.docs(u, role):
            if (q and q.lower() not in f"{doc.path} {doc.title}".lower()) or (kind and doc.kind != kind):
                continue
            c = verdicts[doc.path]
            ok, total = c["supported"] + c["weak"], sum(c.values()) - c["not_checked"]
            rows.append(
                {
                    "doc": doc,
                    "open": fs[doc.path],
                    "ok": ok,
                    "total": total,
                    "used": used[doc.path],
                    "claims": len(d.view(u).claims[doc.path]),
                }
            )
        rows.sort(
            key=lambda r: (
                (-r["open"], r["doc"].path) if role == "page" else (-(r["doc"].when or date.min).toordinal(), r["doc"].path)
            )
        )
        pages = max(1, math.ceil(len(rows) / 40))
        n = request.query_params.get("page_n", "1")
        page_n = min(max(1, int(n) if n.isascii() and n.isdigit() and len(n) < 6 else 1), pages)
        kinds = Counter(x.kind for x in d.docs(u, role))
        params = {k: x for k, x in {"q": q, "kind": kind}.items() if x}
        return page(request, "docs.html", role_=role, rows=rows[(page_n - 1) * 40 : page_n * 40], total=len(rows), pages=pages, page_n=page_n, q=q, kind=kind, kinds=kinds,
                    unreadable=d.view(u).unreadable, qs=lambda **kw: "?" + urlencode({**params, **kw}))  # fmt: skip

    @app.get("/view", response_class=HTMLResponse)
    def view(request: Request, path: str = "", line: int = 0) -> HTMLResponse:
        d, u = desk(request), user(request)
        doc = d.doc(path[:300], u)
        a = d.view(u)
        marks: list[tuple[int, int, str, str, str]] = []
        tally: Counter[str] = Counter()
        if doc.role == "page":
            by_place = {(f.start, f.end): f for f in d.findings(u, "all") if f.page == doc.path}
            for x in a.verdicts:
                if x.claim.doc != doc.path:
                    continue
                tally[x.verdict] += 1
                f = by_place.get((x.claim.start, x.claim.end))
                cls = {
                    "supported": "ok",
                    "weak": "ok",
                    "contradicted": "bad",
                    "stale": "old",
                    "unsupported": "none",
                    "unsure": "soft",
                }.get(x.verdict, "")
                if cls:
                    src = next((e for e in x.evidence if e.doc in a.docs), None)
                    href = (
                        f"/findings/{f.key}"
                        if f
                        else f"/view?path={quote(src.doc, safe='')}&line={src.line}#L{src.line}"
                        if src
                        else ""
                    )
                    marks.append(
                        (x.claim.start, x.claim.end, cls, f"{lx.name_of(x.claim.attr)}: {VERDICT[x.verdict].lower()}", href)
                    )
        else:
            for c in a.claims[doc.path]:
                if c.attr.startswith("other"):
                    continue
                marks.append(
                    (
                        c.start,
                        c.end,
                        {"asserted": "src", "proposed": "offer", "historic": "past", "negated": "past"}[c.mode],
                        f"{lx.name_of(c.attr)} ({c.mode})",
                        "",
                    )
                )
                tally[c.mode] += 1
        if doc.path.lower().endswith((".html", ".htm")):
            lines = []
            for n, s in enumerate(doc.statements, start=1):
                inv = {p: j for j, p in enumerate(s.piece.pos)}
                mk = [(inv[b], inv[e - 1] + 1, cls, tip, href) for b, e, cls, tip, href in marks if b in inv and e - 1 in inv]
                lines.append({"n": n, "head": s.heading, "label": s.label, "segs": segments(s.text, mk)})
        else:
            lines = []
            at = 0
            for n, raw in enumerate(doc.raw.split("\n")[:4_000], start=1):
                text = raw.rstrip("\r")
                mk = [
                    (b - at, min(e - at, len(text)), cls, tip, href)
                    for b, e, cls, tip, href in marks
                    if at <= b < at + len(text) + 1
                ]
                lines.append(
                    {"n": n, "head": text.startswith("#") and doc.path.endswith(".md"), "label": "", "segs": segments(text, mk)}
                )
                at += len(raw) + 1
        return page(
            request,
            "view.html",
            doc=doc,
            lines=lines,
            hit=line,
            tally=tally,
            open=[f for f in d.findings(u) if f.page == doc.path],
            entity=a.registry.entities.get(a.registry.doc_entity.get(doc.path, "")),
        )

    # ── who and what ──
    def entity_rows(request: Request) -> list[dict[str, Any]]:
        d, u = desk(request), user(request)
        a = d.view(u)
        rows: dict[str, dict[str, Any]] = {}
        for e in a.registry.entities.values():
            if e.kind == "decision" or a.registry.rep(e.id) != e.id:
                continue
            rows[e.id] = {"e": e, "facts": 0, "open": 0}
        for (eid, _), f in a.facts.items():
            if eid in rows and f.current is not None:
                rows[eid]["facts"] += 1
        for fi in d.findings(u):
            for k in {fi.entity, a_canon(a, fi.entity)}:
                if k in rows:
                    rows[k]["open"] += 1
        return sorted(rows.values(), key=lambda r: (-r["open"], -r["facts"], r["e"].name))

    @app.get("/entities", response_class=HTMLResponse)
    def entities(request: Request, kind: str = "deal") -> HTMLResponse:
        kind = kind if kind in ("org", "deal", "person") else "deal"
        rows = entity_rows(request)
        return page(
            request,
            "entities.html",
            rows=[r for r in rows if r["e"].kind == kind],
            kind=kind,
            counts=Counter(r["e"].kind for r in rows),
            reg=desk(request).view(user(request)).registry,
        )

    @app.get("/entity", response_class=HTMLResponse)
    def entity(request: Request, id: str = "") -> HTMLResponse:
        d, u = desk(request), user(request)
        a = d.view(u)
        row = next((r for r in entity_rows(request) if r["e"].id == id), None)
        if row is None:
            raise NotAllowed(id)
        e = row["e"]
        canon = a_canon(a, e.id)
        facts = []
        for (eid, attr), f in sorted(a.facts.items()):
            if eid != canon or f.current is None:
                continue
            past: list[dict[str, Any]] = []
            for h in f.history:
                t = check.told(h)
                if not check.same(a.registry, h.value, f.current.value) and t not in [p["v"] for p in past]:
                    past.append({"v": t, "c": h})
            facts.append({"attr": attr, "f": f, "now": check.told(f.current), "past": past[:3]})
        return page(request, "entity.html", e=e, facts=facts, open=[f for f in d.findings(u) if a_canon(a, f.entity) == canon], reg=a.registry,
                    pages=[p for p in e.pages if p in a.docs])  # fmt: skip

    # ── report, handover, log ──
    @app.get("/report", response_class=HTMLResponse)
    def report_(request: Request, audience: str = "internal") -> HTMLResponse:
        audience = audience if audience in ("public", "internal") else "internal"
        return page(request, "report.html", r=report.weekly(desk(request), audience), audience=audience)

    @app.get("/report.md")
    def report_md(request: Request, audience: str = "internal") -> Response:
        text = report.markdown(report.weekly(desk(request), audience if audience in ("public", "internal") else "internal"))
        return PlainTextResponse(
            text, headers={"Content-Disposition": 'attachment; filename="weekly-report.md"'}, media_type="text/markdown"
        )

    packs: dict[str, tuple[dict[str, str], dict[str, Any]]] = {}

    def pack(request: Request) -> tuple[dict[str, str], dict[str, Any]]:
        d = desk(request)
        key = str(d.root)
        if key not in packs:
            files, res = handover.build(d.root, d)
            packs[key] = ({p: t.replace(d.root.as_posix(), "WORKSPACE") for p, t in files.items()}, res)
            while len(packs) > 8:
                packs.pop(next(iter(packs)))
        return packs[key]

    @app.get("/handover", response_class=HTMLResponse)
    def handover_(request: Request) -> HTMLResponse:
        files, res = pack(request)
        return page(request, "handover.html", files=files, res=res, skills=handover.SKILLS)

    @app.get("/handover.zip")
    def handover_zip(request: Request) -> Response:
        return Response(
            handover.zipped(pack(request)[0]),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="factkeeper-handover.zip"'},
        )

    @app.get("/log", response_class=HTMLResponse)
    def log(request: Request, page_n: int = 1) -> HTMLResponse:
        d, u = desk(request), user(request)
        rows = d.audit(u)
        pages = max(1, math.ceil(len(rows) / 40))
        page_n = min(max(1, page_n), pages)
        live = {j["id"]: j["state"] for j in d.store.journal()}
        return page(
            request,
            "log.html",
            rows=rows[(page_n - 1) * 40 : page_n * 40],
            v=d.store.verify(),
            live=live,
            pages=pages,
            page_n=page_n,
            total=len(rows),
            all_=u.may_read("confidential"),
        )

    @app.get("/changes/{jid}", response_class=HTMLResponse)
    def change(request: Request, jid: Jid) -> HTMLResponse:
        d, u = desk(request), user(request)
        entry = d.change(jid, u)
        both = d.store.change(jid)
        assert both is not None
        import difflib

        from factkeeper.propose import _shorten

        lines = list(
            difflib.unified_diff(documents.decode(both[0]).split("\n"), documents.decode(both[1]).split("\n"), lineterm="", n=1)
        )[2:]
        diff = _shorten([("@", x) if x.startswith("@@") else (x[:1], x[1:].rstrip("\r")) for x in lines])
        return page(request, "change.html", j=entry, diff=diff)

    @app.post("/changes/{jid}/revert")
    def revert(request: Request, jid: Jid, csrf: str = Form(""), reason: str = Form("")) -> Response:
        d = posting(request, csrf)
        d.revert(jid, reason[:500], user(request))
        return go("/log", "reverted")

    @app.post("/release")
    def release(request: Request, csrf: str = Form(""), path: str = Form(""), reason: str = Form("")) -> Response:
        posting(request, csrf).release(path[:300], reason[:300], user(request))
        return go("/status", "released")

    # ── adding a file, role, reset ──
    @app.get("/add", response_class=HTMLResponse)
    def add_form(request: Request) -> HTMLResponse:
        return page(request, "add.html", error="", text="", name="", limit=MAX_UPLOAD)

    @app.post("/add")
    def add(
        request: Request,
        csrf: str = Form(""),
        role: str = Form("source"),
        name: str = Form(""),
        text: str = Form(""),
        file: UploadFile | None = File(None),  # noqa: B008 - how FastAPI declares an upload
    ) -> Response:
        d = posting(request, csrf)
        data = (
            file.file.read(MAX_UPLOAD + 1) if file is not None and file.filename else text.replace("\r\n", "\n").encode("utf-8")
        )
        filename = file.filename if file is not None and file.filename else name
        try:
            rel = d.add_file(role, filename or "", data, user(request))
        except StoreError as exc:
            return page(request, "add.html", status=400, error=str(exc), text=text[:5_000], name=name[:100], limit=MAX_UPLOAD)
        return go(f"/view?path={quote(rel, safe='')}", "added")

    @app.post("/role")
    def role(request: Request, csrf: str = Form(""), role: str = Form("")) -> Response:
        mine(request, csrf)
        if not ss.demo:
            raise HTTPException(403, "There are no roles to switch here.")
        ss.set_role(request.state.sid, role)
        return go("/", "role")

    @app.post("/reset")
    def reset(request: Request, csrf: str = Form("")) -> Response:
        mine(request, csrf)
        if not ss.demo:
            raise HTTPException(403, "There is no private copy here.")
        ss.reset(request.state.sid)
        return go("/", "reset")

    # ── quality and status ──
    @app.get("/quality", response_class=HTMLResponse)
    def quality(request: Request) -> HTMLResponse:
        return page(request, "quality.html", **_quality())

    @app.get("/status", response_class=HTMLResponse)
    def status(request: Request) -> HTMLResponse:
        d, u = desk(request), user(request)
        docs = list(d.view(u).docs.values())
        levels = Counter((x.role, x.access) for x in docs)
        model_docs = sum(x.role == "source" and x.access != "confidential" for x in docs)
        return page(
            request,
            "status.html",
            levels=levels,
            kinds=Counter(x.kind for x in docs if x.role == "source"),
            s=d.summary(u),
            v=d.store.verify(),
            unreadable=d.view(u).unreadable,
            model_docs=model_docs,
            res=d.view(u).reading,
            doubt=d.markings(u) if u.may_read("confidential") else [],
            levels_=documents.LEVELS,
        )

    @app.get("/health")
    def health() -> JSONResponse:
        ok = ss.ready.is_set() and not ss.error
        return JSONResponse({"ok": ok, "version": __version__}, status_code=200 if ok else 503)

    # ── JSON ──
    @app.get("/api/summary")
    def api_summary(request: Request) -> dict[str, Any]:
        return desk(request).summary(user(request))

    @app.get("/api/findings")
    def api_findings(request: Request, cls: str = "") -> list[dict[str, Any]]:
        if cls and cls not in check.CLASSES:
            raise HTTPException(400, f"cls is one of {', '.join(check.CLASSES)}")
        return [cli.as_dict(f) for f in desk(request).findings(user(request)) if not cls or f.cls == cls]

    @app.get("/api/findings/{key}")
    def api_finding(request: Request, key: str) -> dict[str, Any]:
        return cli.as_dict(desk(request).finding(key, user(request)))

    @app.get("/api/fact")
    def api_fact(request: Request, entity: str, attr: str) -> dict[str, Any]:
        return desk(request).fact(entity[:120], attr[:40], user(request))

    return app


def a_canon(a: check.Analysis, eid: str) -> str:
    """The subject whose facts speak for this entity (a client with one deal and that deal are one)."""
    reg = a.registry
    if eid not in reg.entities:
        return eid
    e = reg.rep(eid)
    org = e if e.startswith("org:") else reg.family(e) if e.startswith("deal:") else ""
    deals = reg.deals_of(org) if org else []
    return deals[0] if len(deals) == 1 else e


def _month_back(d: date, k: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - k, 12)
    return date(y, m + 1, 1)


def _load(path: Path) -> dict[str, Any] | None:
    try:
        out: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return out
    except (OSError, ValueError):
        return None


def _quality() -> dict[str, Any]:
    latest = _load(EVALS / "results" / "latest.json")
    runs = [(n, r) for n in range(1, 9) if (r := _load(EVALS / "results" / f"first-run-batch{n}.json"))]
    sets = []
    if latest:
        for key, label in (
            ("dev_synthetic", "Generated workspaces (development seeds)"),
            ("dev_handwritten", "Hand-written workspaces (after the rules were fixed on them)"),
        ):
            sets.append({"key": key, "label": label, "s": latest[key], **_panels(latest[key])})
    return {
        "latest": latest,
        "sets": sets,
        "runs": [{"n": n, "r": r, **_panels(r)} for n, r in runs],
        "mutation": _load(HOME / "docs" / "mutation-results.json"),
        "sim": _load(HOME / "docs" / "simulation.json"),
        "blind": _load(EVALS / "results" / "blind-rules-only.json"),
        "blind2": _load(EVALS / "results" / "blind-rules-only-0.2.json"),
        "asked": _load(HOME / "docs" / "questions-check.json"),
        "model": _load(EVALS / "results" / "model.json"),
        "reading": _load(HOME / "docs" / "reading-check.json"),
        "classes": check.CLASSES,
    }


def _panels(s: dict[str, Any]) -> dict[str, Any]:
    c = s["factkeeper"]["classes"]

    def rows(m: str, of_faults: bool) -> list[dict[str, Any]]:
        out = []
        for x in (*check.CLASSES, "all"):
            r = c[x]
            total = r["faults"] if of_faults else r["found"] + r["false_alarms"]
            label = CLASS_NAME.get(x, "All classes").split(":")[0]
            out.append(
                {
                    "label": label,
                    "value": r[m],
                    "ci": r[m + "_ci95"],
                    "n": f"{r['found']} of {total}",
                    "cls": "all" if x == "all" else "",
                }
            )
        return out

    return {
        "recall": charts.intervals(rows("recall", True), "Recall by class"),
        "precision": charts.intervals(rows("precision", False), "Precision by class"),
    }


def main() -> None:
    import uvicorn

    uvicorn.run("factkeeper.web:create_app", factory=True, host="127.0.0.1", port=int(os.environ.get("PORT", "8161")))


if __name__ == "__main__":
    main()
