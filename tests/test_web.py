# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The console under hostile or odd input, isolation between visitors, and a full cycle through HTTP."""

from __future__ import annotations

import io
import json
import re
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from conftest import BOSS, DEMO, INDEX, PAGE, ROOT, swap
from fastapi.testclient import TestClient

from factkeeper import charts, sessions, web
from factkeeper.service import User
from factkeeper.sessions import COOKIE, RateLimiter, Sessions

DEAL = "pages/deals/otter.md"
EVIL = "<script>alert(1)</script><img src=x onerror=alert(2)>"


def app(root: Path, demo: bool = False, **kw: Any) -> TestClient:
    return TestClient(web.create_app(Sessions(root, demo, **kw), background=False), base_url="http://testserver")


@pytest.fixture
def client(make: Callable[..., Path], monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., TestClient]]:
    opened: list[TestClient] = []
    monkeypatch.setenv("FACTKEEPER_COOKIE_SECURE", "0")

    def build(files: dict[str, Any] | None = None, demo: bool = False, root: Path | None = None, **kw: Any) -> TestClient:
        c = app(root or make(files), demo, **kw)
        c.__enter__()
        opened.append(c)
        return c

    yield build
    for c in opened:
        c.__exit__(None, None, None)


def token(c: TestClient) -> str:
    t = c.get("/add").text
    m = re.search(r'name="csrf" value="([0-9a-f]{64})"', t)
    if m is None:  # a local reader has no form: take the token of the session
        return str(c.app.state.sessions.csrf(c.cookies[COOKIE]))  # type: ignore[attr-defined]
    return m.group(1)


def keys(c: TestClient, query: str = "") -> list[str]:
    return list(dict.fromkeys(re.findall(r'href="/findings/([0-9a-f]{16})"', c.get("/findings" + query).text)))


def form(c: TestClient, key: str) -> dict[str, str]:
    t = c.get(f"/findings/{key}").text
    return {
        "csrf": token(c),
        "proposal": re.search(r'name="proposal" value="([\w-]+)"', t).group(1),
        "sha": re.search(r'name="sha" value="(\w+)"', t).group(1),
        "digest": re.search(r'name="digest" value="(\w+)"', t).group(1),
    }  # type: ignore[union-attr]


WRONG = {DEAL: swap("€48,000", "€49,000")}
PAGES = [
    "/",
    "/findings",
    "/findings?status=accepted",
    "/findings?status=rejected",
    "/questions",
    "/pages",
    "/sources",
    "/entities",
    "/entities?kind=org",
    "/entities?kind=person",
    "/report",
    "/report?audience=public",
    "/handover",
    "/log",
    "/add",
    "/quality",
    "/status",
]


def test_every_page_answers_with_the_headers(client: Callable[..., TestClient]) -> None:
    c = client(WRONG)
    for p in [*PAGES, f"/findings/{keys(c)[0]}", f"/view?path={quote(DEAL, safe='')}", "/nope"]:
        r = c.get(p)
        assert r.status_code == (404 if p == "/nope" else 200), p
        csp = r.headers["content-security-policy"]
        assert (
            "script-src 'none'" in csp and "default-src 'none'" in csp and "frame-ancestors 'none'" in csp and "unsafe" not in csp
        )
        assert (
            r.headers["x-content-type-options"] == "nosniff"
            and r.headers["x-frame-options"] == "DENY"
            and r.headers["cache-control"] == "no-store"
        )
        assert "<script" not in r.text and " style=" not in r.text and not re.search(r'(?:src|href)="https?://', r.text), p


def test_text_from_pages_mails_and_names_is_escaped(client: Callable[..., TestClient]) -> None:
    page = (
        swap("# Otter Cup Film", "# Otter Cup Film").replace("€48,000 in total", f"€49,000 in total {EVIL}")
        + f"\nThere is a kill fee of €4,500 {EVIL}.\n"
    )
    mailtext = f'From: "{EVIL}" <a@x.example>\nSubject: {EVIL}\nDate: Mon, 04 May 2026 09:00:00 +0100\nContent-Type: text/plain\n\nOtter Cup Film fee is €51,000 {EVIL}\n'
    c = client(
        {
            DEAL: page,
            "pages/x.md": f"# {EVIL}\n\n[{EVIL}](javascript:alert(1))\n",
            "sources/email/x.eml": mailtext,
            "sources/crm/staff.csv": "Name,Email,Role\nMia Stone,mia@harbour.example,Producer\nEve <b>Bold</b>,e@harbour.example,Boss\n",
        }
    )
    for p in [
        "/",
        "/findings",
        "/pages",
        "/sources",
        "/questions",
        "/report",
        "/entities?kind=person",
        f"/view?path={quote(DEAL, safe='')}",
        "/view?path=pages%2Fx.md",
        "/view?path=sources%2Femail%2Fx.eml",
        *(f"/findings/{k}" for k in keys(c)),
        f"/findings?q={quote(EVIL)}",
    ]:
        t = c.get(p).text
        assert "<script>alert" not in t and "<img src=x" not in t and 'href="javascript' not in t and "<b>Bold" not in t, p
    assert "&lt;script&gt;" in c.get(f"/view?path={quote(DEAL, safe='')}").text


