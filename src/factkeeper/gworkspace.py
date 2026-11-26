# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Bring a file export of Google Workspace into a workspace folder: Docs (HTML or zipped HTML), Sheets (CSV), mail (.mbox, .eml).

Works on files somebody exported (Drive "Download", Takeout, or connectors/apps-script/Export.gs). It calls no Google
service, and it has not been tested against a live one. Archives are treated as hostile: sizes and names are limited.
"""

from __future__ import annotations

import email.utils
import hashlib
import io
import mailbox
import os
import re
import tempfile
import unicodedata
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from factkeeper import documents, workspace
from factkeeper.store import Store

MAX_ENTRIES = 2_000
MAX_TOTAL = 50_000_000
MAX_MAILS = 5_000


@dataclass
class Imported:
    written: list[str] = field(default_factory=list)
    replaced: list[tuple[str, int]] = field(default_factory=list)  # (path, number of the change)
    same: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com\d|lpt\d)$", re.I)


def slug(name: str) -> str:
    """A file name that every system takes; letters of any alphabet stay."""
    s = re.sub(r"[^\w.-]+", "-", unicodedata.normalize("NFC", name)).strip("-. ")[:80].strip("-. ")
    return s if s and not _RESERVED.match(s.split(".")[0]) else f"{s or 'untitled'}-file" if s else "untitled"


class ImportRefused(ValueError):
    pass


def _put(out: Imported, root: Path, rel: str, data: bytes, role: str, store: Store, actor: str, cfg: workspace.Config) -> None:
    try:
        doc = documents.parse(rel, data, role, *cfg.rule(rel))
    except documents.Unreadable as exc:
        out.skipped.append((rel, str(exc)))
        return
    p = root / rel
    base = (root / f"{role}s").resolve()
    if not p.resolve().is_relative_to(base) or any(
        x.is_symlink() or x.is_junction() for x in p.parents if x.exists() and x != root and root in x.parents
    ):
        out.skipped.append((rel, "outside the workspace"))
        return
    if p.exists() and p.read_bytes() == data:
        out.same.append(rel)
        return
    new = not p.exists()
    try:
        jid = store.bring(rel, data, actor, doc.access)
    except OSError as exc:
        out.skipped.append((rel, f"cannot be written ({type(exc).__name__})"))
        return
    if new:
        out.written.append(rel)
    else:
        out.replaced.append((rel, jid))


def _zip_html(name: str, data: bytes) -> list[tuple[str, bytes]]:
    """The HTML files of a zipped Google Doc. Images and everything else stay out."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ImportRefused("not a zip file") from exc
    with z:
        infos = z.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ImportRefused(f"more than {MAX_ENTRIES} entries")
        if sum(i.file_size for i in infos) > MAX_TOTAL:
            raise ImportRefused("unpacks to more than 50 MB")
        out = []
        for i in infos:
            base = PurePosixPath(i.filename.replace("\\", "/")).name
            if i.is_dir() or not base.lower().endswith((".html", ".htm")):
                continue
            with z.open(i) as fh:
                body = fh.read(documents.MAX_BYTES + 1)
            if len(body) > documents.MAX_BYTES:
                raise ImportRefused(f"{base} is larger than {documents.MAX_BYTES // 1_000_000} MB")
            out.append((base, body))
    if len(out) == 1:
        return [(Path(name).stem + ".html", out[0][1])]
    return out


def _mbox(data: bytes) -> list[tuple[str, bytes]]:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "m.mbox"
        p.write_bytes(data)
        box = mailbox.mbox(p, create=False)
        out = []
        try:
            for n, msg in enumerate(box):
                if n >= MAX_MAILS:
                    break
                try:
                    when = email.utils.parsedate_to_datetime(str(msg.get("Date", ""))).date().isoformat()
                except (ValueError, TypeError, IndexError, OverflowError):
                    when = "undated"
                out.append((f"{when}-{n + 1:04d}-{slug(str(msg.get('Subject', '')))[:40]}.eml", msg.as_bytes()))
        finally:
            box.close()
        return out


def bring_in(src: Path, root: Path, role: str, folder: str, store: Store, actor: str) -> Imported:
    """Copy what can be read from ``src`` into ``root/{role}s/folder``, keeping sub-folders. Every write goes through the
    journal: a file that is replaced is kept, logged and can be taken back."""
    out, cfg = Imported(), workspace.read_config(root)
    taken: dict[str, str] = {}  # path in lower case -> where it came from: two names must not become one file
    if not src.exists():
        raise ImportRefused(f"{src} does not exist")
    items = [src] if src.is_file() else sorted(_walk(src))
    for p in items[:MAX_ENTRIES]:
        sub = [] if src.is_file() else [slug(x) for x in p.relative_to(src).parts[:-1]]
        base = "/".join([f"{role}s", *([slug(folder)] if folder else []), *sub])
        suffix = p.suffix.lower()
        if p.stat().st_size > MAX_TOTAL:
            out.skipped.append((p.name, "larger than 50 MB"))
            continue
        data = p.read_bytes()
        try:
            if suffix == ".zip":
                files = _zip_html(p.name, data)
            elif suffix == ".mbox":
                files = _mbox(data) if role == "source" else []
            else:
                files = [(p.name, data)]
        except ImportRefused as exc:
            out.skipped.append((p.name, str(exc)))
            continue
        except Exception as exc:  # one hostile file must not stop the import
            out.skipped.append((p.name, f"the file could not be understood ({type(exc).__name__})"))
            continue
        for name, body in files:
            origin = f"{p.relative_to(src).as_posix() if not src.is_file() else p.name}|{name}"
            stem, end = slug(Path(name).stem), Path(name).suffix.lower()
            rel = f"{base}/{stem}{end}"
            if taken.get(rel.casefold(), origin) != origin:
                rel = f"{base}/{stem}-{hashlib.sha256(origin.encode()).hexdigest()[:8]}{end}"
            taken[rel.casefold()] = origin
            _put(out, root, rel, body, role, store, actor, cfg)
    if len(items) > MAX_ENTRIES:
        out.skipped.append((src.name, f"{len(items) - MAX_ENTRIES} more files: at most {MAX_ENTRIES} at a time"))
    return out


def _walk(src: Path) -> Iterator[Path]:
    for at, dirs, names in os.walk(src):
        here = Path(at)
        dirs[:] = [d for d in dirs if not (here / d).is_symlink() and not (here / d).is_junction()]
        yield from (here / n for n in names if (here / n).is_file() and not (here / n).is_symlink())
