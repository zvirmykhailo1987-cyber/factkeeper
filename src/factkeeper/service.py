# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""One workspace with its decisions: what the command line, the console and the MCP server all use."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from factkeeper import check, documents, llm, propose, reading, workspace
from factkeeper.check import RANK, Analysis, Finding, Question
from factkeeper.store import AuditRow, Store, StoreError, sha

MAX_UPLOAD = 150_000
MAX_STATEMENTS = 3_000  # of one file added in the console; larger exports come in on the command line
MAX_ADDED = 40
_NAME = re.compile(r"[^A-Za-z0-9._ -]+")


@dataclass(frozen=True)
class User:
    name: str
    clearance: str = "internal"  # what this person may read
    can_decide: bool = True

    def may_read(self, level: str) -> bool:
        return RANK[level] <= RANK[self.clearance]


class NotAllowed(PermissionError):
    """The person may not read or do this. Pages answer as if the thing did not exist."""


def encode_like(original: bytes, text: str) -> bytes:
    """Write the file back in the encoding it came in."""
    if original.startswith(b"\xef\xbb\xbf"):
        return b"\xef\xbb\xbf" + text.removeprefix("﻿").encode("utf-8")
    try:
        original.decode("utf-8")
        return text.encode("utf-8")
    except UnicodeDecodeError:
        try:
            return text.encode("cp1252")
        except UnicodeEncodeError as exc:
            raise StoreError(
                "The new text has characters this file's encoding cannot hold: save the page as UTF-8 first."
            ) from exc