def test_odd_parameters_never_break_a_page(client: Callable[..., TestClient]) -> None:
    c = client(WRONG)
    for p in (
        "/findings?page_n=-5",
        "/findings?page_n=99999",
        "/findings?cls=<x>&status=evil&q=" + "a" * 5000,
        "/pages?page_n=abc",
        "/pages?page_n=999999999999",
        "/pages?kind=zzz",
        "/entities?kind=x",
        "/report?audience=confidential",
        "/log?page_n=-1",
        f"/view?path={quote(DEAL, safe='')}&line=-7",
    ):
        assert c.get(p).status_code == 200, p
    for p in ("/findings?page_n=abc", "/changes/abc", f"/view?path={quote(DEAL, safe='')}&line=x"):
        assert c.get(p).status_code == 400, p
    for p in (
        "/findings/zzz",
        "/changes/7",
        "/entity?id=x",
        "/view",
        "/view?path=" + "../" * 50 + "etc/passwd",
        "/view?path=factkeeper.toml",
        "/static/../app.py",
    ):
        assert c.get(p).status_code == 404, p
    assert (
        c.get("/api/findings?cls=x").status_code == 400
        and c.get("/api/findings/zzz").json()["error"]
        and c.get("/api/nope").status_code == 404
        and c.get("/api/fact").status_code == 400
    )
    assert (
        c.get("/api/summary").json()["open"] == 1
        and c.get("/api/fact?entity=Otter+Cup+Film&attr=end").json()["facts"][0]["value"] == "31 January 2027"
    )
    assert (
        c.get("/api/findings").json()[0]["class"] == "contradicted"
        and c.get(f"/api/findings/{keys(c)[0]}").json()["page_says"] == "€49,000"
    )


def test_a_post_needs_the_sessions_own_token(client: Callable[..., TestClient]) -> None:
    c = client(WRONG)
    key = keys(c)[0]
    data = form(c, key)
    for bad in ({**data, "csrf": ""}, {**data, "csrf": "0" * 64}):
        assert c.post(f"/findings/{key}/accept", data=bad).status_code == 403
    other = TestClient(c.app, base_url="http://testserver")  # another browser with the first one's token
    other.get("/")
    assert other.post(f"/findings/{key}/accept", data=data).status_code == 403
    bare = TestClient(c.app, base_url="http://testserver")
    assert bare.post(f"/findings/{key}/accept", data=data).status_code == 403
    for p in ("/findings/x/reject", "/findings/x/reopen", "/changes/1/revert", "/add"):
        assert c.post(p, data={}).status_code == 403, p
    assert c.post(f"/findings/{key}/minutes", data={"csrf": "x", "by_hand": "1", "spent": "1"}).status_code == 403
    assert len(keys(c)) == 1


