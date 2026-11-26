# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
from __future__ import annotations

import os
import shutil
import socket
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from factkeeper import workspace
from factkeeper.check import Analysis
from factkeeper.service import Desk, User

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "data" / "demo"
ANNA = User("Anna", "internal")
BOSS = User("Boss", "confidential")
READER = User("Reader", "internal", False)

TOML = '[company]\nname = "Harbour Studio"\ndomain = "harbour.example"\nas_of = 2026-10-30\n\n[access]\nconfidential = ["pages/secret/**", "sources/secret/**"]\n'
CRM = "Deal ID,Deal,Account,Stage,Owner,Last modified\nHS-2026-01,Otter Cup Film,Otter Cup,Closed won,Mia Stone,2026-02-01\n"
ACCOUNTS = "Account,Domain,Primary contact\nOtter Cup,ottercup.example,Paul Reed\n"
CONTACTS = (
    "Full name,Email,Account\nPaul Reed,paul.reed@ottercup.example,Otter Cup\nRita Lange,rita.lange@ottercup.example,Otter Cup\n"
)
STAFF = "Name,Email,Role,Last modified\nMia Stone,mia@harbour.example,Producer,2025-01-01\nJon Weiss,jon@harbour.example,Account Director,2025-01-01\n"
CONTRACT = (
    "# Agreement HS-2026-01\n\nThis agreement is made on 10 January 2026 between Harbour Studio and Otter Cup GmbH, concerning the Otter Cup Film.\n\n"
    "The client pays a fee of EUR 48,000 in total. The agreement starts on 1 February 2026 and expires on 31 January 2027.\n\n"
    "Either party may terminate on 60 days written notice. Invoices are payable within 30 days of receipt.\n\n"
    "Tallow delivers 4 films. The client's contact is Paul Reed. Harbour Studio's account manager is Mia Stone.\n"
)
PAGE = (
    "---\ntype: deal\nclient: Otter Cup\nupdated: 2026-03-01\nowner: Mia Stone\nstatus: active\nstart: 2026-02-01\nend: 31.01.2027\n---\n\n"
    "# Otter Cup Film\n\nThe contract is worth €48,000 in total. Notice period: 60 days. Our contact there is Paul Reed.\n"
)
INDEX = "---\ntype: index\n---\n\n# Index\n\n- [Otter Cup Film](deals/otter.md)\n"


def mail(frm: str, to: str, subject: str, when: str, body: str, extra: str = "") -> str:
    return f"From: {frm}\nTo: {to}\nSubject: {subject}\nDate: {when}\n{extra}Content-Type: text/plain; charset=utf-8\n\n{body}\n"


BASE = {
    "factkeeper.toml": TOML, "pages/index.md": INDEX, "pages/deals/otter.md": PAGE, "sources/crm/deals.csv": CRM, "sources/crm/accounts.csv": ACCOUNTS,
    "sources/crm/contacts.csv": CONTACTS, "sources/crm/staff.csv": STAFF, "sources/contracts/HS-2026-01.md": CONTRACT,
}  # fmt: skip


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test sets what it needs itself, and none can reach the network: a run is the same on a laptop and in CI."""
    for k in list(os.environ):
        if (k.startswith("FACTKEEPER_") and k != "FACTKEEPER_HOME") or k in (
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_BASE_URL",
            "GEMINI_API_KEY",
        ):
            monkeypatch.delenv(k)
    monkeypatch.setenv("FACTKEEPER_HOSTS", "testserver,localhost,127.0.0.1")

    real = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else ""
        if self.family != getattr(socket, "AF_UNIX", -1) and host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"a test tried to reach {host}")
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture
def make(tmp_path: Path) -> Callable[..., Path]:
    """Write a workspace: the base one with some files replaced, added or (None) left out."""

    made = [0]

    def build(files: dict[str, str | bytes | None] | None = None, base: bool = True, name: str = "") -> Path:
        made[0] += 1
        root = tmp_path / (name or f"ws{made[0]}")
        for path, text in {**(BASE if base else {}), **(files or {})}.items():
            if text is None:
                continue
            p = root / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        (root / "pages").mkdir(parents=True, exist_ok=True)
        return root

    return build


@pytest.fixture
def analyse(make: Callable[..., Path]) -> Callable[..., Analysis]:
    def run(files: dict[str, str | bytes | None] | None = None, base: bool = True) -> Analysis:
        return workspace.analyse(make(files, base))

    return run


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 10, 30, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture
def desk(make: Callable[..., Path]) -> Callable[..., Desk]:
    opened: list[Desk] = []

    def build(files: dict[str, str | bytes | None] | None = None, base: bool = True, name: str = "") -> Desk:
        d = Desk(make(files, base, name), now=Clock())
        opened.append(d)
        return d

    yield build  # type: ignore[misc]
    for d in opened:
        d.close()


@pytest.fixture(scope="session")
def demo_copy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("demo") / "ws"
    shutil.copytree(DEMO, root)
    return root


def page(**kw: str) -> str:
    """The base deal page with some lines replaced."""
    text = PAGE
    for old, new in kw.items():
        assert old in text
        text = text.replace(old, new)
    return text


def swap(old: str, new: str, text: str = PAGE) -> str:
    assert old in text, old
    return text.replace(old, new)


TODAY = date(2026, 10, 30)
