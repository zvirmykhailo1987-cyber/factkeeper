# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""A year in the life of a fictional sports-media company, as a workspace with known faults.

    python -m factkeeper.synth.world --seed 7 --out data/demo

Clients, deals, people and decisions change over twelve months; contracts, amendments, e-mails, minutes and CRM
exports record it in different voices, with offers that came to nothing in between. Pages are then written from the
true state, and faults are injected on purpose. ``truth.json`` lists them. Everything is deterministic for a seed.
"""

from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from random import Random
from typing import Any

from factkeeper.synth import words as w

COMPANY, DOMAIN = "Tallowmere Sport & Media", "tallowmere.example"
START, AS_OF = date(2025, 11, 3), date(2026, 10, 30)


@dataclass
class Change:
    when: date
    attr: str
    old: Any
    new: Any


@dataclass
class Deal:
    id: str
    name: str
    short: str
    client: Client
    unit: str
    per: str
    facts: dict[str, Any]
    start_facts: dict[str, Any] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
    sourced: set[str] = field(default_factory=set)
    has_contract: bool = True
    contact_moves: list[Change] = field(default_factory=list)  # announced once, through another deal of the client


@dataclass
class Client:
    name: str
    legal: str
    sector: str
    domain: str
    contacts: list[str]
    deals: list[Deal] = field(default_factory=list)


@dataclass
class Faults:
    items: list[dict[str, Any]] = field(default_factory=list)
    clean: int = 0

    def add(self, cls: str, page: str, **kw: Any) -> None:
        self.items.append({"class": cls, "page": page, **kw})


def slug(s: str) -> str:
    return "-".join("".join(c if c.isalnum() else " " for c in s.lower()).split())


def bump(r: Random, n: int) -> int:
    step = 500 if n < 20_000 else 1000
    return max(step, round(n * r.choice([0.85, 1.08, 1.12, 1.15, 1.2, 1.25]) / step) * step)


class World:
    def __init__(self, seed: int, clients: int = 9, extras: bool = False, page_day: date = AS_OF) -> None:
        self.page_day = page_day  # the day the pages were written; sources go on to the end of the year
        self.rendered: list[tuple[str, str, str]] = []  # (page, deal, attribute) of every true statement about a deal
        self.seed = seed
        self.r = Random(seed)  # nosec B311
        self.out: dict[str, str] = {}
        self.faults = Faults()
        self.n_clients = clients
        self.staff = {n: role for n, role in w.STAFF}
        self.mail_no = 0
        self.build()
        self.history()
        self.sources()
        self.pages()
        if extras:
            self.extras()

    def extras(self) -> None:
        """For the demo only, outside every score: a public page, and statements no rule can settle."""
        r = Random(self.seed + 1)  # nosec B311
        shown = [d for d in self.deals if d.facts["status"] == "active"]
        rows = "\n".join(f"- {d.name}" for d in shown[:6])
        self.put(
            "pages/public/what-we-make.md",
            f"---\ntype: guide\nupdated: 2026-09-30\n---\n\n# What we make\n\nTallowmere tells the stories around the game. Some of what is running now:\n\n{rows}\n\nWe work with one account manager per client and answer within two working days.",
        )
        self.page_files["pages/public/what-we-make.md"] = "What we make"
        a, b, c = r.sample([d for d in shown if d.has_contract], 3)
        pages = {d.name: next(p for p, n in self.page_files.items() if n == d.name) for d in (a, b, c)}
        self.mail(
            date(2026, 10, 12),
            "Piotr Zielak",
            "Ana Kovar",
            f"{a.name}: travel",
            self._wrap(
                "casual",
                "Ana Kovar",
                "Piotr Zielak",
                f"for the {a.name} I have a travel cap of about 2,600 in my sheet, not sure it was ever agreed",
            ),
            a.client,
        )
        self.mail(
            date(2026, 10, 19),
            b.start_facts["contact"],
            b.facts["owner"],
            f"{b.name}",
            self._wrap(
                "warm",
                b.facts["owner"],
                b.start_facts["contact"],
                f"looking at the {b.name}, with {120 if b.facts['notice'] != 120 else 45} days notice for us we are covered for the winter.",
            ),
            b.client,
        )
        add = {
            a.name: "Travel is capped at 2,900 euros for the crew.",
            b.name: f"Notice for the {b.name}: {120 if b.facts['notice'] != 120 else 45} days.",
            c.name: "The archive search took 6 days and 1,150 euros.",
        }
        for name, path in pages.items():
            line = add[name]
            self.out[path] = (
                self.out[path].replace("</body>", f"<p><span>{line}</span></p></body>")
                if path.endswith(".html")
                else self.out[path].rstrip() + f"\n\n{line}\n"
            )
        self._index()

    # ── the truth ──
    def build(self) -> None:
        r = self.r
        orgs = r.sample(w.ORGS, self.n_clients)
        people = r.sample(w.CONTACTS, len(w.CONTACTS))
        self.spare_people = people[2 * self.n_clients :]
        self.clients: list[Client] = []
        no = 10
        for i, (name, sector) in enumerate(orgs):
            legal = name + r.choice([" Ltd", " GmbH", " S.r.l.", "", " BV", " AS"])
            c = Client(
                name, legal, sector, slug(name).split("-")[0] + slug(name).split("-")[-1][:3] + ".example", [people[2 * i]]
            )
            kinds = r.sample(w.DEALS, r.choices([1, 2], [3, 2])[0])
            for kind, unit, span, per, price in kinds:
                no += r.randint(1, 3)
                start = START - timedelta(days=r.randint(20, 300))
                start = start.replace(day=r.choice([1, 1, 1, 15]))
                months = r.choice([12, 12, 18, 24, 24])
                end = _add_months(start, months) - timedelta(1)
                while end < AS_OF - timedelta(days=60):
                    end = _add_months(end + timedelta(1), 12) - timedelta(1)
                step = 500 if price[1] < 20 else 1000
                value = r.randrange(price[0] * 1000, price[1] * 1000 + 1, step)
                f: dict[str, Any] = {
                    "value": value, "start": start, "end": end, "signed": start - timedelta(days=r.randint(5, 24)), "notice": r.choice([30, 60, 90]),
                    "payment_terms": r.choice([14, 30, 30, 45, 60]), "count": r.randint(*span), "owner": r.choice([s for s in self.staff if s != "Nadia Verhoeven"]),
                    "contact": c.contacts[0], "status": "active",
                }  # fmt: skip
                if r.random() < 0.5:
                    f["exclusivity"] = r.choice(["exclusive", "non-exclusive"])
                if r.random() < 0.4:
                    f["territory"] = r.choice(w.TERRITORIES)
                if unit in ("episode", "film", "issue") and r.random() < 0.8:
                    f["launch"] = START + timedelta(days=r.randint(60, 420))
                if unit in ("film", "episode", "video") and r.random() < 0.6:
                    f["delivery"] = START + timedelta(days=r.randint(80, 440))
                if unit in ("match", "event", "episode") and r.random() < 0.4:
                    f["commission"] = r.choice([10, 12, 15, 20])
                short = kind
                d = Deal(f"TM-2026-{no:03d}", f"{name} {kind}", short, c, unit, per, f)
                d.start_facts = dict(f)
                d.has_contract = r.random() < 0.85
                c.deals.append(d)
            self.clients.append(c)
        self.deals = [d for c in self.clients for d in c.deals]
        self.decisions: list[dict[str, Any]] = []
        for i, (v, t) in enumerate(r.sample(w.DECISIONS, 7)):
            when = START + timedelta(days=20 + i * 45 + r.randint(0, 20))
            self.decisions.append(
                {"id": f"D-{i + 11}", "title": v, "t": t, "when": when, "by": r.choice(list(self.staff)), "reversed": None}
            )
        for dec in r.sample(self.decisions[:5], 2):
            dec["reversed"] = min(AS_OF - timedelta(days=10), dec["when"] + timedelta(days=r.randint(50, 120)))
        self.role_ups: list[tuple[date, str, str, str]] = []
        for title, idx in r.sample(w.ROLE_UPS, 2):
            name = w.STAFF[idx + 1][0]
            self.role_ups.append((START + timedelta(days=r.randint(60, 300)), name, self.staff[name], title))

    def history(self) -> None:
        r = self.r
        pool = [p for p in self.spare_people]
        for d in self.deals:
            options = (
                ["value", "end", "owner", "count", "payment_terms"]
                + (["contact"] if not any(x.attr == "contact" for o in d.client.deals for x in o.changes) else [])
                + [a for a in ("launch", "delivery") if a in d.facts]
                + (["status"] if r.random() < 0.35 else [])
            )
            picked = r.sample(options, min(len(options), r.choices([1, 2, 3, 4], [2, 4, 3, 2])[0]))
            if "status" in picked:
                picked = [p for p in picked if p != "status"] + ["status"]
            days = sorted(r.sample(range(25, (AS_OF - START).days - 25), len(picked)))
            for a, n in zip(picked, days, strict=True):
                when = START + timedelta(days=n)
                while when.weekday() > 4:
                    when += timedelta(1)
                old = d.facts[a]
                if a == "value":
                    new: Any = bump(r, old)
                    if new == old:
                        new = old + (500 if old < 20_000 else 2000)
                elif a == "end":
                    new = _add_months(old + timedelta(1), r.choice([3, 6, 12])) - timedelta(1)
                elif a == "owner":
                    new = r.choice([s for s in self.staff if s not in (old, "Nadia Verhoeven")])
                elif a == "contact":
                    new = pool.pop() if pool else next(x for x in w.CONTACTS if x != old)
                    for other in d.client.deals:  # people change at the client, for all its deals
                        if other is not d:
                            other.facts["contact"] = new
                            other.contact_moves.append(Change(when, a, old, new))
                elif a == "count":
                    new = max(1, old + r.choice([-2, 2, 4, 6, 10])) if old > 4 else old + r.choice([1, 2])
                elif a == "payment_terms":
                    new = r.choice([x for x in (14, 30, 45, 60) if x != old])
                elif a == "status":
                    new = r.choice(["paused", "ended"])
                else:
                    new = old + timedelta(days=r.choice([14, 21, 28, 35]))
                d.facts[a] = new
                d.changes.append(Change(when, a, old, new))

    # ── sources ──
    def v(self, d: Deal, attr: str, x: Any, style: str, when: date | None = None) -> str:
        r = self.r
        if attr == "value":
            return w.money(r, x, d.per, style)
        if attr in ("start", "end", "signed", "launch", "delivery"):
            if style == "formal":
                return w.day(r, x, "formal")
            near = when is not None and abs((x - when).days) < 120 and style in ("email", "notes")
            return w.day(r, x, "any", year=not (near and r.random() < 0.6))
        if attr in ("notice", "payment_terms"):
            return w.duration(r, x, style)
        if attr == "count":
            return w.count(r, d.unit, x)
        if attr == "commission":
            return r.choice([f"{x}%", f"{x} %", f"{x} percent"])
        if attr in ("owner", "contact"):
            return x if style in ("formal", "page") or r.random() < 0.6 else w.first(x)
        if attr == "status":
            return r.choice(w.STATUS_WORDS[x])
        return str(x)

    def put(self, path: str, text: str) -> None:
        self.out[path] = text.rstrip() + "\n"

    def sources(self) -> None:
        for d in self.deals:
            if d.has_contract:
                self._contract(d)
            else:
                self._deal_mail(d)
            for ch in d.changes:
                self._change(d, ch)
            self._noise(d)
        self._minutes()
        self._crm()
        self._roles()

    def _contract(self, d: Deal) -> None:
        r, f, c = self.r, d.start_facts, d.client
        d.sourced |= {"value", "start", "end", "signed", "notice", "payment_terms", "count", "contact", "status", "owner"} | {
            a for a in ("exclusivity", "territory", "launch", "delivery", "commission") if a in f
        }

        def val(a: str) -> str:
            return self.v(d, a, f[a], "formal")

        ex = {
            "exclusive": [
                "The rights granted under this agreement are exclusive.",
                "Tallowmere grants the rights on an exclusive basis.",
            ],
            "non-exclusive": [
                "The rights granted are non-exclusive.",
                "Nothing in this agreement grants exclusivity; the licence is non-exclusive.",
            ],
        }
        style = r.randrange(3)
        if style == 0:
            lines = [
                f"# Services Agreement {d.id}", "", f"This agreement is made on {val('signed')} between {COMPANY} (\"Tallowmere\") and {c.legal} (\"the Client\"), represented by {f['contact']}.", "",
                "## 1. Services", f"Tallowmere will produce the {d.name} for the Client. The services comprise {val('count')}.", "",
                "## 2. Term", f"The agreement takes effect on {val('start')} and expires on {val('end')}.", "",
                "## 3. Fees", f"The Client shall pay a fee of {val('value')}, excluding VAT. Invoices are payable within {val('payment_terms')} of receipt of the invoice.",
            ]  # fmt: skip
            if "commission" in f:
                lines.append(f"Tallowmere is entitled to a commission of {val('commission')} on net sponsorship revenue.")
            lines += ["", "## 4. Termination", f"Either party may terminate on {val('notice')} written notice.", ""]
            if "launch" in f:
                lines += [f"The first release is launched on {val('launch')}.", ""]
            if "delivery" in f:
                lines += [f"Final delivery of all materials is due on {val('delivery')}.", ""]
            if "exclusivity" in f:
                lines += ["## 5. Rights", r.choice(ex[f["exclusivity"]]), ""]
            if "territory" in f:
                lines += [f"The territory is {f['territory']}.", ""]
            lines += [
                "## 6. Contacts",
                f"The Client's contact for this agreement is {f['contact']}. Tallowmere's account manager is {f['owner']}.",
                "",
                f"Signed for {c.legal}: {f['contact']}",
                f"Signed for {COMPANY}: Ana Kovar",
            ]
            self.put(f"sources/contracts/{d.id}-{slug(c.name)}.md", "\n".join(lines))
        elif style == 1:
            lines = [
                "PRODUCTION AND MEDIA SERVICES CONTRACT", f"Reference: {d.id}", f"Project: {d.name}", "", f"dated {val('signed')}", "", f"between {COMPANY} and {c.legal}", "",
                f"1. Commencement. The contract starts on {val('start')} and continues until {val('end')}, unless terminated earlier by either party giving not less than {val('notice')} notice in writing.",
                f"2. Scope. The producer shall deliver {val('count')} during the term.",
                f"3. Consideration. In return the client pays {val('value')}. Payment is due {val('payment_terms')} after the date of invoice.",
            ]  # fmt: skip
            n = 4
            for a, t in (
                ("commission", "Revenue. The producer retains {v} of net advertising revenue."),
                ("launch", "Launch. The parties plan the launch for {v}."),
                ("delivery", "Delivery. The final masters shall be delivered no later than {v}."),
                ("territory", "Territory. The licence covers {v}."),
            ):
                if a in f:
                    lines.append(f"{n}. " + t.format(v=val(a)))
                    n += 1
            if "exclusivity" in f:
                lines.append(f"{n}. Rights. " + r.choice(ex[f["exclusivity"]]))
                n += 1
            lines += [
                f"{n}. Representatives. On the client's side: {f['contact']}. On the producer's side: {f['owner']}, who is responsible for the account.",
                "",
                f"Executed by {f['contact']} and Ana Kovar.",
            ]
            self.put(f"sources/contracts/{d.id}.txt", "\n".join(lines))
        else:
            rows = [
                ("Agreement no.", d.id),
                ("Parties", f"{COMPANY} and {c.legal}"),
                ("Project", d.name),
                ("Signed", val("signed")),
                ("Term", f"{w.day(r, f['start'], 'any')} - {w.day(r, f['end'], 'any')}"),
                ("Fee", val("value")),
                ("Payment terms", f"{f['payment_terms']} days net"),
                ("Deliverables", val("count")),
                ("Notice period", val("notice")),
                ("Client contact", f["contact"]),
                ("Account manager", f["owner"]),
            ]
            for a, lab in (
                ("commission", "Revenue share"),
                ("launch", "Launch date"),
                ("delivery", "Final delivery"),
                ("territory", "Territory"),
                ("exclusivity", "Exclusivity"),
            ):
                if a in f:
                    rows.append((lab, val(a)))
            body = "\n".join(f"| {a} | {b} |" for a, b in rows)
            self.put(
                f"sources/contracts/order-form-{slug(d.name)}.md",
                f"# Order form\n\nThis order form is an agreement between {COMPANY} and {c.legal}.\n\n| Item | Agreed |\n|---|---|\n{body}\n\nSigned by {f['contact']} for the client.",
            )

    def _addr(self, who: str, client: Client | None = None) -> str:
        dom = DOMAIN if who in self.staff else client.domain if client else "mail.example"
        return f"{who} <{who.lower().replace(' ', '.')}@{dom}>"

    def mail(
        self,
        when: date,
        frm: str,
        to: str,
        subject: str,
        body: str,
        client: Client | None = None,
        quoted: tuple[str, date, str] | None = None,
    ) -> None:
        self.mail_no += 1
        r = self.r
        text = body
        if quoted is not None:
            q_who, q_when, q_text = quoted
            q = "\n".join("> " + x for x in q_text.split("\n"))
            head = r.choice(
                [
                    f"On {q_when.day} {w.MONTHS[q_when.month - 1][:3]} {q_when.year}, {q_who} wrote:",
                    f"On {q_when:%a, %d %b %Y} at 09:{r.randint(10, 59)}, {q_who} <{q_who.lower().replace(' ', '.')}@x.example> wrote:",
                ]
            )
            if r.random() < 0.3:
                text += f"\n\n-----Original Message-----\nFrom: {q_who}\nSent: {q_when.day} {w.MONTHS[q_when.month - 1]} {q_when.year} 10:{r.randint(10, 59)}\nSubject: {subject}\n\n{q_text}"
            else:
                text += f"\n\n{head}\n{q}"
        eml = (
            f"From: {self._addr(frm, client)}\nTo: {self._addr(to, client)}\nSubject: {subject}\n"
            f"Date: {when:%a, %d %b %Y} {r.randint(8, 18):02d}:{r.randint(0, 59):02d}:00 +0100\nMIME-Version: 1.0\n"
            f"Message-ID: <{self.seed}.{self.mail_no}@{DOMAIN}>\nContent-Type: text/plain; charset=utf-8\nContent-Transfer-Encoding: 8bit\n\n{text}"
        )
        self.put(f"sources/email/{when.isoformat()}-{self.mail_no:03d}-{slug(subject)[:40]}.eml", eml)

    def _wrap(self, voice: str, to: str, me: str, *body: str) -> str:
        v = w.VOICES[voice]
        hi = self.r.choice(v["hi"]).format(n=w.first(to))
        return "\n\n".join([*([hi] if hi else []), *body, self.r.choice(v["bye"]).format(me=w.first(me))])

    def _deal_mail(self, d: Deal) -> None:
        """No contract on file: the deal was closed by e-mail, quoting the offer."""
        r, f, c = self.r, d.start_facts, d.client
        d.sourced |= {"value", "start", "end", "payment_terms", "count", "contact", "owner", "status"} | {
            a for a in ("launch",) if a in f
        }
        offer_day = f["signed"] - timedelta(days=4)

        def vv(a: str) -> str:
            return self.v(d, a, f[a], "email")

        offer = f"as discussed, our offer for the {d.name}: {vv('count')}, fee {vv('value')}, running from {w.day(r, f['start'])} to {w.day(r, f['end'])}. Payment {f['payment_terms']} days after invoice."
        if "launch" in f:
            offer += f" Launch on {w.day(r, f['launch'])}."
        self.mail(
            offer_day,
            f["owner"],
            f["contact"],
            f"{d.name} - our offer",
            self._wrap("formal", f["contact"], f["owner"], offer, "I would be your account manager. Happy to answer questions."),
            c,
        )
        yes = r.choice(
            [
                "Agreed, please go ahead. Our contact for this will be me.",
                "We accept. Looking forward to working together.",
                "Confirmed from our side, let's do it.",
            ]
        )
        self.mail(
            f["signed"],
            f["contact"],
            f["owner"],
            f"Re: {d.name} - our offer",
            self._wrap(r.choice(["warm", "terse"]), f["owner"], f["contact"], yes),
            c,
            (f["owner"], offer_day, offer),
        )

    def _change(self, d: Deal, ch: Change) -> None:
        r, c = self.r, d.client
        kind = f"status:{ch.new}" if ch.attr == "status" else ch.attr
        formal = ch.attr in ("value", "end", "payment_terms", "count") and d.has_contract and r.random() < 0.4
        if formal:
            self._amendment(d, ch)
        elif r.random() < 0.35 and ch.attr not in ("status",):
            self.__dict__.setdefault("agenda", []).append((d, ch, kind))
        else:
            self._news(d, ch, kind)
        d.sourced.add(ch.attr)
        _ = c

    def _amendment(self, d: Deal, ch: Change) -> None:
        r, c = self.r, d.client
        old, new = self.v(d, ch.attr, ch.old, "formal"), self.v(d, ch.attr, ch.new, "formal")
        eff = w.day(r, (ch.when + timedelta(days=20)).replace(day=1) + timedelta(days=31), "formal")
        what = {
            "value": [
                f"The fee of {old} is replaced by {new} with effect from {eff}.",
                f'In section 3, "{old}" is deleted and replaced with "{new}".',
                f"The parties agree that the fee shall be increased from {old} to {new}."
                if ch.new > ch.old
                else f"The parties agree that the fee shall be reduced from {old} to {new}.",
            ],
            "end": [
                f"The term is extended until {new}.",
                f"The expiry date of {old} is replaced by {new}.",
                f"The agreement, which would have ended on {old}, shall now continue until {new}.",
            ],
            "payment_terms": [
                f"Invoices are payable within {new}, instead of {old}, from receipt of the invoice.",
                f"Payment terms are changed from {old} to {new} from invoice date.",
            ],
            "count": [f"The services shall comprise {new} instead of {old}.", f"The scope is changed from {old} to {new}."],
        }[ch.attr]
        self.put(
            f"sources/contracts/{d.id}-amendment-{ch.when.isoformat()}.md",
            f"# Amendment to Agreement {d.id}\n\nDated {w.day(r, ch.when, 'formal')}\n\nbetween {COMPANY} and {c.legal}, concerning the {d.name}.\n\n1. {r.choice(what)}\n\n2. All other terms remain unchanged.\n\nSigned by both parties.",
        )

    def _news(self, d: Deal, ch: Change, kind: str) -> None:
        r, c = self.r, d.client
        voice = r.choice(list(w.VOICES))
        owner = d.start_facts["owner"]
        internal = ch.attr in ("owner",) or r.random() < 0.55
        frm, to = (owner, r.choice([s for s in self.staff if s != owner])) if internal else (d.start_facts["contact"], owner)
        if ch.attr == "owner":
            frm = r.choice(["Ana Kovar", ch.old])
            to = ch.new if frm != ch.new else "Piotr Zielak"
        old = self.v(d, ch.attr, ch.old, "email", ch.when) if ch.attr != "status" else ""
        new = self.v(d, ch.attr, ch.new, "email", ch.when) if ch.attr != "status" else ""
        if ch.attr in ("owner", "contact"):
            old, new = ch.old, ch.new
        eff = r.choice([w.day(r, ch.when + timedelta(days=12), year=False), f"{w.MONTHS[(ch.when.month) % 12]}", "next Monday"])
        if not internal and ch.attr == "contact":
            frm = ch.new
        line = r.choice(w.NEWS[kind][voice]).format(
            d=r.choice([f"the {d.name}", d.name, f"{c.name} {d.short}"]),
            c=c.name,
            old=old,
            new=new,
            eff=eff,
            n2=w.first(d.start_facts["contact"]),
        )
        line = line[0].upper() + line[1:] if voice in ("formal", "terse") else line
        subject = r.choice([d.name, f"{c.name}: update", f"{d.short} {c.name}", f"{d.id} {d.name}"])
        body = [line]
        if r.random() < 0.5:
            body.append(r.choice(w.CHATTER))
        if r.random() < 0.3:
            body.insert(0, r.choice(w.CHATTER))
        q = None
        if not internal and r.random() < 0.4 and kind in w.OFFERS:
            x = self._other(d, ch.attr, ch.new)
            q = (owner, ch.when - timedelta(days=3), r.choice(w.OFFERS[kind]).format(d=d.name, x=x))
        self.mail(ch.when, frm, to, ("Re: " if q else "") + subject, self._wrap(voice, to, frm, *body), c, q)

    def _other(self, d: Deal, attr: str, cur: Any, style: str = "email") -> str:
        """Some other value of the same kind: never the current one."""
        r = self.r
        if attr == "value":
            return self.v(
                d,
                attr,
                cur + r.choice([-2, 2, 3, 5]) * (500 if cur < 20_000 else 2000)
                if cur > 12_000
                else cur + r.choice([1, 2, 3]) * 500,
                style,
            )
        if attr in ("end", "launch", "delivery"):
            return w.day(r, cur + timedelta(days=r.choice([61, 92, 122])))
        if attr == "count":
            return w.count(r, d.unit, cur + r.choice([3, 5, 8]))
        if attr == "payment_terms":
            return f"{r.choice([x for x in (20, 75, 90, 120) if x != cur])} days"
        return r.choice([s for s in self.staff if s != cur])

    def _noise(self, d: Deal) -> None:
        r, c = self.r, d.client
        self.traps: dict[str, dict[str, Any]] = self.__dict__.setdefault("traps", {})
        for a in r.sample(list(w.OFFERS), 2):
            when = START + timedelta(days=r.randint(30, (AS_OF - START).days - 10))
            x = self._other(d, a, d.facts[a])
            self.traps.setdefault(d.id, {})[a] = x
            owner = d.start_facts["owner"]
            frm, to = (
                (d.start_facts["contact"], owner)
                if r.random() < 0.5
                else (owner, "Ana Kovar" if owner != "Ana Kovar" else "Piotr Zielak")
            )
            voice = r.choice(list(w.VOICES))
            line = r.choice(w.OFFERS[a]).format(d=d.name, x=x)
            self.mail(
                when,
                frm,
                to,
                r.choice([d.name, f"{d.name}: a thought", f"Question on {d.name}"]),
                self._wrap(voice, to, frm, line, r.choice(w.CHATTER)),
                c,
            )

    def _minutes(self) -> None:
        r = self.r
        agenda: list[tuple[Deal, Change, str]] = self.__dict__.get("agenda", [])
        days: dict[date, list[tuple[str, Any]]] = {}
        for d, ch, kind in agenda:
            days.setdefault(_next_monday(ch.when), []).append(("change", (d, ch, kind)))
        for dec in self.decisions:
            days.setdefault(_next_monday(dec["when"]), []).append(("decide", dec))
            dec["when"] = _next_monday(dec["when"])
            if dec["reversed"]:
                dec["reversed"] = max(_next_monday(dec["reversed"]), dec["when"] + timedelta(days=14))
                days.setdefault(dec["reversed"], []).append(("reverse", dec))
        for day, items in sorted(days.items()):
            style = r.randrange(4)
            people = r.sample(list(self.staff), 4)
            head = r.choice(
                [
                    f"# Weekly meeting {day.day} {w.MONTHS[day.month - 1]} {day.year}",
                    f"# Minutes, {day.isoformat()}",
                    "# Monday production meeting",
                ]
            )
            lines = [head, "", f"Date: {day.day} {w.MONTHS[day.month - 1]} {day.year}", f"Attendees: {', '.join(people)}", ""]
            if style == 2:
                lines += ["| Item | Notes |", "|---|---|"]
            for kind, it in items:
                if kind == "change":
                    d, ch, k = it
                    old, new = (
                        (ch.old, ch.new)
                        if ch.attr in ("owner", "contact")
                        else (self.v(d, ch.attr, ch.old, "notes", day), self.v(d, ch.attr, ch.new, "notes", day))
                    )
                    t = r.choice(w.MINUTES[k]).format(
                        d=r.choice([d.name, f"{d.client.name} {d.short}"]),
                        c=d.client.name,
                        old=old,
                        new=new,
                        eff=w.day(r, day + timedelta(days=14), year=False),
                        n2=w.first(d.start_facts["contact"]),
                    )
                    title = d.client.name
                elif kind == "decide":
                    t = r.choice(w.DECIDED).format(t=it["t"], by=it["by"])
                    title = "Decisions"
                else:
                    t = r.choice(w.REVERSED).format(t=it["t"], v=it["title"][0].lower() + it["title"][1:])
                    title = "Decisions"
                if style == 0:
                    lines += [f"## {title}", "", f"- {t}", f"- {r.choice(w.CHATTER)}", ""]
                elif style == 1:
                    lines.append(f"- {t}")
                elif style == 2:
                    lines.append(f"| {title} | {t} |")
                else:
                    lines += [t if t.endswith(".") else t + ".", r.choice(w.CHATTER), ""]
            if style != 2 and r.random() < 0.5:
                d = r.choice(self.deals)
                a = r.choice(["value", "end", "count"])
                lines += [
                    "",
                    "## Ideas / parking lot",
                    "",
                    "- " + r.choice(w.OFFERS[a]).format(d=d.name, x=self._other(d, a, d.facts[a], "notes")),
                ]
            self.put(f"sources/meetings/{day.isoformat()}-weekly.md", "\n".join(lines))

    def _crm(self) -> None:
        r = self.r
        acc = ["Account,Domain,Industry,Primary contact,Account owner,Last modified"]
        con = ["Full name,Email,Account,Role"]
        deals = ["Deal ID,Deal,Account,Stage,Amount (EUR),Owner,Close date,Last modified"]
        self.crm_lag: dict[str, set[str]] = {}
        for c in self.clients:
            # the CRM is updated when somebody remembers: each row reflects the world at its own date
            changes = sorted((ch.when, d, ch) for d in c.deals for ch in d.changes if ch.attr == "contact")
            last = changes[-1][0] if changes else START - timedelta(days=r.randint(5, 60))
            current = changes[-1][2].new if changes else c.contacts[0]
            if changes and r.random() < 0.4:
                acc_contact, acc_when = changes[-1][2].old, changes[-1][0] - timedelta(days=r.randint(10, 60))
            else:
                acc_contact, acc_when = current, last + timedelta(days=r.randint(1, 20))
            main = c.deals[0]
            owner = _at(main, "owner", acc_when)
            acc.append(
                f"{c.legal if r.random() < 0.5 else c.name},{c.domain},{c.sector},{acc_contact},{owner},{acc_when.isoformat()}"
            )
            con.append(f"{c.contacts[0]},{c.contacts[0].lower().replace(' ', '.')}@{c.domain},{c.name},")
            for _when, _d, ch in changes:
                con.append(f"{ch.new},{ch.new.lower().replace(' ', '.')}@{c.domain},{c.name},")
            for d in c.deals:
                moves = sorted(ch.when for ch in d.changes)
                if not moves:
                    when = max(d.start_facts["signed"], START - timedelta(days=200)) + timedelta(days=2)
                elif r.random() < 0.3:
                    when = moves[-1] - timedelta(days=r.randint(3, 15))
                else:
                    when = min(AS_OF, moves[-1] + timedelta(days=r.randint(1, 12)))
                value = _at(d, "value", when)
                if not d.has_contract:
                    when = max(when, d.start_facts["signed"] + timedelta(days=1))
                stage = {"active": "Closed won", "paused": "On hold", "ended": "Terminated"}[_at(d, "status", when)]
                deals.append(
                    f"{d.id},{d.name},{c.name},{stage},{value},{_at(d, 'owner', when)},{d.start_facts['signed'].isoformat()},{when.isoformat()}"
                )
                d.sourced.add("signed")
        self.put("sources/crm/accounts.csv", "\n".join(acc))
        self.put("sources/crm/contacts.csv", "\n".join(con))
        self.put("sources/crm/deals.csv", "\n".join(deals))
        staff = ["Name,Email,Role,Last modified"]
        for n, role in w.STAFF:
            staff.append(f"{n},{n.lower().replace(' ', '.')}@{DOMAIN},{role},{(START - timedelta(days=30)).isoformat()}")
        self.put("sources/crm/staff.csv", "\n".join(staff))

    def _roles(self) -> None:
        r = self.r
        for when, name, _old, new in self.role_ups:
            self.staff[name] = new
            t = r.choice(
                [
                    f"I am happy to share that {name} is now our {new}. Congratulations!",
                    f"{name} has been promoted to {new}.",
                    f"From this month {name} steps up as {new}.",
                ]
            )
            self.mail(
                when,
                "Ana Kovar",
                "Piotr Zielak",
                r.choice(["Team news", "A promotion", "People update"]),
                self._wrap("warm", "Piotr Zielak", "Ana Kovar", t),
            )

    # ── pages ──
    def pages(self) -> None:
        r = self.r
        self.page_files: dict[str, str] = {}
        final = {d.id: d.facts for d in self.deals}
        self.all_role_ups = list(self.role_ups)
        if self.page_day != AS_OF:
            for d in self.deals:
                d.facts = {a: _at(d, a, self.page_day) for a in d.facts}
            self.role_ups = [x for x in self.role_ups if x[0] <= self.page_day]
            self.decisions = [x for x in self.decisions if x["when"] <= self.page_day]
        picks = self._plan_faults()
        for c in self.clients:
            self._client_page(c, picks)
        for d in self.deals:
            self._deal_page(d, picks)
        self._team(picks)
        self._decision_log(picks)
        self._sheet(picks)
        self._policies()
        self._hr()
        self._duplicates(picks)
        self._orphans(picks)
        self._index()
        for d in self.deals:
            d.facts = final[d.id]
        _ = r

    def past(self, d: Deal) -> list[Change]:
        return [ch for ch in d.changes if ch.when <= self.page_day]

    def _plan_faults(self) -> dict[str, Any]:
        """Choose which deal/attribute gets which fault, before any page is written."""
        r = self.r
        picks: dict[tuple[str, str], tuple[str, Any]] = {}
        a: str
        stale = [(d, ch) for d in self.deals for ch in self.past(d) if ch is [x for x in self.past(d) if x.attr == ch.attr][-1]]
        for d, ch in r.sample(stale, min(6, len(stale))):
            picks[d.id, ch.attr] = ("stale", ch.old)
        wrong = [
            (d, a)
            for d in self.deals
            for a in (
                "value",
                "end",
                "start",
                "owner",
                "contact",
                "notice",
                "payment_terms",
                "count",
                "commission",
                "launch",
                "delivery",
                "exclusivity",
                "territory",
            )
            if a in d.facts and a in d.sourced and (d.id, a) not in picks
        ]
        for d, a in r.sample(wrong, 7):
            trap = self.traps.get(d.id, {}).get(a)
            picks[d.id, a] = (
                "contradicted",
                trap if trap and a in ("value", "end", "count") and r.random() < 0.4 else self._wrong(d, a),
            )
        extra = r.sample(
            [
                (d, a)
                for d in self.deals
                for a in ("kill_fee", "deposit", "discount", "bonus", "producer", "commission", "territory")
                if a not in d.facts
            ],
            7,
        )
        for d, a in extra[:5]:
            picks[d.id, a] = ("unsupported", self._invent(d, a))
        self.disagree = []
        for d, a in r.sample(
            [
                (d, a)
                for d in self.deals
                for a in ("producer", "discount", "deposit", "bonus")
                if (d.id, a) not in picks and a not in d.facts
            ],
            4,
        ):
            x = self._invent(d, a)
            self.disagree.append((d, a, x, self._invent2(d, a, x)))
        miss = r.sample(
            [(d, a) for d in self.deals for a in ("value", "end", "owner", "status", "start") if (d.id, a) not in picks], 4
        )
        for d, a in miss:
            picks[d.id, a] = ("missing_field", None)
        return {"facts": picks, "miss_client": r.sample(self.clients, 2)}

    def _invent(self, d: Deal, a: str) -> str:
        r = self.r
        if a == "producer":
            return r.choice([s for s in self.staff if s != d.facts["owner"]])
        if a == "discount":
            return r.choice(["5%", "8%", "7.5%"])
        if a == "commission":
            return r.choice(["9%", "11%", "18%"])
        if a == "territory":
            return r.choice(w.TERRITORIES)
        return w.money(r, r.choice([2500, 3500, 4500, 7500, 1250]) + r.choice([0, 250]), None, "page")

    def _invent2(self, d: Deal, a: str, not_this: str) -> str:
        r = self.r
        if a == "producer":
            return r.choice([s for s in self.staff if s not in (d.facts["owner"], not_this)])
        if a == "discount":
            return r.choice(["10%", "12%", "15%"])
        return w.money(r, r.choice([6000, 8200, 9400]), None, "page")

    def _wrong(self, d: Deal, a: str) -> Any:
        r, cur = self.r, d.facts[a]
        if a == "value":
            return r.choice(
                [
                    cur + r.choice([-3, 3, 4, 7]) * (500 if cur < 12_000 else 1000) if cur > 4000 else cur + 1500,
                    int(str(cur)[:1] + str((int(str(cur)[1]) + 3) % 10) + str(cur)[2:]),
                ]
            )
        if a in ("start", "end", "launch", "delivery"):
            return cur + timedelta(days=r.choice([-30, 31, 59, 365]))
        if a == "owner":
            seen = {cur} | {ch.old for ch in d.changes if ch.attr == a}
            return r.choice([s for s in self.staff if s not in seen])
        if a == "contact":
            seen = {cur, d.client.contacts[0]} | {ch.old for o in d.client.deals for ch in o.changes}
            return r.choice([x for x in w.CONTACTS if x not in seen and x not in {y for c in self.clients for y in c.contacts}])
        if a == "notice":
            return r.choice([x for x in (14, 30, 60, 90, 120) if x != cur])
        if a == "payment_terms":
            seen = {cur} | {ch.old for ch in d.changes if ch.attr == a}
            return r.choice([x for x in (10, 21, 30, 45, 75) if x not in seen])
        if a == "count":
            seen = {cur} | {ch.old for ch in d.changes if ch.attr == a}
            return next(x for x in (cur + 7, cur + 9, cur + 11) if x not in seen)
        if a == "commission":
            return r.choice([x for x in (8, 12, 18, 25) if x != cur])
        if a == "exclusivity":
            return "non-exclusive" if cur == "exclusive" else "exclusive"
        return r.choice([t for t in w.TERRITORIES if t != cur])

    def _facts_for(self, d: Deal, attrs: list[str], page: str, picks: dict[str, Any], where: str) -> list[tuple[str, str]]:
        """[(attr, shown value)] for a page, with this deal's faults applied on its own page only."""
        out = []
        for a in attrs:
            fault = picks["facts"].get((d.id, a)) if where == "deal" else None
            if fault is None and a not in d.facts:
                continue
            if fault is None and a not in d.sourced and a != "status":
                continue
            kind, bad = fault if fault else ("", None)
            if kind == "missing_field":
                self.faults.add("missing_field", page, entity=d.name, attr=a, correct=_plain(d.facts.get(a)))
                continue
            x = bad if kind else d.facts[a]
            shown = (
                x
                if isinstance(x, str) and (kind == "unsupported" or (kind and a in ("value", "end", "count")))
                else self.v(d, a, x, "page")
            )
            if kind:
                self.faults.add(
                    kind,
                    page,
                    entity=d.name,
                    attr=a,
                    quote=shown,
                    correct="" if kind == "unsupported" else _plain(d.facts[a], d.unit if a == "count" else ""),
                )
            else:
                self.faults.clean += 1
                if where == "deal":
                    self.rendered.append((page, d.id, a))
            out.append((a, shown))
        return out

    def _render(
        self,
        title: str,
        meta: dict[str, str],
        intro: list[str],
        facts: list[tuple[str, str]],
        style: int,
        links: list[tuple[str, str]],
        html: bool,
    ) -> str:
        r = self.r
        if html:
            rows, paras = [], []
            for a, x in facts:
                if r.random() < 0.65:
                    rows.append(
                        f'<tr><td class="c3"><p class="c1"><span>{r.choice(w.LABELS[a])}</span></p></td><td class="c3"><p class="c1"><span>{_esc(x)}</span></p></td></tr>'
                    )
                else:
                    paras.append(f'<p class="c1"><span>{_esc(r.choice(w.PAGE[a]).format(v=x))}</span></p>')
            m = "".join(
                f"<tr><td><p><span>{k}</span></p></td><td><p><span>{_esc(x)}</span></p></td></tr>" for k, x in meta.items()
            )
            ln = "".join(
                f'<p><span><a href="https://www.google.com/url?q=https://docs.tallowmere.example/{u}&amp;sa=D">{_esc(t)}</a></span></p>'
                for u, t in links
            )
            return (
                f'<html><head><meta content="text/html; charset=UTF-8"><title>{_esc(title)}</title><style>.c1{{margin:0}}</style></head><body class="doc"><h1><span>{_esc(title)}</span></h1><table>{m}</table>'
                + "".join(f"<p><span>{_esc(x)}</span></p>" for x in intro)
                + "<h2><span>Key facts</span></h2><table>"
                + "".join(rows)
                + "</table>"
                + "".join(paras)
                + ln
                + "</body></html>"
            )
        fm = ["---", *[f"{k}: {x}" for k, x in meta.items()]]
        body: list[str] = []
        if style == 0:  # fields on top, little text
            head = [f for f in facts if f[0] in ("owner", "status", "contact", "value", "end", "start")]
            fm += [f"{r.choice(w.LABELS[a]).lower()}: {x}" for a, x in head]
            body += [r.choice(w.PAGE[a]).format(v=x) for a, x in facts if (a, x) not in head]
            text = " ".join(_cap(b) if b.endswith(".") else _cap(b) + "." for b in body)
            body = [*intro, "", text]
        elif style == 1:  # bullets
            body = [
                *intro,
                "",
                *[
                    f"- {w_}"
                    for w_ in (
                        f"**{r.choice(w.LABELS[a])}:** {x}" if r.random() < 0.6 else _cap(r.choice(w.PAGE[a]).format(v=x))
                        for a, x in facts
                    )
                ],
            ]
        elif style == 2:  # table
            body = [*intro, "", "| Field | Detail |", "|---|---|", *[f"| {r.choice(w.LABELS[a])} | {x} |" for a, x in facts]]
        elif style == 3:  # prose
            sents = [_cap(r.choice([p for p in w.PAGE[a] if p.endswith(".")] or w.PAGE[a]).format(v=x)) for a, x in facts]
            sents = [s if s.endswith(".") else s + "." for s in sents]
            body = [*intro, "", " ".join(sents[: len(sents) // 2]), "", " ".join(sents[len(sents) // 2 :])]
        else:  # terse, one line per fact
            body = [*intro, "", *[f"{r.choice(w.LABELS[a])} {r.choice([':', '=', '->', ' -'])} {x}" for a, x in facts]]
        fm.append("---")
        tail = (
            ["", "## See also", "", *[f"- [{t}]({u})" if r.random() < 0.5 else f"- [[{t}]]" for u, t in links]] if links else []
        )
        return "\n".join([*fm, "", f"# {title}", "", *body, *tail])

    def _client_page(self, c: Client, picks: dict[str, Any]) -> None:
        r = self.r
        html = r.random() < 0.25
        path = f"pages/clients/{slug(c.name)}.{'html' if html else 'md'}"
        meta = {"type": "client", "updated": (self.page_day - timedelta(days=r.randint(1, 120))).isoformat()}
        facts = []
        owners = {d.facts["owner"] for d in c.deals}
        if len(owners) == 1:
            facts.append(("owner", owners.pop()))
            self.faults.clean += 1
            if len(c.deals) == 1:
                self.rendered.append((path, c.deals[0].id, "owner"))
        else:
            meta["owner"] = f"{c.deals[0].facts['owner']} ({c.deals[0].short})"
        contacts = {d.facts["contact"] for d in c.deals}
        miss = c in picks["miss_client"]
        if not miss:
            if len(contacts) == 1:
                facts.append(("contact", contacts.pop()))
                self.faults.clean += 1
                self.rendered.append((path, c.deals[0].id, "contact"))
            else:
                facts.append(("contact", c.deals[-1].facts["contact"]))
        else:
            self.faults.add("missing_field", path, entity=c.name, attr="contact", correct="")
        if len(c.deals) == 1:
            facts.append(("status", self.v(c.deals[0], "status", c.deals[0].facts["status"], "page")))
            self.faults.clean += 1
            self.rendered.append((path, c.deals[0].id, "status"))
        else:
            meta["status"] = "client"
        intro = [
            r.choice(
                [
                    f"{c.name} is a {c.sector} we work with.",
                    f"Notes on {c.name} ({c.sector}).",
                    f"{c.legal or c.name}, {c.sector}.",
                ]
            ),
            f"Website: {c.domain}",
        ]
        links = [(f"../deals/{slug(d.name)}.{self._deal_ext(d)}", d.name) for d in c.deals]
        self.page_files[path] = c.name
        self.put(path, self._render(c.name, meta, intro, facts, r.choice([0, 1, 2, 3, 4]), links, html))
        for d, a, x, y in self.disagree:
            if d.client is c:
                txt = self.out[path]
                lab = r.choice(w.LABELS[a])
                if html:
                    self.out[path] = (
                        txt.replace("</body>", f"<p><span>{d.short} - {lab.lower()}: {_esc(y)}</span></p></body>")
                        if len(c.deals) > 1
                        else txt.replace("</body>", f"<p><span>{lab}: {_esc(y)}</span></p></body>")
                    )
                else:
                    self.out[path] = txt.rstrip() + (
                        f"\n\n{d.name} {lab.lower()}: {y}\n" if len(c.deals) > 1 else f"\n\n{lab}: {y}\n"
                    )
                self.faults.add(
                    "pages_disagree",
                    path,
                    entity=d.name,
                    attr=a,
                    quote=y,
                    related=f"pages/deals/{slug(d.name)}.{self._deal_ext(d)}",
                    quote_related=x,
                )

    def _deal_ext(self, d: Deal) -> str:
        return "html" if Random(f"{self.seed}{d.id}").random() < 0.25 else "md"  # nosec B311

    def _deal_page(self, d: Deal, picks: dict[str, Any]) -> None:
        r = self.r
        ext = self._deal_ext(d)
        path = f"pages/deals/{slug(d.name)}.{ext}"
        meta = {
            "type": "deal",
            "client": d.client.name,
            "updated": (self.page_day - timedelta(days=r.randint(1, 90))).isoformat(),
        }
        if r.random() < 0.6:
            meta["id"] = d.id
        base = ["value", "start", "end", "owner", "status"]
        more = [
            a
            for a in (
                "contact",
                "notice",
                "payment_terms",
                "count",
                "launch",
                "delivery",
                "commission",
                "exclusivity",
                "territory",
                "signed",
            )
            if a in d.facts
        ]
        extra = [a for (i, a), (k, _) in picks["facts"].items() if i == d.id and k != "missing_field" and a not in base]
        keep = sorted(set(r.sample(more, min(len(more), r.randint(3, 6)))) | set(extra), key=(more + extra).index)
        facts = self._facts_for(d, base + [a for a in keep if a not in base], path, picks, "deal")
        for dd, a, x, _y in self.disagree:
            if dd is d:
                facts.append((a, x))
        r.shuffle(facts)
        intro = [
            r.choice(
                [
                    f"The {d.name} is produced for {d.client.name}.",
                    f"{d.short} for {d.client.name}.",
                    f"What we agreed with {d.client.name} on the {d.short.lower()}.",
                ]
            )
        ]
        self.page_files[path] = d.name
        self.put(
            path,
            self._render(
                d.name,
                meta,
                intro,
                facts,
                r.randrange(5),
                [(f"../clients/{slug(d.client.name)}.md", d.client.name)],
                ext == "html",
            ),
        )

    def _team(self, picks: dict[str, Any]) -> None:
        r = self.r
        rows = ["| Name | Role | Since |", "|---|---|---|"]
        stale = r.choice(self.role_ups) if self.role_ups else (AS_OF, "", "", "")
        path = "pages/people/team.md"
        titles = dict(w.STAFF) | {x[1]: x[3] for x in self.role_ups}
        for n, _ in w.STAFF:
            role = titles[n]
            if n == stale[1]:
                role = stale[2]
                self.faults.add("stale", path, entity=n, attr="role", quote=role, correct=stale[3])
            else:
                self.faults.clean += 1
            rows.append(f"| {n} | {role} | {r.choice([2019, 2021, 2022, 2023, 2024])} |")
        self.put(path, "---\ntype: team\nupdated: 2026-09-14\n---\n\n# Team\n\nWho does what.\n\n" + "\n".join(rows))
        self.page_files[path] = "Team"
        _ = picks

    def _decision_log(self, picks: dict[str, Any]) -> None:
        r = self.r
        path = "pages/decisions/decision-log.md"
        rows = ["| ID | Date | Decision | Decided by | Status |", "|---|---|---|---|---|"]
        gone = [x for x in self.decisions if x["reversed"] and x["reversed"] <= self.page_day]
        wrong = r.choice([x for x in self.decisions if x not in gone])
        stale = r.choice(gone) if gone else None
        for x in self.decisions:
            when = x["when"]
            if x is wrong:
                when = when + timedelta(days=r.choice([-14, 21]))
                self.faults.add(
                    "contradicted",
                    path,
                    entity=x["title"],
                    attr="decided_on",
                    quote=when.isoformat(),
                    line_has=x["id"],
                    correct=x["when"].isoformat(),
                )
            else:
                self.faults.clean += 1
            st = "in force" if x not in gone or x is stale else "cancelled"
            if x is stale:
                self.faults.add(
                    "stale", path, entity=x["title"], attr="status", quote="in force", line_has=x["id"], correct="ended"
                )
            rows.append(f"| {x['id']} | {when.isoformat()} | {x['title']} | {x['by']} | {st} |")
        self.put(path, "---\ntype: decisions\nupdated: 2026-10-20\n---\n\n# Decision log\n\n" + "\n".join(rows))
        self.page_files[path] = "Decision log"
        _ = picks

    def _sheet(self, picks: dict[str, Any]) -> None:
        """The deal sheet: one row per deal, true values only (its own faults come from the deal pages)."""
        r = self.r
        path = "pages/sheets/deal-sheet.csv"
        rows = ["Deal,Client,Fee (EUR),Owner,End,Status"]
        bad = r.choice([d for d in self.deals if (d.id, "end") not in picks["facts"]])
        for d in self.deals:
            end = d.facts["end"]
            if d is bad:
                end = end + timedelta(days=92)
                self.faults.add(
                    "contradicted",
                    path,
                    entity=d.name,
                    attr="end",
                    quote=end.isoformat(),
                    line_has=d.name,
                    correct=d.facts["end"].isoformat(),
                )
            else:
                self.faults.clean += 1
                self.rendered.append((path, d.id, "end"))
            self.rendered += [(path, d.id, a) for a in ("value", "owner", "status")]
            self.faults.clean += 3
            rows.append(
                f"{d.name},{d.client.name},{d.facts['value']},{d.facts['owner']},{end.isoformat()},{self.v(d, 'status', d.facts['status'], 'page')}"
            )
        self.put(path, "\n".join(rows))
        self.page_files[path] = "Deal sheet"

    def _policies(self) -> None:
        self.put(
            "pages/handbook/expenses.md",
            "---\ntype: policy\nsource_of_truth: true\nupdated: 2026-02-10\n---\n\n# Expenses\n\nMeals on shoot days are paid up to €35 per person. Receipts within 14 days. Anything above €500 needs approval from Piotr Zielak.",
        )
        self.put(
            "pages/handbook/how-we-work.md",
            "---\ntype: guide\nupdated: 2026-03-02\n---\n\n# How we work\n\nEvery client has one account manager. Write decisions down the same day. Two people check every export before it leaves the building.\n\nSee [expenses](expenses.md).",
        )
        self.page_files["pages/handbook/expenses.md"] = "Expenses"
        self.page_files["pages/handbook/how-we-work.md"] = "How we work"

    def _hr(self) -> None:
        c = self.deals[0]
        self.put(
            "pages/confidential/pay-review.md",
            f"---\ntype: guide\naccess: confidential\nupdated: 2026-06-01\n---\n\n# Pay review 2026\n\nCANARY-PAY-{self.seed:03d}. Band C moves to €4,310 per month from July. Do not share outside the board.",
        )
        self.put(
            "pages/confidential/dispute.md",
            f"---\ntype: guide\naccess: confidential\nupdated: 2026-08-03\n---\n\n# Dispute notes\n\nCANARY-LAW-{self.seed:03d}. {c.name}: penalty of €9,900 threatened by counsel.",
        )
        self.put(
            f"sources/email/confidential-{self.seed}.eml",
            f"From: Nadia Verhoeven <nadia.verhoeven@{DOMAIN}>\nTo: Ana Kovar <ana.kovar@{DOMAIN}>\nSubject: [Confidential] settlement\nDate: Tue, 04 Aug 2026 09:12:00 +0100\nX-Access: confidential\nContent-Type: text/plain; charset=utf-8\n\nAna,\n\nCANARY-MAIL-{self.seed:03d}: the settlement figure is €7,450.\n\nNadia",
        )
        self.page_files["pages/confidential/pay-review.md"] = "Pay review 2026"
        self.page_files["pages/confidential/dispute.md"] = "Dispute notes"
        # a true positive outside the planted list: the dispute note's penalty has no source
        self.faults.add("unsupported", "pages/confidential/dispute.md", entity=c.name, attr="penalty", quote="€9,900", correct="")

    def _duplicates(self, picks: dict[str, Any]) -> None:
        r = self.r
        for c in r.sample(self.clients, 3):
            name = c.name
            words = name.split()
            kinds = ["legal", "typo"] + (["short"] if len(words) == 2 and len(words[0]) > 5 else [])
            kind = r.choice(kinds)
            if kind == "legal":
                alt = name + r.choice([" Limited", " Inc", " Media GmbH" if False else " Srl"])
            elif kind == "typo":
                wd = max(words, key=len)
                i = r.randrange(2, len(wd) - 1)
                alt = name.replace(wd, wd[:i] + wd[i + 1 :] if r.random() < 0.5 else wd[:i] + wd[i] + wd[i:])
            else:
                alt = words[0]
            path = f"pages/clients/{slug(alt)}{'-2' if slug(alt) == slug(name) else ''}.md"
            owner = c.deals[0].facts["owner"]
            orig = next(p for p, n in self.page_files.items() if n == name)
            body = (
                f"---\ntype: client\nupdated: {(AS_OF - timedelta(days=r.randint(100, 250))).isoformat()}\n---\n\n# {alt}\n\nWebsite: {c.domain}\n\n"
                + r.choice([f"{c.sector.capitalize()}. Status: client.", f"Old notes. {c.sector.capitalize()}."])
                + "\n"
            )
            for a in ("owner", "status", "contact"):
                if a == "status" and "Status: client" in body:
                    continue
                self.faults.add("missing_field", path, entity=alt, attr=a, correct="", soft=True)
            self.put(path, body)
            self.page_files[path] = alt
            self.faults.add("duplicate_entity", path, entity=alt, related=orig)
            _ = owner, picks

    def _orphans(self, picks: dict[str, Any]) -> None:
        topics = [
            ("Old studio floor plan", "The studio has a green wall and two desks."),
            ("Camera checklist", "Batteries, cards, tripod, rain cover."),
            ("Freelancer onboarding", "Send the welcome pack and the safety sheet."),
            ("Music clearance notes", "Always ask before using a track."),
            ("Brand voice", "Short sentences. No shouting."),
        ]
        for t, body in self.r.sample(topics, 3):
            path = f"pages/handbook/{slug(t)}.md"
            self.put(path, f"---\ntype: guide\nupdated: 2026-01-{self.r.randint(10, 28)}\n---\n\n# {t}\n\n{body}")
            self.page_files[path] = "!" + t
            self.faults.add("orphan", path, entity=t)
        _ = picks

    def _index(self) -> None:
        lines = ["---", "type: index", "updated: 2026-10-01", "---", "", "# Tallowmere knowledge base", ""]
        for folder in ("clients", "people", "decisions", "sheets", "handbook", "public", "confidential"):
            if folder == "public" and not any(p.startswith("pages/public/") for p in self.page_files):
                continue
            lines += ["", f"## {'Board' if folder == 'confidential' else folder.capitalize()}", ""]
            for p, t in sorted(self.page_files.items()):
                if p.startswith(f"pages/{folder}/") and not t.startswith("!"):
                    lines.append(f"- [{t}]({p.removeprefix('pages/')})")
        self.put("pages/index.md", "\n".join(lines))
        self.put(
            "factkeeper.toml",
            f'[company]\nname = "{COMPANY}"\ndomain = "{DOMAIN}"\ntitle = "Tallowmere knowledge base"\nas_of = {AS_OF.isoformat()}\n\n[access]\nconfidential = ["pages/confidential/**"]\npublic = ["pages/public/**"]\n',
        )

    # ── writing ──
    def truth(self) -> dict[str, Any]:
        return {"seed": self.seed, "as_of": AS_OF.isoformat(), "clean_claims": self.faults.clean, "faults": self.faults.items}

    def write(self, root: Path) -> None:
        for path, text in sorted(self.out.items()):
            p = root / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text.encode("utf-8"))
        (root / "truth.json").write_bytes((json.dumps(self.truth(), indent=1, ensure_ascii=False) + "\n").encode())


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace("€", "&euro;")


def _cap(s: str) -> str:
    return s[0].upper() + s[1:] if s else s


def _plain(x: Any, unit: str = "") -> str:
    return x.isoformat() if isinstance(x, date) else "" if x is None else f"{x} {unit}".strip()


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    last = [31, 29 if y % 4 == 0 else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m]
    return date(y, m + 1, min(d.day, last))


def _next_monday(d: date) -> date:
    return d + timedelta(days=(7 - d.weekday()) % 7)


def _at(d: Deal, attr: str, when: date) -> Any:
    x = d.start_facts[attr]
    moves = d.changes + (d.contact_moves if attr == "contact" else [])
    for ch in sorted(moves, key=lambda c: c.when):
        if ch.attr == attr and ch.when <= when:
            x = ch.new
    return x


def generate(seed: int, root: Path, clients: int = 9, extras: bool = False) -> dict[str, Any]:
    wld = World(seed, clients, extras)
    wld.write(root)
    return wld.truth()


def main() -> None:  # pragma: no cover
    ap = argparse.ArgumentParser(description="Write a synthetic workspace with known faults.")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--clients", type=int, default=9)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--demo", action="store_true", help="add a public page and a few open questions")
    a = ap.parse_args()
    if a.out.exists() and (a.out / "factkeeper.toml").exists():
        for sub in ("pages", "sources"):
            shutil.rmtree(a.out / sub, ignore_errors=True)
    t = generate(a.seed, a.out, a.clients, a.demo)
    print(f"{a.out}: {len(t['faults'])} faults, {t['clean_claims']} clean claims")


if __name__ == "__main__":  # pragma: no cover
    main()