def test_requests_are_limited_in_size_and_number(client: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTKEEPER_POSTS_PER_IP", "2")
    c = client(WRONG)
    t = token(c)
    r = c.post("/add", data={"csrf": t, "role": "source", "name": "a.md", "text": "x" * (web.MAX_BODY + 10)})
    assert r.status_code == 413
    assert (
        c.post("/add", content=iter([b"x" * 10]), headers={"content-type": "application/x-www-form-urlencoded"}).status_code
        == 413
    )  # no length given
    codes = [
        c.post(
            "/add", data={"csrf": t, "role": "source", "name": f"n{i}.md", "text": "hello"}, follow_redirects=False
        ).status_code
        for i in range(3)
    ]
    assert codes == [303, 303, 429]


def test_rate_limiter_window_day_and_memory() -> None:
    rl = RateLimiter(per_ip=2, window_s=60, daily=5, max_ips=3)
    assert rl.allow("a", 0) and rl.allow("a", 1) and not rl.allow("a", 2) and rl.allow("a", 100)
    assert rl.allow("b", 100) and rl.allow("c", 100) and not rl.allow("d", 100)  # five a day
    assert len(rl.hits) == 3
    from datetime import date

    rl.day = date(2020, 1, 1)
    assert rl.allow("e", 200)


# ── a full cycle through HTTP ──


def test_full_cycle(client: Callable[..., TestClient]) -> None:
    c = client({DEAL: swap("€48,000", "€49,000").replace("60 days", "90 days")})
    assert "2 statements are wrong today" in c.get("/").text
    key, other = keys(c)
    page = c.get(f"/findings/{key}").text
    assert "EUR 48,000" in page and "Accept and write" in page and "sources/contracts/HS-2026-01.md" in page
    r = c.post(f"/findings/{key}/accept", data=form(c, key), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/findings/{key}?done=accepted"
    assert "Written to the page" in c.get(r.headers["location"]).text
    root = c.app.state.sessions.base.root  # type: ignore[attr-defined]
    assert "€48,000" in (root / DEAL).read_text(encoding="utf-8")
    assert c.post(f"/findings/{other}/reject", data={"csrf": token(c), "reason": " "}).status_code == 400
    assert (
        c.post(
            f"/findings/{other}/reject", data={"csrf": token(c), "reason": "agreed by phone"}, follow_redirects=False
        ).status_code
        == 303
    )
    assert "agreed by phone" in c.get(f"/findings/{other}").text and "No open finding" in c.get("/findings").text
    assert (
        c.post(
            f"/findings/{key}/minutes", data={"csrf": token(c), "by_hand": "12", "spent": "2"}, follow_redirects=False
        ).status_code
        == 303
    )
    assert c.post(f"/findings/{key}/minutes", data={"csrf": token(c), "by_hand": "999", "spent": "2"}).status_code == 409
    assert c.post(f"/findings/{key}/minutes", data={"csrf": token(c), "by_hand": "x", "spent": "2"}).status_code == 400
    assert c.post("/findings/nokey/minutes", data={"csrf": token(c), "by_hand": "1", "spent": "2"}).status_code == 409
    rep = c.get("/report").text
    assert "10 minutes saved" in rep and "agreed by phone" in rep and c.get("/report.md").text.startswith("# ")
    log = c.get("/log").text
    assert (
        "verifies" in log
        and "/changes/1" in log
        and key in c.get("/findings?status=accepted").text
        and other in c.get("/findings?status=rejected").text
    )
    assert "€49,000" in c.get("/changes/1").text
    assert (
        c.post("/changes/1/revert", data={"csrf": token(c), "reason": "wrong"}, follow_redirects=False).headers["location"]
        == "/log?done=reverted"
    )
    assert "€49,000" in (root / DEAL).read_text(encoding="utf-8") and keys(c) == [key]
    assert c.post("/changes/1/revert", data={"csrf": token(c), "reason": "wrong"}).status_code == 409
    assert "no longer in the page" in c.get("/changes/1").text and c.get("/changes/2").status_code == 200
    assert (
        c.post(f"/findings/{other}/reopen", data={"csrf": token(c)}, follow_redirects=False).status_code == 303
        and len(keys(c)) == 2
    )


def test_accept_shows_why_it_is_refused(client: Callable[..., TestClient]) -> None:
    c = client(WRONG)
    key = keys(c)[0]
    data = form(c, key)
    assert c.post(f"/findings/{key}/accept", data={**data, "proposal": "other"}).status_code == 409
    for digest in ("", "0" * 64):
        r = c.post(f"/findings/{key}/accept", data={**data, "digest": digest})
        assert r.status_code == 409 and "Look at the finding again" in r.text
    root = c.app.state.sessions.base.root  # type: ignore[attr-defined]
    (root / DEAL).write_text(WRONG[DEAL] + "\nEdited.\n", encoding="utf-8", newline="\n")
    r = c.post(f"/findings/{key}/accept", data=data)
    assert r.status_code == 409 and "changed on disk" in r.text
    r = c.post(f"/findings/{key}/accept", data=data)
    assert r.status_code == 409 and "Look at" in r.text and "€49,000" in (root / DEAL).read_text(encoding="utf-8")


def test_upload_a_newer_source_makes_a_page_stale(client: Callable[..., TestClient]) -> None:
    c = client()
    assert "Everything checked matches" in c.get("/").text
    text = b"Date: 2026-06-01\n\nAgreed: the Otter Cup Film fee goes from \xe2\x82\xac48k to \xe2\x82\xac50k.\n"
    r = c.post(
        "/add",
        data={"csrf": token(c), "role": "source"},
        files={"file": ("../../call.md", text, "text/markdown")},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "sources%2Fadded%2Fcall.md" in r.headers["location"]
    assert c.get("/api/findings").json()[0]["class"] == "stale" and "statement is wrong today" in c.get("/").text
    for data, files in (
        ({"name": "a.exe", "text": "x"}, None),
        ({"name": "", "text": "x"}, None),
        ({"name": "a.md", "text": ""}, None),
        ({}, {"file": ("b.md", b"\x00\x01", "text/plain")}),
    ):
        assert c.post("/add", data={"csrf": token(c), "role": "source", **data}, files=files).status_code == 400


def test_handover_download(client: Callable[..., TestClient]) -> None:
    c = client(root=None, files={**WRONG, "pages/secret/a.md": "# A CANARY\n", "pages/index.md": INDEX})
    z = zipfile.ZipFile(io.BytesIO(c.get("/handover.zip").content))
    assert "skills/check-a-page/SKILL.md" in z.namelist() and all(".." not in n and not n.startswith("/") for n in z.namelist())
    assert str(c.app.state.sessions.base.root.as_posix()) not in c.get("/handover").text  # type: ignore[attr-defined]


# ── roles and confidentiality ──


SECRET = {
    **WRONG, "pages/secret/plan.md": "---\ntype: guide\n---\n# CANARY plan\n\nThe Otter Cup Film has a kill fee of €7,777. CANARY\n",
    "sources/secret/s.md": "Date: 2026-06-01\n\nAgreed: the Otter Cup Film notice period goes from 60 days to 75 days. CANARY\n",
}  # fmt: skip


def test_confidential_is_nowhere_without_clearance(client: Callable[..., TestClient]) -> None:
    c = client(SECRET, demo=True)
    t = token(c)
    c.post("/role", data={"csrf": t, "role": "owner"})
    secret_keys = [k for k in keys(c) if "CANARY" in c.get(f"/findings/{k}").text]
    assert len(secret_keys) == 2 and "CANARY" in c.get("/view?path=pages%2Fsecret%2Fplan.md").text
    c.post(f"/findings/{secret_keys[0]}/reject", data={"csrf": t, "reason": "CANARY reason"})
    c.post("/role", data={"csrf": t, "role": "editor"})
    for p in [
        *PAGES,
        "/report.md",
        "/api/summary",
        "/api/findings",
        "/api/fact?entity=Otter+Cup+Film&attr=notice",
        "/handover.zip",
        f"/view?path={quote(DEAL, safe='')}",
        *(f"/findings/{k}" for k in keys(c)),
        "/entity?id=deal%3Aotter%20cup%20film",
    ]:
        r = c.get(p)
        assert (
            r.status_code == 200
            and "CANARY" not in r.text.replace('"CANARY"', "").replace("&#34;CANARY&#34;", "")
            and "75 days" not in r.text
            and "7,777" not in r.text
        ), p
    for p in (
        *(f"/findings/{k}" for k in secret_keys),
        *(f"/api/findings/{k}" for k in secret_keys),
        "/view?path=pages%2Fsecret%2Fplan.md",
        "/view?path=sources%2Fsecret%2Fs.md",
    ):
        assert c.get(p).status_code == 404, p
    for k in secret_keys:
        assert (
            c.post(f"/findings/{k}/accept", data={"csrf": t, "proposal": "fix"}).status_code == 404
            and c.post(f"/findings/{k}/reopen", data={"csrf": t}).status_code == 404
        )


def test_a_viewer_sees_and_cannot_write(client: Callable[..., TestClient]) -> None:
    c = client(WRONG, demo=True)
    t = token(c)
    assert c.post("/role", data={"csrf": t, "role": "viewer"}, follow_redirects=False).status_code == 303
    key = keys(c)[0]
    assert "Your role reads only" in c.get(f"/findings/{key}").text and "Accept and write" not in c.get(f"/findings/{key}").text
    for p in (f"/findings/{key}/accept", f"/findings/{key}/reject", "/add"):
        assert c.post(p, data={"csrf": t, "reason": "x"}).status_code == 403
    c.post("/role", data={"csrf": t, "role": "emperor"})
    assert "Your role reads only" in c.get(f"/findings/{key}").text
    assert (
        c.post("/role", data={"csrf": "x", "role": "owner"}).status_code == 403
        and c.post("/reset", data={"csrf": "x"}).status_code == 403
    )


def test_local_use_has_no_roles_and_one_person(client: Callable[..., TestClient]) -> None:
    c = client(SECRET, user=User("Anna", "internal", True))
    assert "Anna" in c.get("/").text and c.post("/role", data={"csrf": token(c), "role": "owner"}).status_code == 403
    assert "CANARY" not in c.get("/pages").text and c.post("/reset", data={"csrf": token(c)}).status_code == 403


# ── visitors are isolated ──


def test_visitors_do_not_see_each_others_changes(client: Callable[..., TestClient]) -> None:
    a = client(WRONG, demo=True)
    b = TestClient(a.app, base_url="http://testserver")
    key = keys(a)[0]
    assert keys(b) == [key]
    assert a.post(f"/findings/{key}/accept", data=form(a, key), follow_redirects=False).status_code == 303
    assert keys(a) == [] and keys(b) == [key]
    ss = a.app.state.sessions  # type: ignore[attr-defined]
    assert "€49,000" in (ss.base.root / DEAL).read_text(encoding="utf-8") and "€49,000" in (ss.source / DEAL).read_text(
        encoding="utf-8"
    )
    assert ss.base.store.count() == 0 and len(ss.open) == 1


def test_almost_all_is_not_all() -> None:
    assert [charts.percent(x) for x in (1, 0.996, 0.44, 0.004, 0)] == ["100%", "99.6%", "44%", "0.4%", "0%"]


def test_the_answer_key_is_not_in_a_visitors_copy(client: Callable[..., TestClient]) -> None:
    a = client(WRONG, demo=True)
    ss = a.app.state.sessions  # type: ignore[attr-defined]
    (ss.source / "truth.json").write_text("{}", encoding="utf-8")
    key = keys(a)[0]
    a.post(f"/findings/{key}/accept", data=form(a, key), follow_redirects=False)
    copies = [root for _, root, _ in ss.open.values()]
    assert copies and not any((root / "truth.json").exists() for root in copies)


def test_a_changed_copy_says_so(client: Callable[..., TestClient]) -> None:
    a = client(WRONG, demo=True)
    key = keys(a)[0]
    a.post(f"/findings/{key}/accept", data=form(a, key), follow_redirects=False)
    ss = a.app.state.sessions  # type: ignore[attr-defined]
    assert "private copy" in a.get("/").text
    a.post("/reset", data={"csrf": token(a)})
    assert keys(a) == [key] and len(ss.open) == 0


def test_private_copies_are_bounded_and_expire(client: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch) -> None:
    c = client(WRONG, demo=True, max_open=2, ttl_s=1000)
    ss = c.app.state.sessions  # type: ignore[attr-defined]
    first, second = (ss.write(f"{i:032x}") for i in range(2))
    with pytest.raises(sessions.Full):  # both are in use: nobody loses a copy to a newcomer
        ss.write(f"{2:032x}")
    assert len(ss.open) == 2 and ss.own(f"{0:032x}")
    d, root, _ = ss.open[f"{0:032x}"]
    ss.open[f"{0:032x}"] = (d, root, time.time() - sessions.IDLE_S - 1)
    third = ss.write(f"{2:032x}")  # an idle one is given up
    assert len(ss.open) == 2 and not ss.own(f"{0:032x}") and third.root.exists()
    assert first.findings(BOSS) is not None and first.store.verify()["ok"]  # a request still in the air gets its answer
    monkeypatch.setattr(sessions, "GRACE_S", -1)
    for sid, (d, root, _) in list(ss.open.items()):
        ss.open[sid] = (d, root, time.time() - 2000)
    ss._expire()
    assert len(ss.open) == 0 and not any(x.root.exists() for x in (first, second, third))


def test_a_full_demo_says_so(client: Callable[..., TestClient]) -> None:
    c = client(WRONG, demo=True, max_open=1)
    key = keys(c)[0]
    assert c.post(f"/findings/{key}/accept", data=form(c, key), follow_redirects=False).status_code == 303
    late = TestClient(c.app, base_url="http://testserver")
    r = late.post(f"/findings/{key}/accept", data=form(late, key))
    assert r.status_code == 503 and "in use" in r.text and late.get("/findings").status_code == 200


def test_every_kind_of_request_is_limited(client: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTKEEPER_REQUESTS_PER_IP", "12")
    c = client(WRONG, demo=True)
    codes = [c.get("/findings").status_code for _ in range(16)]
    assert codes[:12] == [200] * 12 and set(codes[12:]) == {429} and c.get("/health").status_code == 200
    monkeypatch.setenv("FACTKEEPER_REQUESTS_PER_IP", "1000")
    monkeypatch.setenv("FACTKEEPER_POSTS_PER_IP", "5")
    for path, data in (("/role", {"role": "owner"}), ("/reset", {})):
        c = client(WRONG, demo=True)
        csrf = token(c)
        codes = [c.post(path, data={"csrf": csrf, **data}, follow_redirects=False).status_code for _ in range(8)]
        assert codes == [303] * 5 + [429] * 3


def test_another_name_for_this_machine_is_refused(client: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTKEEPER_HOSTS", "localhost, kb.example")
    c = client(WRONG)
    for host, code in (
        ("evil.example:8161", 400),
        ("localhost:8161", 200),
        ("KB.example", 200),
        ("", 400),
        ("localhost.evil.example", 400),
    ):
        assert c.get("/api/summary", headers={"host": host}).status_code == code
    monkeypatch.delenv("FACTKEEPER_HOSTS")
    assert client(WRONG).get("/api/summary").status_code == 400  # "testserver" is not this machine


def test_nobody_can_choose_a_session_for_somebody_else(client: Callable[..., TestClient]) -> None:
    a = client(WRONG, demo=True)
    for bad in ("a" * 32, "a" * 32 + ".", "a" * 32 + "." + "b" * 32, "%C3%A9.x"):
        b = TestClient(a.app, base_url="http://testserver", headers={"cookie": f"{COOKIE}={bad}"})
        got = b.get("/").headers.get("set-cookie", "")
        assert f"{COOKIE}=" in got and "a" * 32 not in got
    sid = a.get("/") and a.cookies[COOKIE]
    ss = a.app.state.sessions  # type: ignore[attr-defined]
    assert ss.sid(sid) == (sid.split(".")[0], False)


@pytest.mark.parametrize(
    "path, code",
    [
        ("/changes/99999999999999999999999", 400), ("/changes/-1", 400), ("/changes/0", 400), ("/changes/123", 404), ("/findings?page_n=99999999999999999999999", 200), ("/findings?page_n=-5", 200), ("/pages?page_n=%C2%B2", 200),
        ("/pages?page_n=%D9%A3", 200), ("/log?page_n=99999999999999999999999", 200), ("/view?path=pages/index.md&line=99999999999999999999", 200), ("/view?path=../../x", 404), ("/entity?id=%00", 404), ("/findings/zzz", 404),
        ("/pages?page_n=" + "9" * 5000, 200),
    ],
)  # fmt: skip
def test_odd_addresses_never_break_the_console(client: Callable[..., TestClient], path: str, code: int) -> None:
    c = client(WRONG)
    assert c.get(path).status_code == code
    assert c.post("/changes/99999999999999999999999/revert", data={"csrf": token(c)}).status_code == 400


def test_a_slow_upload_does_not_stop_the_others(client: Callable[..., TestClient]) -> None:
    from inspect import iscoroutinefunction

    c = client(WRONG, demo=True)
    route = next(r for r in c.app.routes if getattr(r, "path", "") == "/add" and "POST" in r.methods)  # type: ignore[attr-defined]
    assert not iscoroutinefunction(route.endpoint)  # it runs in a thread, not on the loop everybody shares
    big = "Account,Note\n" + 'a"' * 30_000
    r = c.post("/add", data={"csrf": token(c), "role": "source", "name": "x.csv", "text": big}, follow_redirects=False)
    assert r.status_code in (303, 400, 413)
    many = "Account,Domain\n" + "".join(f"Klient{i},k{i}.example\n" for i in range(4_000))
    r = c.post("/add", data={"csrf": token(c), "role": "source", "name": "y.csv", "text": many})
    assert r.status_code == 400 and "factkeeper import" in r.text


def test_number_of_private_copies_per_address_is_limited(
    client: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTKEEPER_SESSIONS_PER_IP", "1")
    a = client(WRONG, demo=True)
    b = TestClient(a.app, base_url="http://testserver")
    key = keys(a)[0]
    assert a.post(f"/findings/{key}/accept", data=form(a, key), follow_redirects=False).status_code == 303
    assert b.post(f"/findings/{key}/accept", data=form(b, key)).status_code == 429


def test_session_cookie(client: Callable[..., TestClient]) -> None:
    c = client(WRONG, demo=True)
    r = c.get("/")
    cookie = r.headers["set-cookie"]
    assert (
        "HttpOnly" in cookie and "SameSite=strict" in cookie and re.search(rf"{COOKIE}=[0-9a-f]{{32}}\.[0-9a-f]{{32}};", cookie)
    )
    assert "set-cookie" not in c.get("/").headers
    bad = TestClient(c.app, base_url="http://testserver", cookies={COOKIE: "../../etc"})
    assert re.search(rf"{COOKIE}=[0-9a-f]{{32}}\.[0-9a-f]{{32}};", bad.get("/").headers["set-cookie"])
    ss = c.app.state.sessions  # type: ignore[attr-defined]
    assert ss.csrf("a" * 32) != ss.csrf("b" * 32) and not ss.csrf_ok("a" * 32, "é")


def test_secure_cookie_in_demo_by_default(make: Callable[..., Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FACTKEEPER_COOKIE_SECURE", raising=False)
    with app(make(WRONG), True) as c:
        assert "Secure" in c.get("/").headers["set-cookie"]


# ── start-up ──


def test_loading_and_broken_workspaces_say_so(make: Callable[..., Path]) -> None:
    s = Sessions(make(WRONG), False)
    c = TestClient(web.create_app(s, background=False), base_url="http://testserver")  # not started: nothing is ready
    r = c.get("/")
    assert (
        r.status_code == 503
        and "Reading pages and sources" in r.text
        and 'http-equiv="refresh"' in r.text
        and c.get("/health").status_code == 503
        and c.get("/static/app.css").status_code == 200
    )
    with app(make({"factkeeper.toml": "[broken"})) as bad:
        r = bad.get("/")
        assert (
            r.status_code == 500
            and "cannot be read" in r.text
            and "factkeeper.toml" in r.text
            and bad.get("/health").status_code == 503
        )
    with app(make({"factkeeper.toml": "[broken"}), True) as bad:
        assert "factkeeper.toml" not in bad.get("/").text  # a public demo does not talk about its files


def test_background_start(make: Callable[..., Path]) -> None:
    s = Sessions(make(WRONG), False)
    with TestClient(web.create_app(s), base_url="http://testserver") as c:
        assert s.ready.wait(20)
        assert c.get("/health").json()["ok"] is True and c.get("/").status_code == 200


def test_create_app_from_the_environment(make: Callable[..., Path], monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("FACTKEEPER_DEMO", "FACTKEEPER_WORKSPACE", "FACTKEEPER_CLEARANCE"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="FACTKEEPER_WORKSPACE"):
        web.create_app()
    monkeypatch.setenv("FACTKEEPER_WORKSPACE", str(make(WRONG)))
    monkeypatch.setenv("FACTKEEPER_CLEARANCE", "cosmic")
    with pytest.raises(RuntimeError, match="FACTKEEPER_CLEARANCE"):
        web.create_app()
    monkeypatch.setenv("FACTKEEPER_CLEARANCE", "internal")
    monkeypatch.setenv("FACTKEEPER_READ_ONLY", "1")
    with TestClient(web.create_app(background=False), base_url="http://testserver") as c:
        assert "Your role reads only" in c.get("/add").text


def test_the_demo_as_it_ships(client: Callable[..., TestClient]) -> None:
    c = client(root=DEMO, demo=True)
    t = c.get("/").text
    # 19 questions: the fees of the deal sheet say no period and their sources do (second audit, item 1)
    assert "17 statements are wrong today, 39 findings in all" in t and c.get("/api/summary").json()["questions"] == 19
    for k in keys(c)[:25]:
        assert c.get(f"/findings/{k}").status_code == 200
    for p in re.findall(r'href="(/view\?path=[^"]+)"', c.get("/pages").text + c.get("/sources").text)[:60]:
        assert c.get(p.replace("&amp;", "&")).status_code == 200
    for p in re.findall(r'href="(/entity\?id=[^"]+)"', c.get("/entities").text + c.get("/entities?kind=org").text):
        assert c.get(p).status_code == 200
    assert c.get("/entity?id=" + quote("person:mara bellini")).status_code == 200
    assert "Rules only: first run on texts the rules had not seen" in c.get("/quality").text


def test_quality_page_without_results(client: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    c = client(WRONG)
    monkeypatch.setattr(web, "EVALS", tmp_path)
    assert "has not been run" in c.get("/quality").text


# ── pieces ──


def test_segments_and_excerpts() -> None:
    s = web.segments("abcdef", [(1, 3, "x", "", ""), (2, 4, "y", "", ""), (5, 99, "z", "", ""), (4, 4, "w", "", "")])
    assert [(p["text"], p["cls"]) for p in s] == [("a", ""), ("bc", "x"), ("def", "")]
    long = web._trim([{"segs": [{"text": "a" * 500, "cls": ""}, {"text": "HIT", "cls": "bad"}, {"text": "b" * 500, "cls": ""}]}])
    assert sum(len(x["text"]) for x in long[0]["segs"]) < 400 and long[0]["segs"][1]["text"] == "HIT"
    assert web.day(None) == "undated" and web.num(None) == "—" and web.pct(0.5) == "50%" and web.num(12345) == "12 345"


def test_charts_have_axes_units_and_escape() -> None:
    from datetime import date

    b = charts.bars([("<x>", 7, "tool"), ("none", 0, "tool")], "things", "T & U")
    assert "&lt;x&gt;" in b and "things" in b and 'class="axis"' in b and 'aria-label="T &amp; U"' in b and 'width="0.0"' in b
    c = charts.columns([("Jan", 3, "tip"), ("Feb", 0, "tip")], "facts", "T")
    assert "facts" in c and c.count('<rect class="tool"') == 2
    i = charts.intervals(
        [
            {"label": "a", "value": 0.5, "ci": [0.2, 0.8], "n": "1 of 2", "cls": ""},
            {"label": "b", "value": None, "ci": None, "n": "", "cls": ""},
            {"label": "c", "value": 1.0, "ci": None, "n": "x", "cls": "all"},
        ],
        "T",
    )
    assert "50%" in i and "no case" in i and 'class="dot all"' in i
    t = charts.timeline(
        [
            {"when": date(2026, 1, 1), "value": "<b>", "kind": "Contract", "state": "earlier"},
            {"when": date(2026, 2, 1), "value": "x" * 60, "kind": "E-mail", "state": "now"},
            {"when": None, "value": "", "kind": "", "state": "now"},
        ],
        "T",
    )
    assert "&lt;b&gt;" in t and "1 Jan 2026" in t and "x" * 35 not in t.replace("x" * 60, "", 1)
    assert charts.timeline([], "T") == "" and "1 Jan 2026" in charts.timeline(
        [{"when": date(2026, 1, 1), "value": "a", "kind": "k", "state": "now"}], "T"
    )
    assert charts.bars([], "u", "t") and charts._nice(30_000) == 10_000


def test_roles_are_complete() -> None:
    assert (
        set(sessions.ROLES) == {"viewer", "editor", "owner"}
        and not sessions.ROLES["viewer"][2]
        and sessions.ROLES["editor"][1] == "internal"
    )
    assert PAGE in (PAGE,)


def test_quality_says_what_was_and_was_not_measured(
    client: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    c = client()
    bare = tmp_path / "bare"  # the numbers as they are, but without a model run
    (bare / "results").mkdir(parents=True)
    for p in (ROOT / "evals/results").glob("*.json"):
        if p.name != "model.json":
            (bare / "results" / p.name).write_bytes(p.read_bytes())
    monkeypatch.setattr(web, "EVALS", bare)
    t = c.get("/quality").text
    assert (
        "51<small>of 123" in t
        and "143" in t
        and "No model has been run" in t
        and "of 86" in t
        and "41<small>of 123" in t
        and "164" in t
        and "Hits at a planted place" in t
    )
    part = {
        "classes": {"all": {"faults": 9, "found": 7, "false_alarms": 1, "recall": 7 / 9, "precision": 7 / 8}},
        "questions_for_a_person": 3,
    }
    model = {
        "models": {"model": "cheap-one", "strong_model": "strong-one"},
        "usd": 0.12,
        "calls": 34,
        "sets": {"batch1": {"rules": part, "model": part, "rules_and_model": part}},
    }
    (tmp_path / "results").mkdir()
    (tmp_path / "results/latest.json").write_bytes((ROOT / "evals/results/latest.json").read_bytes())
    (tmp_path / "results/model.json").write_text(json.dumps(model), encoding="utf-8")
    monkeypatch.setattr(web, "EVALS", tmp_path)
    t = c.get("/quality").text
    assert "cheap-one" in t and "strong-one" in t and "$0.12 for 34 calls" in t and "model, checked by code" in t
