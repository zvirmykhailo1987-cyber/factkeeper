# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Who a request is, and which workspace it works on.

Demo: every visitor starts on one shared, never-written copy of the synthetic workspace; the first decision or upload
gives them a private copy that only their cookie opens and that disappears later. Own use: one workspace, one person.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections import OrderedDict, deque
from datetime import date
from pathlib import Path

from factkeeper.service import Desk, User

IDLE_S = 600  # a private copy nobody used for this long may be given up for another visitor
GRACE_S = 120  # how long a copy that was given up stays usable for requests that are still in the air

COOKIE = "fk_session"
ROLES = {
    "viewer": ("Viewer", "internal", False, "reads everything internal, decides nothing"),
    "editor": ("Editor", "internal", True, "reads everything internal and decides"),
    "owner": ("Owner", "confidential", True, "also reads confidential pages and sources"),
}
_SID = re.compile(r"^[0-9a-f]{32}$")


class Full(RuntimeError):
    """Every private copy is in use."""


class RateLimiter:
    """Per-address sliding window and a global daily cap, bounded memory (an LRU of addresses)."""

    def __init__(self, per_ip: int, window_s: int, daily: int, max_ips: int = 10_000) -> None:
        self.per_ip, self.window_s, self.daily, self.max_ips = per_ip, window_s, daily, max_ips
        self.hits: OrderedDict[str, deque[float]] = OrderedDict()
        self.day, self.count = date.today(), 0
        self.lock = threading.Lock()

    def allow(self, ip: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self.lock:
            if date.today() != self.day:
                self.day, self.count = date.today(), 0
            q = self.hits.pop(ip, deque())
            while q and now - q[0] > self.window_s:
                q.popleft()
            self.hits[ip] = q
            while len(self.hits) > self.max_ips:
                self.hits.popitem(last=False)
            if len(q) >= self.per_ip or self.count >= self.daily:
                return False
            q.append(now)
            self.count += 1
            return True


class Sessions:
    def __init__(self, source: Path, demo: bool, *, max_open: int = 60, ttl_s: int = 7_200, user: User | None = None) -> None:
        self.source, self.demo, self.max_open, self.ttl_s = source, demo, max_open, ttl_s
        self.secret = os.environ.get("FACTKEEPER_SECRET", "").encode() or secrets.token_bytes(32)
        self.lock = threading.RLock()
        self.roles: OrderedDict[str, str] = OrderedDict()
        self.open: OrderedDict[str, tuple[Desk, Path, float]] = OrderedDict()
        self.retired: list[tuple[Desk, Path, float]] = []
        self.user = user or User("local")
        self.tmp: tempfile.TemporaryDirectory[str] | None = None
        self.ready = threading.Event()
        self.error = ""
        self._base: Desk | None = None

    def start(self) -> None:
        """Read the workspace in the background: the first page says it is working instead of hanging."""
        threading.Thread(target=self.load, daemon=True).start()

    def load(self) -> None:
        try:
            if self.demo:
                self.tmp = tempfile.TemporaryDirectory(prefix="factkeeper-", ignore_cleanup_errors=True)
                base = Path(self.tmp.name) / "base"
                self._copy(base)
                desk = Desk(base)
            else:
                desk = Desk(self.source)
            desk.refresh()
            self._base = desk
        except Exception as exc:  # shown on the page: a workspace that cannot be read must not look like an empty one
            self.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        self.ready.set()

    @property
    def base(self) -> Desk:
        assert self._base is not None
        return self._base

    def _copy(self, to: Path) -> None:
        shutil.copytree(self.source, to, ignore=shutil.ignore_patterns(".factkeeper", "truth.json"))

    # ── identity ──
    def sid(self, cookie: str | None) -> tuple[str, bool]:
        """(session id, is it new). Only a cookie this process signed names a session: nobody can choose one for another."""
        sid, _, sig = (cookie or "").partition(".")
        ok = bool(_SID.match(sid)) and hmac.compare_digest(self.signed(sid).encode(), (cookie or "").encode("utf-8", "replace"))
        return (sid, False) if ok and sig else (secrets.token_hex(16), True)

    def signed(self, sid: str) -> str:
        return f"{sid}.{hmac.new(self.secret, b'sid:' + sid.encode(), hashlib.sha256).hexdigest()[:32]}"

    def csrf(self, sid: str) -> str:
        return hmac.new(self.secret, b"csrf:" + sid.encode(), hashlib.sha256).hexdigest()

    def csrf_ok(self, sid: str, token: str) -> bool:
        return hmac.compare_digest(self.csrf(sid).encode(), token.encode("utf-8", "replace"))

    def role(self, sid: str) -> str:
        with self.lock:
            return self.roles.get(sid, "editor")

    def set_role(self, sid: str, role: str) -> None:
        if role not in ROLES:
            return
        with self.lock:
            self.roles.pop(sid, None)
            self.roles[sid] = role
            while len(self.roles) > 5_000:
                self.roles.popitem(last=False)

    def who(self, sid: str) -> User:
        if not self.demo:
            return self.user
        name, clearance, decides, _ = ROLES[self.role(sid)]
        return User(f"Visitor ({name.lower()})", clearance, decides)

    # ── workspaces ──
    def read(self, sid: str) -> Desk:
        with self.lock:
            hit = self.open.get(sid)
            if hit is None or not self.demo:
                return self.base
            self.open.move_to_end(sid)
            self.open[sid] = (hit[0], hit[1], time.time())
            return hit[0]

    def own(self, sid: str) -> bool:
        with self.lock:
            return sid in self.open

    def write(self, sid: str) -> Desk:
        """The desk to write to: the visitor's private copy, made on the first write."""
        if not self.demo:
            return self.base
        with self.lock:
            self._expire()
            if sid not in self.open:
                assert self.tmp is not None
                root = Path(self.tmp.name) / f"s-{secrets.token_hex(12)}"
                self._copy(root)
                desk = Desk(root)
                desk.refresh()
                self.open[sid] = (desk, root, time.time())
            return self.read(sid)

    def reset(self, sid: str) -> None:
        with self.lock:
            hit = self.open.pop(sid, None)
            if hit:
                self.retired.append((hit[0], hit[1], time.time()))
            self._sweep()

    def _sweep(self, all_: bool = False) -> None:
        """Close what was given up long enough ago: a request that was already reading it has answered by then."""
        now = time.time()
        for desk, root, _ in [x for x in self.retired if all_ or now - x[2] > GRACE_S]:
            desk.close()
            shutil.rmtree(root, ignore_errors=True)
            self.retired = [x for x in self.retired if x[1] != root]

    def _expire(self) -> None:
        now = time.time()
        for sid in [s for s, (_, _, t) in self.open.items() if now - t > self.ttl_s]:
            self.reset(sid)
        while len(self.open) >= self.max_open:
            oldest = next(iter(self.open))
            if now - self.open[oldest][2] < IDLE_S:
                raise Full(
                    "Every private copy of the demo is in use. Reading works; try to change something again in a few minutes."
                )
            self.reset(oldest)

    def close(self) -> None:
        for sid in list(self.open):
            self.reset(sid)
        self._sweep(True)
        if self._base is not None:
            self._base.close()
        if self.tmp is not None:
            self.tmp.cleanup()