class Desk:
    """A workspace with its decisions. Every answer to a person is made from the files this person may read and from
    nothing else (``view``); the analysis of all files is only used to keep a correction from writing what it knows to be
    wrong."""

    def __init__(self, root: Path, db: Path | None = None, now: Any = None) -> None:
        self.root = root
        self.cfg = workspace.read_config(root)
        self.clock = now or (lambda: datetime.now(UTC))
        self.store = Store(root, db, self.clock)
        self.lock = threading.RLock()
        self._analysis: Analysis | None = None
        self._views: dict[str, Analysis] = {}

    @property
    def today(self) -> date:
        return self.cfg.as_of or self.clock().date()

    @property
    def analysis(self) -> Analysis:
        """All files. For the desk itself, never for what a person is shown: see ``view``."""
        with self.lock:
            return self._analysis if self._analysis is not None else self.refresh()

    def refresh(self) -> Analysis:
        with self.lock:
            full = workspace.analyse(self.root, self.cfg)
            secret = {d.path for d in full.docs.values() if d.access == "confidential"}
            secret |= {p for p, _ in full.unreadable}  # what cannot be read may carry any marking
            purge(self.root, secret)
            store = reading.Store.load(self.readings) if self.readings.exists() else None
            self._views, self._analysis = {"confidential": full}, full
            if store is not None:  # every answer is checked again against the files as they are now
                internal = self.at("internal")
                res = reading.Applied(internal, store).all()
                hidden = reading.touched(full, secret)
                for a in (internal, full) if internal is not full else (internal,):
                    mine = res if a is internal else replace(res, readings=[r for r in res.readings if r.verdict != "unsupported" or not r.unit.subjects & hidden])  # fmt: skip
                    a.findings, a.questions = reading.merge(a, mine)
                    a.reading = mine
            return full

    def at(self, level: str) -> Analysis:
        with self.lock:
            full = self.analysis
            if level not in self._views:
                self._views[level] = workspace.visible(full, level)
            return self._views[level]

    def view(self, user: User) -> Analysis:
        """The workspace as if the files this person may not read were not there."""
        return self.at(user.clearance)

    @property
    def readings(self) -> Path:
        """What a model answered about this workspace, if somebody had it read."""
        return self.root / ".factkeeper" / "readings.json"

    def close(self) -> None:
        self.store.close()

    # ── reading ──
    def findings(self, user: User, status: str = "open") -> list[Finding]:
        """open: nobody decided yet, or an accepted correction was undone by hand; rejected: a person said no."""
        done = self.store.decisions()
        out = []
        for f in self.view(user).findings:
            if not user.may_read(f.access):
                continue
            d = done.get(f.key)
            state = "open" if d is None or d["status"] == "accepted" else d["status"]  # accepted and here again: it came back
            if status in ("all", state):
                out.append(f)
        return out

    def came_back(self, key: str, user: User) -> bool:
        """Accepted and written once, and wrong again."""
        d = self.store.decisions().get(key)
        return d is not None and d["status"] == "accepted" and self.view(user).finding(key) is not None

    def finding(self, key: str, user: User) -> Finding:
        f = self.view(user).finding(key)
        if f is None or not user.may_read(f.access):
            raise NotAllowed(key)
        return f

    def questions(self, user: User) -> list[Question]:
        return [q for q in self.view(user).questions if user.may_read(q.access)]

    def doc(self, path: str, user: User) -> documents.Doc:
        d = self.view(user).docs.get(path)
        if d is None or not user.may_read(d.access):
            raise NotAllowed(path)
        return d

    def docs(self, user: User, role: str) -> list[documents.Doc]:
        a = self.view(user)
        return a.pages() if role == "page" else a.sources()

    def proposals(self, f: Finding, user: User) -> tuple[list[propose.Proposal], str]:
        return propose.proposals(self.view(user), f, self.today)

    def file_sha(self, path: str) -> str:
        return sha((self.root / path).read_bytes())

    def brief(self, f: Finding) -> dict[str, Any]:
        """What the log keeps about a finding."""
        return {
            "title": f.title, "class": f.cls, "page": f.page, "line": f.line, "entity": f.entity, "attr": f.attr, "shown": f.shown,
            "correct": f.correct_shown, "access": f.access, "evidence": [f"{e.doc}:{e.line}" for e in f.evidence], "related": list(f.related),
        }  # fmt: skip

    # ── who may read what was decided ──
    def level_of(self, path: str) -> str:
        """The level of a file now; a file that is gone or cannot be read may have been anything."""
        d = self.analysis.docs.get(path)
        return d.access if d is not None else "confidential"

    def may_see(self, user: User, info: dict[str, Any], *paths: str) -> bool:
        """May this person see a record: by the level it was made with, and by the level its files have now."""
        if not user.may_read(str(info.get("access", "confidential"))):
            return False
        inner = info.get("finding", info)
        files = {p for p in paths if p} | {str(inner.get("page") or "")} | {str(x) for x in inner.get("related", [])}
        files |= {str(x).rsplit(":", 1)[0] for k in ("evidence", "sources") for x in inner.get(k) or []}
        known = [p for p in files if p.startswith(("pages/", "sources/"))]
        return all(user.may_read(self.level_of(p)) for p in known)

    def decisions(self, user: User) -> list[dict[str, Any]]:
        return [d for d in self.store.decisions().values() if self.may_see(user, {**d["finding"], "access": d["access"]})]

    def decision(self, key: str, user: User) -> dict[str, Any] | None:
        return next((d for d in self.decisions(user) if d["key"] == key), None)

    def audit(self, user: User, limit: int = 5_000) -> list[AuditRow]:
        return [r for r in self.store.audit(limit) if self.may_see(user, r.data, r.subject)]

    def change(self, jid: int, user: User) -> dict[str, Any]:
        entry = next((j for j in self.store.journal() if j["id"] == jid), None)
        if entry is None:
            raise NotAllowed(str(jid))
        data = entry["data"]
        access = data.get("access") or data.get("finding", {}).get("access", "confidential")
        if not self.may_see(user, {**data.get("finding", data), "access": access}, entry["path"]):
            raise NotAllowed(str(jid))
        return entry

    # ── deciding ──
    def _decides(self, user: User) -> None:
        if not user.can_decide:
            raise NotAllowed("read only")
        if not user.name.strip():
            raise StoreError("Say who decides: the name is kept in the log.")

    def accept(self, key: str, proposal_id: str, user: User, expected_sha: str = "", shown: str = "") -> int:
        """``expected_sha``: the file the person was looking at. ``shown``: the digest of the correction that was shown."""
        self._decides(user)
        with self.lock:
            f = self.finding(key, user)
            d = self.store.decisions().get(key)
            if d is not None and d["status"] != "accepted":
                raise StoreError("This finding is already decided.")
            options, why = self.proposals(f, user)
            p = next((x for x in options if x.id == proposal_id), None)
            if p is None:
                raise StoreError(why or "There is no such correction.")
            view = self.view(user)
            target = view.docs.get(p.path)
            if target is None:
                raise NotAllowed(p.path)
            raw = (self.root / p.path).read_bytes()
            if documents.decode(raw) != target.raw.removeprefix("\ufeff"):
                self.refresh()
                raise StoreError("The page changed on disk since the last check. Look at the finding again.")
            after = encode_like(raw, p.apply(target.raw))
            if shown and shown != p.digest(target.raw):
                raise StoreError("This is not the correction that was shown. Look at the finding again.")
            self._settles(f, p, after)
            jid = self.store.accept(
                key,
                user.name,
                p.path,
                expected_sha or sha(raw),
                after,
                self.brief(f),
                p.id,
                p.label,
                p.quotes,
                again=d is not None,
            )
            self.refresh()
            return jid

    def _settles(self, f: Finding, p: propose.Proposal, after: bytes) -> None:
        """Read the workspace as it would be: the finding must be gone, and nothing new may be wrong because of it."""
        full = self.analysis
        if not any(_place(x) == _place(f) and x.correct_shown == f.correct_shown for x in full.findings):
            raise StoreError("This correction is not written: a person who may read every file has to look at it.")
        old = full.docs[p.path]
        new = documents.parse(p.path, after, old.role, old.access, True)
        if check.RANK[new.access] > check.RANK[old.access]:
            raise StoreError("The corrected page would mark itself as one that fewer people may read: correct it by hand.")
        new.access = old.access
        b = workspace.analyse_docs({**full.docs, p.path: new}, [], self.cfg)
        before = {x.key for x in full.findings}
        if f.basis != "model, checked" and any(x.key == f.key for x in b.findings):
            raise StoreError("The correction would not settle the finding: correct it by hand.")
        worse = [
            x
            for x in b.findings
            if x.key not in before and x.cls in ("contradicted", "stale", "pages_disagree") and x.page == p.path
        ]
        if worse:
            raise StoreError("The correction would not read as the value it stands for: correct it by hand.")

    def reject(self, key: str, reason: str, user: User) -> None:
        self._decides(user)
        self.store.reject(key, user.name, reason, self.brief(self.finding(key, user)))

    def revert(self, jid: int, reason: str, user: User) -> None:
        self._decides(user)
        with self.lock:
            self.change(jid, user)
            self.store.revert(jid, user.name, reason)
            self.refresh()

    def reopen(self, key: str, user: User) -> None:
        self._decides(user)
        d = self.decision(key, user)
        if d is None:
            raise NotAllowed(key)
        self.store.reopen(key, user.name, d["access"])

    def log_minutes(self, key: str, by_hand: float, spent: float, user: User) -> None:
        self._decides(user)
        d = self.decision(key, user)
        self.store.log_minutes(key, user.name, by_hand, spent, d["access"] if d else user.clearance)

    # ── markings a person has to look at ──
    def markings(self, user: User) -> list[documents.Doc]:
        """Files kept back because words in them could be a marking. Only for people who may read them."""
        return [d for d in self.view(user).docs.values() if d.unsure]

    def release(self, path: str, reason: str, user: User) -> None:
        """A person read the file and says that it is not confidential. Holds for the file as it is now."""
        self._decides(user)
        with self.lock:
            d = self.doc(path, user)
            if not d.unsure:
                raise StoreError("Only a file on the list can be let go; a file that is marked is changed in the file itself.")
            if not reason.strip():
                raise StoreError("Say why: the reason is kept in the log.")
            data = (self.root / path).read_bytes()
            old = workspace.released_raw(self.root)
            old[path] = {"sha256": sha(data), "by": user.name, "at": self.store.stamp()}
            workspace.write_json(self.root / ".factkeeper" / "released.json", old)
            self.store.log(
                user.name,
                "release",
                path,
                {"reason": reason.strip()[:500], "why": d.unsure, "sha256": sha(data), "access": "confidential"},
            )
            self.cfg = workspace.read_config(self.root)
            self.refresh()

    # ── adding material ──
    def add_file(self, role: str, filename: str, data: bytes, user: User) -> str:
        """A new source (or page) from a person. The name is reduced to plain characters and can never leave the folder."""
        self._decides(user)
        if role not in ("page", "source"):
            raise StoreError("A file is added as a page or as a source.")
        if not data.strip():
            raise StoreError("The file is empty.")
        if len(data) > MAX_UPLOAD:
            raise StoreError(f"The file is larger than {MAX_UPLOAD // 1000} kB.")
        name = _NAME.sub("-", Path(filename.replace("\\", "/")).name).strip(" .-")[:80]
        suffix = Path(name).suffix.lower()
        allowed = documents.PAGE_SUFFIXES if role == "page" else documents.SOURCE_SUFFIXES
        if not Path(name).stem or suffix not in allowed:
            raise StoreError(f"Only {', '.join(sorted(allowed))} files are read here.")
        folder = {".eml": "email", ".csv": "crm"}.get(suffix, "added") if role == "source" else "added"
        rel = f"{role}s/{folder}/{name}"
        with self.lock:
            added = [
                d for d in self.analysis.docs if d.startswith((f"{role}s/added/", "sources/email/added-", "sources/crm/added-"))
            ]
            if len(added) >= MAX_ADDED:
                raise StoreError("Too many files were added already.")
            if folder != "added":
                rel = f"{role}s/{folder}/added-{name}"
            if (self.root / rel).exists():
                raise StoreError("A file with this name is already there.")
            try:
                doc = documents.parse(rel, data, role, *self.cfg.rule(rel))
            except documents.Unreadable as exc:
                raise StoreError(f"The file cannot be read: {exc}.") from exc
            if len(doc.statements) > MAX_STATEMENTS:
                raise StoreError(f"The file has more than {MAX_STATEMENTS:,} statements: bring it in with factkeeper import.")
            if not user.may_read(doc.access):
                raise StoreError(
                    "The file is marked, or may be marked, as confidential and you may not add confidential files."
                    + (f" The words: {doc.unsure or doc.marked}" if doc.unsure or doc.marked else "")
                )
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            try:
                with p.open("xb") as fh:
                    fh.write(data)
            except FileExistsError as exc:
                raise StoreError("A file with this name is already there.") from exc
            self.store.log(user.name, "add", rel, {"bytes": len(data), "sha256": sha(data), "access": doc.access})
            self.refresh()
        return rel

    # ── numbers ──
    def summary(self, user: User) -> dict[str, Any]:
        a = self.view(user)
        verdicts = [x for x in a.verdicts if x.verdict != "not_checked"]
        ok = [x for x in verdicts if x.verdict in ("supported", "weak")]
        open_ = self.findings(user)
        by = {c: sum(f.cls == c for f in open_) for c in check.CLASSES}
        dec = self.decisions(user)
        return {
            "pages": len(a.pages()), "sources": len(a.sources()),
            "claims": len(verdicts), "supported": len(ok), "open": len(open_), "by_class": by, "questions": len(self.questions(user)),
            "read": a.reading.read if a.reading else 0, "statements": a.reading.statements if a.reading else 0,
            "accepted": sum(d["status"] == "accepted" for d in dec), "rejected": sum(d["status"] == "rejected" for d in dec), "ms": a.ms,
            "unreadable": len(a.unreadable),
        }  # fmt: skip

    def fact(self, entity: str, attr: str, user: User) -> dict[str, Any]:
        """The current value of one fact with its source, and what it was before. For other agents."""
        a = self.analysis  # an older open value must not be passed off as the current one, so all files are asked
        v = self.view(user).registry  # but a name is understood only with what this person may read: an alias of a
        named = {i for r in v.mentions(entity) for i in r.ids}  # confidential page must not name anything
        named |= {e.id for e in v.entities.values() if e.name.lower() == entity.lower()}
        ids = {a.registry.rep(i) for i in named if i in a.registry.entities}
        found = [f for (e, at), f in sorted(a.facts.items()) if e in ids and at == attr]
        found = found or [f for (e, at), f in sorted(a.facts.items()) if at == attr and a.registry.family(e) in ids]
        out = []
        for f in found:
            cs = [c for c in [f.current, *f.history] if c is not None and user.may_read(a.docs[c.doc].access)]
            hidden = f.current is not None and not user.may_read(a.docs[f.current.doc].access)
            if hidden or not cs or f.current is None:
                continue  # an older open value must not be passed off as the current one
            out.append({
                "entity": a.registry.entities[f.entity].name if f.entity in a.registry.entities else f.entity, "attribute": attr,
                "value": f.current.value.shown(), "as_of": f.current.when.isoformat() if f.current.when else None,
                "source": {"file": f.current.doc, "line": f.current.line, "quote": f.current.quote},
                "before": [{"value": c.value.shown(), "file": c.doc, "line": c.line} for c in cs[1:4]],
                "disputed": bool(f.disputed),
            })  # fmt: skip
        return {"facts": out} if out else {"facts": [], "note": "no source gives this fact, or you may not read it"}


def _place(f: Finding) -> tuple[Any, ...]:
    return (f.cls, f.page, f.start, f.end, f.attr, *sorted(f.related))


def purge(root: Path, secret: set[str]) -> None:
    """A file that became confidential takes with it what a model was shown of it, and what it answered."""
    home = root / ".factkeeper"
    if secret and (home / "readings.json").exists():
        store = reading.Store.load(home / "readings.json")
        if store is None:
            (home / "readings.json").unlink()
        elif store.purge(secret):
            store.save(home / "readings.json")
    if secret and (home / "answers").is_dir():
        llm.purge(home / "answers", secret)
