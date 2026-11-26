# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Who and what the documents talk about: organisations, deals, people and decisions.

The registry is built from the CRM rows, the pages' own titles and fields, contract parties and e-mail
headers. Mentions in text are found by name, short name, identifier, first name, initials or a one-letter
typo, and stay ambiguous (several candidates) when the text does not say which one is meant.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import combinations

from factkeeper import lexicon as lx
from factkeeper.documents import Doc, Statement

LEGAL = {
    "ltd", "limited", "llc", "inc", "gmbh", "srl", "spa", "sa", "sas", "bv", "nv", "ag", "plc", "co", "corp", "oy", "as", "ab",
    "kg", "aps", "company", "pty", "ug", "oü", "sl", "lda", "asa",
}  # fmt: skip
GENERIC = {
    "the", "a", "an", "of", "and", "for", "group", "media", "sports", "sport", "club", "project", "deal", "agreement", "contract",
    "season", "series", "client", "package", "retainer", "bundle", "services", "programme", "program", "page", "campaign", "production", "partnership", "sponsorship", "international", "with",
}  # fmt: skip
COMMON = {
    "summit", "city", "united", "river", "north", "south", "east", "west", "first", "national", "global", "new", "open", "royal", "old",
    "star", "blue", "red", "green", "white", "black", "gold", "silver", "world", "home", "play", "live", "final", "cup", "league",
    "union", "athletic", "athletics", "racing", "sports", "media", "group", "club", "team", "nord", "peak", "coast", "high", "wild",
    "bright", "swift", "harbour", "bridge", "rapid", "march", "may", "june", "april", "will", "mark", "grant", "bill", "rich", "page",
}  # fmt: skip
DISCRIMINATORS = {
    "women", "womens", "men", "mens", "youth", "academy", "foundation", "juniors", "junior", "reserves", "ii", "iii", "digital",
    "north", "south", "east", "west", "northern", "southern", "eastern", "western", "uk", "us", "usa", "europe", "asia", "africa",
    "summer", "winter", "spring", "autumn", "phase", "part", "volume", "masters", "open", "trust", "ventures", "radio", "tv",
    "events", "retail", "holdings", "indoor", "outdoor", "cup", "league", "trophy", "marathon", "podcast", "docuseries", "highlights",
    "newsletter", "shorts", "app", "studio", "fc", "rfc", "cc", "bc", "hc", "ac",
}  # fmt: skip

KIND_BY_TYPE = {
    "client": "org", "account": "org", "customer": "org", "partner": "org", "sponsor": "org", "company": "org", "organisation": "org",
    "organization": "org", "supplier": "org", "vendor": "org", "deal": "deal", "project": "deal", "contract": "deal", "campaign": "deal",
    "production": "deal", "engagement": "deal", "show": "deal", "person": "person", "staff": "person", "employee": "person",
    "profile": "person", "decision": "decision", "decisions": "topic", "policy": "topic", "index": "topic", "guide": "topic", "team": "topic",
}  # fmt: skip
KIND_BY_FOLDER = {
    "clients": "org", "accounts": "org", "partners": "org", "customers": "org", "deals": "deal", "projects": "deal", "contracts": "deal",
    "campaigns": "deal", "shows": "deal", "people": "person", "staff": "person", "team": "person", "decisions": "decision",
}  # fmt: skip

_WORDS = re.compile(r"[A-Za-zÀ-ž0-9][A-Za-zÀ-ž0-9&]*(?:['’][A-Za-z]{2,})?|&")
ID_RX = re.compile(r"\b[A-Z]{1,6}-\d{2,4}(?:-\d{1,4})*\b")


def fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


def tokens(s: str) -> list[str]:
    return [t if t != "&" else "and" for t in (fold(m.group(0)).replace("’", "'") for m in _WORDS.finditer(s))]


def core(name: str) -> list[str]:
    """A name without legal form and leading article: what people say."""
    return list(_core(name))


@lru_cache(maxsize=50_000)
def _core(name: str) -> tuple[str, ...]:
    name = re.sub(
        r"\b(S)\.\s?(r\.\s?l|p\.\s?A|A)\b\.?", lambda m: "S" + re.sub(r"\W", "", m.group(2)), name
    )  # S.r.l., S.p.A., S.A.
    t = [x for x in tokens(re.sub(r"\b([A-Z])\.(?=[A-Z]\.|\s|$)", r"\1", name)) if x not in LEGAL]
    while t and t[0] == "the":
        t = t[1:]
    return tuple(t or tokens(name))


def _less_one(w: str) -> set[str]:
    """The word and the word less any one letter: two words one edit apart share one of these."""
    return {w, *(w[:i] + w[i + 1 :] for i in range(len(w)))}


def edit1(a: str, b: str) -> bool:
    """Equal up to one insertion, deletion, substitution or swap of neighbours."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    if len(a) == len(b):
        return a[i + 1 :] == b[i + 1 :] or (a[i : i + 2] == b[i : i + 2][::-1] and a[i + 2 :] == b[i + 2 :])
    if len(a) > len(b):
        a, b = b, a
    return a[i:] == b[i + 1 :]


def _like(a: str, b: str) -> bool:
    """The same word, allowing one typing error in words long enough for it to be one."""
    return edit1(a, b) if max(len(a), len(b)) >= 5 else a == b


@dataclass
class Entity:
    id: str
    kind: str
    name: str
    aliases: set[str] = field(default_factory=set)
    ids: set[str] = field(default_factory=set)
    domains: set[str] = field(default_factory=set)
    parent: str | None = None
    org: str | None = None  # where a contact works
    staff: bool = False
    pages: list[str] = field(default_factory=list)
    origins: list[tuple[str, int]] = field(default_factory=list)  # (path, line) that names it
    contacts: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Ref:
    start: int
    end: int
    ids: tuple[str, ...]
    kind: str
    fuzzy: bool = False
    weak: bool = False  # a short name ("the docuseries"), not the full one


@dataclass
class Registry:
    entities: dict[str, Entity] = field(default_factory=dict)
    company: set[str] = field(default_factory=set)
    domain: str = ""
    page_entity: dict[str, str] = field(default_factory=dict)
    doc_entity: dict[str, str] = field(default_factory=dict)
    heading_entity: dict[tuple[str, str], str] = field(default_factory=dict)  # a decision written as a heading
    group: dict[str, str] = field(default_factory=dict)  # entity -> representative of its duplicates
    duplicates: list[tuple[str, str, float, str]] = field(default_factory=list)
    _index: dict[str, dict[tuple[str, ...], list[tuple[str, bool]]]] = field(default_factory=dict)  # first word, phrase
    _lengths: dict[str, list[int]] = field(default_factory=dict)  # the lengths of the phrases that start with a word
    _near: dict[str, set[str]] = field(default_factory=dict)  # a word less one letter: the fuzzy words it can come from
    _by_id: dict[str, list[str]] = field(default_factory=dict)
    _ids_key: tuple[int, int] | None = None
    _deals: dict[str, list[str]] = field(default_factory=dict)
    _deals_key: tuple[int, int, int] | None = None
    _built: int = 0
    _fuzzy: dict[str, set[str]] = field(default_factory=dict)
    _initials: dict[str, set[str]] = field(default_factory=dict)

    # ── building ──
    def add(self, kind: str, name: str, origin: tuple[str, int] | None = None) -> Entity:
        key = " ".join(core(name)) if kind != "decision" else " ".join(tokens(name))[:90]
        eid = f"{kind}:{key}"
        e = self.entities.get(eid)
        if e is None:
            e = self.entities[eid] = Entity(eid, kind, name.strip())
        e.aliases.add(name.strip())
        if origin and origin not in e.origins:
            e.origins.append(origin)
        return e

    def find(self, kind: str, name: str) -> Entity | None:
        c = core(name)
        e = self.entities.get(f"{kind}:{' '.join(c)}")
        if e:
            return e
        for e in self.entities.values():
            if e.kind == kind and any(core(a) == c for a in e.aliases):
                return e
        if kind == "person" and len(c) == 1:
            hits = [e for e in self.entities.values() if e.kind == "person" and c[0] in core(e.name)]
            return hits[0] if len(hits) == 1 else None
        return None

    def rep(self, eid: str) -> str:
        seen = set()
        while eid in self.group and eid not in seen:
            seen.add(eid)
            eid = self.group[eid]
        return eid

    def deals_of(self, org: str) -> list[str]:
        """The deals of an organisation, from an index made once: asked for every claim, a walk over all would be quadratic."""
        key = (len(self.entities), len(self.group), self._built)
        if self._deals_key != key:
            deals: dict[str, set[str]] = defaultdict(set)
            for e in self.entities.values():
                if e.kind == "deal" and e.parent:
                    deals[self.rep(e.parent)].add(self.rep(e.id))
            self._deals, self._deals_key = {k: sorted(v) for k, v in deals.items()}, key
        return list(self._deals.get(self.rep(org), []))

    def family(self, eid: str) -> str:
        """The organisation behind a deal, or the entity itself."""
        e = self.entities.get(eid)
        return self.rep(e.parent) if e is not None and e.kind == "deal" and e.parent else self.rep(eid)

    # ── mentions ──
    def index(self) -> None:
        self._built += 1  # the deals are indexed again with the names
        self._index, self._fuzzy, self._initials = {}, defaultdict(set), defaultdict(set)
        phrases: dict[tuple[str, ...], set[str]] = defaultdict(set)
        weak: dict[tuple[str, ...], set[str]] = defaultdict(set)
        firsts: dict[str, set[str]] = defaultdict(set)
        for e in self.entities.values():
            if e.kind == "decision":
                continue
            for a in e.aliases | {e.name}:
                for t in (tuple(tokens(a)), tuple(core(a))):
                    if t and not (len(t) == 1 and (len(t[0]) < 3 or t[0] in GENERIC)):
                        phrases[t].add(e.id)
            c = core(e.name)
            if e.kind == "person" and len(c) >= 2:
                weak[(c[0],)].add(e.id)
                if len(c[-1]) >= 4:
                    weak[(c[-1],)].add(e.id)
                weak[(c[0][0], c[-1])].add(e.id)
                weak[(c[0], c[-1][0])].add(e.id)
                if e.staff:
                    self._initials["".join(x[0] for x in c).upper()].add(e.id)
            elif e.kind == "org" and len(c) >= 2:
                firsts[c[0]].add(e.id)
                if len(c) >= 3:
                    weak[tuple(c[:2])].add(e.id)
        for w, ids in firsts.items():
            reps = {self.rep(i) for i in ids}
            if len(reps) == 1 and len(w) >= 4 and w not in COMMON and w not in GENERIC:
                weak[(w,)] |= ids
        for e in self.entities.values():  # a deal without its client's words: "the docuseries"
            if e.kind != "deal":
                continue
            own = set(core(self.entities[e.parent].name)) if e.parent in self.entities else set()
            rest = tuple(t for t in core(e.name) if t not in own and not re.fullmatch(r"20\d\d|\d{2}", t))
            if len(rest) >= 2 and not all(x in GENERIC for x in rest):
                weak[rest].add(e.id)
            if len(rest) >= 1 and (len(rest[-1]) >= 6 and rest[-1] not in GENERIC and rest[-1] not in COMMON):
                weak[(rest[-1],)].add(e.id)
        for t, ids in phrases.items():
            for i in ids:
                self._index.setdefault(t[0], {}).setdefault(t, []).append((i, False))
        for t, ids in weak.items():
            for i in ids:
                if i not in phrases.get(t, set()):
                    self._index.setdefault(t[0], {}).setdefault(t, []).append((i, True))
        self._lengths = {w: sorted({len(t) for t in ts}) for w, ts in self._index.items()}
        for e in self.entities.values():
            if e.kind in ("org", "person"):
                c = core(e.name)
                for w in {c[0], c[-1]} if e.kind == "person" else {c[0]}:
                    if len(w) >= 6 and w not in COMMON and w not in GENERIC:
                        self._fuzzy[w].add(e.id)
        self._near = {}
        for w in self._fuzzy:
            for v in _less_one(w):
                self._near.setdefault(v, set()).add(w)

    def _with_id(self, found: str) -> list[str]:
        key = (len(self.entities), self._built)
        if self._ids_key != key:
            self._by_id = {}
            for e in self.entities.values():
                for x in e.ids:
                    self._by_id.setdefault(x, []).append(e.id)
            self._ids_key = key
        return self._by_id.get(found, [])

    def mentions(self, text: str) -> list[Ref]:
        toks = [(fold(m.group(0)).replace("’", "'"), m.start(), m.end()) for m in _WORDS.finditer(text)]
        toks = [
            ("and" if t == "&" else re.sub(r"'s$", "", t), a, a + len(m) if (m := re.sub(r"['’]s$", "", text[a:b])) else b)
            for t, a, b in toks
        ]
        out: list[Ref] = []
        i = 0
        while i < len(toks):
            best: tuple[int, set[str], bool] | None = None
            starting = self._index.get(toks[i][0], {})
            for n in self._lengths.get(toks[i][0], []):
                if i + n > len(toks):
                    break
                for eid, _weak in starting.get(tuple(t[0] for t in toks[i : i + n]), []):
                    if _weak and not text[toks[i][1]].isupper() and self.entities[eid].kind != "deal":
                        continue
                    if best is None or n > best[0]:
                        best = (n, {eid}, _weak)
                    elif n == best[0]:
                        best = (n, best[1] | {eid}, best[2] and _weak)
            if best is None and (hit := self._initials.get(text[toks[i][1] : toks[i][2]])):
                best = (1, set(hit), True)
            if best is None and len(toks[i][0]) >= 6 and text[toks[i][1]].isupper():
                words = {w for v in _less_one(toks[i][0]) for w in self._near.get(v, ())}
                near = {e for w in sorted(words) if edit1(w, toks[i][0]) for e in self._fuzzy[w]}
                if near and len({self.rep(x) for x in near}) == 1:
                    out.append(Ref(toks[i][1], toks[i][2], tuple(sorted(near)), self.entities[next(iter(near))].kind, True))
                    i += 1
                    continue
            if best:
                n, ids, weak = best
                kinds = {self.entities[x].kind for x in ids}
                kind = (
                    "person"
                    if "person" in kinds and len(kinds) == 1
                    else "deal"
                    if kinds == {"deal"}
                    else "org"
                    if "org" in kinds
                    else kinds.pop()
                )
                ids = {x for x in ids if self.entities[x].kind == kind}
                out.append(Ref(toks[i][1], toks[i + n - 1][2], tuple(sorted(ids)), kind, weak=weak))
                i += n
            else:
                i += 1
        for found in ID_RX.finditer(text):
            for eid in self._with_id(found.group(0)):
                out.append(Ref(found.start(), found.end(), (eid,), self.entities[eid].kind))
        return sorted(out, key=lambda r: (r.start, -r.end))


# ── tables that name entities ──────────────────────────────────────────────────────────────────

_ACCOUNT = re.compile(r"^(?:account|company|client|customer|organi[sz]ation|partner|org)(?:\s*name)?$", re.I)
_DEAL = re.compile(r"^(?:deal|opportunity|project|engagement|production|show)(?:\s*(?:name|title))?$", re.I)
_PERSON = re.compile(r"^(?:contact|person|full name|employee|who|colleague|team member|staff|name)(?:\s*name)?$", re.I)
_IDCOL = re.compile(
    r"^(?:(?:deal|contract|account|opportunity|project|record|crm|agreement)[\s_-]*)?(?:id|ref(?:erence)?|no\.?|number|code|key)$",
    re.I,
)
_MAIL = re.compile(r"^(?:e-?mail|email address|mail)$", re.I)
_SITE = re.compile(r"^(?:domain|web\s?site|web|url)$", re.I)
_ROLE = re.compile(r"^(?:role|title|job title|position|function)$", re.I)
_DECISION = re.compile(r"^(?:decision|what (?:we|was) decided|resolution|outcome)$", re.I)
WHAT = re.compile(r"^(?:what|title|subject|topic|summary|rule)$", re.I)
PUBLIC_MAIL = {"gmail.com", "outlook.com", "hotmail.com", "icloud.com", "yahoo.com", "proton.me"}


def rows_of(doc: Doc) -> list[list[Statement]]:
    out: dict[int, list[Statement]] = {}
    for s in doc.statements:
        if s.row >= 0 and s.label:
            out.setdefault(s.row, []).append(s)
    return list(out.values())


def _cell(row: list[Statement], rx: re.Pattern[str]) -> Statement | None:
    return next((s for s in row if rx.match(s.label.strip())), None)


def _domain(text: str) -> str:
    m = re.search(r"(?:@|https?://(?:www\.)?|www\.|^)([a-z0-9-]+(?:\.[a-z0-9-]+)+)", text.strip().lower())
    return m.group(1) if m else ""


def page_kind(doc: Doc) -> str:
    t = doc.meta.get("type", doc.meta.get("kind", "")).strip().lower()
    if t:
        return KIND_BY_TYPE.get(t, "topic")
    if doc.kind == "sheet":
        return "topic"
    folders = doc.path.lower().split("/")[:-1]
    stem = doc.path.lower().rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if stem in ("index", "readme", "home", "overview"):
        return "topic"
    return next((KIND_BY_FOLDER[f] for f in reversed(folders) if f in KIND_BY_FOLDER), "topic")


_PREFIX = re.compile(
    r"^(?:client|account|customer|deal|project|partner|person|profile|decision|about|contract)\s*(?:profile|page|sheet|card)?\s*[:–—-]\s+",
    re.I,
)
_SUFFIX = re.compile(
    r"\s+[–—-]\s+(?:client|account|deal|project|partner)?\s*(?:profile|page|sheet|card|overview|summary|notes|brief|fact sheet)$|\s+\((?:client|account|deal|project)\)$",
    re.I,
)


def page_name(doc: Doc) -> str:
    name = doc.meta.get("name") or doc.meta.get("title") or doc.title
    return _SUFFIX.sub("", _PREFIX.sub("", name)).strip() or doc.title


def build(docs: list[Doc], company: str = "", domain: str = "") -> Registry:
    reg = Registry()
    pages = [d for d in docs if d.role == "page"]
    sources = [d for d in docs if d.role == "source"]
    mail_domains = Counter(a.split("@")[1] for d in sources for a in {a for _, a in d.people})
    reg.domain = domain or (mail_domains.most_common(1)[0][0] if mail_domains else "")
    if company:
        reg.company.add(" ".join(core(company)))
    for d in sorted(sources, key=lambda x: x.path):
        if d.kind == "crm":
            _crm(reg, d)
    for d in sorted(pages, key=lambda x: (page_kind(x) != "org", page_kind(x) != "deal", x.path)):
        _page(reg, d)
    for d in sorted(pages, key=lambda x: x.path):
        _page_tables(reg, d)
    _mail_people(reg, sources)
    for d in sorted(sources, key=lambda x: x.path):
        if d.kind in ("contract", "amendment"):
            _contract(reg, d)
    _link_parents(reg)
    _duplicates(reg)
    reg.index()
    if _link_by_text(reg, docs):
        reg.index()
    if _link_by_contract(reg, docs):
        reg.index()
    for d in docs:
        if eid := _subject(reg, d):
            reg.doc_entity[d.path] = eid
    return reg


def _crm(reg: Registry, d: Doc) -> None:
    stem = d.path.lower()
    for row in rows_of(d):
        acc, deal, per = _cell(row, _ACCOUNT), _cell(row, _DEAL), _cell(row, _PERSON)
        rid, mail, site = _cell(row, _IDCOL), _cell(row, _MAIL), _cell(row, _SITE)
        named = next((s for s in row if re.match(r"^name$", s.label.strip(), re.I)), None)
        if deal is None and named is not None and re.search(r"deal|opportunit|project", stem):
            deal, per = named, None
        if acc is None and named is not None and re.search(r"account|compan|client|organi", stem):
            acc, per = named, None
        org = None
        if acc is not None:
            org = reg.add("org", acc.text, (d.path, acc.line))
            if site is not None and (dm := _domain(site.text)):
                org.domains.add(dm)
            if mail is not None and deal is None and (dm := _domain(mail.text)) and dm not in PUBLIC_MAIL and dm != reg.domain:
                org.domains.add(dm)
        if deal is not None:
            e = reg.add("deal", deal.text, (d.path, deal.line))
            if org is not None:
                e.parent = org.id
            for s in row:
                for m in ID_RX.finditer(s.text):
                    if _IDCOL.match(s.label.strip()):
                        e.ids.add(m.group(0))
        elif org is not None and rid is not None and ID_RX.fullmatch(rid.text.strip()):
            org.ids.add(rid.text.strip())
        if per is not None and (mail is not None or acc is not None) and deal is None and 1 < len(per.text.split()) <= 4:
            p = reg.add("person", per.text, (d.path, per.line))
            dm = _domain(mail.text) if mail is not None else ""
            p.staff = p.staff or bool(dm and dm == reg.domain)
            if org is not None and not p.staff:
                p.org = org.id
                org.contacts.add(p.id)


def _page(reg: Registry, d: Doc) -> None:
    kind = page_kind(d)
    if kind == "topic":
        return
    name = page_name(d)
    e = reg.add(kind, name, (d.path, 1))
    if not e.pages and kind != "decision":
        e.name = e.name or name
    e.pages.append(d.path)
    reg.page_entity[d.path] = e.id
    for a in d.list_meta("aliases") + d.list_meta("also known as") + d.list_meta("alias"):
        e.aliases.add(a)
    for k in ("id", "ref", "reference", "deal id", "deal_id", "contract", "contract id", "agreement", "contract_id"):
        e.ids.update(ID_RX.findall(d.meta.get(k, "")))
    for k in ("website", "domain", "web", "url"):
        if dm := _domain(d.meta.get(k, "")):
            e.domains.add(dm)
    for s in d.statements:
        if not s.front and re.fullmatch(r"(?:website|domain|web)", s.label, re.I) and (dm := _domain(s.text)):
            e.domains.add(dm)
        if (
            not s.front
            and kind in ("deal", "org")
            and re.search(r"\b(?:id|ref(?:erence)?|agreement no|contract no)\b", s.label or s.text.split(":")[0][:24], re.I)
        ):
            e.ids.update(ID_RX.findall(s.text))
        if s.front and s.label in ("contact", "main contact", "client contact") and 1 < len(s.text.split()) <= 3:
            e.contacts.add("person:" + " ".join(core(s.text)))
        if m := re.match(
            r"(?:also (?:known|referred to) as|aka|formerly|previously known as|short name)\s*:?\s+(.{2,60}?)[.]?$", s.text, re.I
        ):
            e.aliases.add(m.group(1).strip(" \"'“”"))
        if (
            not s.front
            and (m := re.search(r"\b(?:website|web|site)\s*(?::|is|-)\s*(\S+\.\w{2,})", s.text, re.I))
            and (dm := _domain(m.group(1)))
        ):
            e.domains.add(dm)
    if kind == "org":
        for dm in re.findall(r"(?:[\w.+-]+@|\bwww\.)([a-z0-9-]+(?:\.[a-z0-9-]+)+)", d.raw.lower()):
            if dm not in PUBLIC_MAIL and dm != reg.domain:
                e.domains.add(dm)
    if kind == "deal":
        for k in ("client", "account", "customer", "partner"):
            if d.meta.get(k):
                org = reg.find("org", d.meta[k]) or reg.add("org", d.meta[k])
                e.parent = e.parent or org.id


_DATED = re.compile(
    r"^\s*(?:\d{1,2}[./\s-]+(?:\w+|\d{1,2})[./\s-]+\d{2,4}|\d{4}-\d{2}-\d{2}|[A-Z][a-z]+ \d{1,2}(?:st|nd|rd|th)?,? \d{4})\s*[:–—|-]\s*"
)


_TEAM = re.compile(r"\b(?:team|people|crew|staff|who is who|who does what|roles?|colleagues)\b", re.I)


def is_team(d: Doc) -> bool:
    """A page that lists the company's own people."""
    return d.role == "page" and _TEAM.search(d.path.replace("-", " ") + " " + d.title) is not None


def _page_tables(reg: Registry, d: Doc) -> None:
    if re.search(r"decision|decided", d.path + " " + d.title, re.I):
        for s in d.statements:
            if s.heading and (m := _DATED.match(s.text)) and len(s.text) - m.end() > 8:
                e = reg.add("decision", s.text[m.end() :], (d.path, s.line))
                e.ids.update(ID_RX.findall(s.text))
                reg.heading_entity[d.path, s.text] = e.id
    if is_team(d):
        for s in d.statements:  # "Joana Reis - Editor"
            m = re.match(r"([A-ZÀ-Ž][\w'’-]+(?: [A-ZÀ-Ž][\w'’-]+){1,2})\s*(?:,|:|\(|[–—-]\s)\s*(.{3,60})$", s.text)
            if m and s.row < 0 and not s.front and lx.ROLE.match(m.group(2)) and not re.search(r"\bat [A-Z]", m.group(2)):
                reg.add("person", m.group(1), (d.path, s.line)).staff = True
    log = re.search(r"decision|decided", d.path + " " + d.title, re.I) is not None
    for row in rows_of(d):
        per, role = _cell(row, _PERSON), _cell(row, _ROLE)
        if per is not None and role is not None and 1 < len(per.text.split()) <= 4 and per.text[0].isupper():
            mail = _cell(row, _MAIL)
            p = reg.add("person", per.text, (d.path, per.line))
            acc = _cell(row, _ACCOUNT)
            if acc is None or " ".join(core(acc.text)) in reg.company:
                p.staff = not (mail is not None and _domain(mail.text) not in ("", reg.domain)) or p.staff
            for s in row:
                if re.fullmatch(r"initials|short|abbr\.?", s.label.strip(), re.I):
                    p.aliases.add(s.text.strip())
        dated = any(re.fullmatch(r"(?:decided|agreed|resolved)(?: on)?", s.label.strip(), re.I) for s in row)
        dec = _cell(row, _DECISION) or (_cell(row, WHAT) if log or dated else None)
        if dec is not None and len(dec.text) > 8:
            e = reg.add("decision", dec.text, (d.path, dec.line))
            for s in row:
                if _IDCOL.match(s.label.strip()) or s.label.strip() == "#":
                    e.ids.update(ID_RX.findall(s.text))


def _own_domain(dm: str, names: set[str]) -> bool:
    """'morrowbikes.example' belongs to 'Morrow Bikes', 'nordlysski.example' to 'Nordlys Ski Federation'."""
    root = re.sub(r"[^a-z0-9]", "", dm.rsplit(".", 1)[0].split(".")[-1])
    for n in names:
        c = core(n)
        joined = "".join(c)
        if len(root) >= 5 and (
            joined.startswith(root)
            or (root.startswith(c[0]) and len(c[0]) >= 5 and (len(c) == 1 or root in joined or root.startswith(c[0] + c[1][:3])))
        ):
            return True
    return False


def _mail_people(reg: Registry, sources: list[Doc]) -> None:
    domains = {a.split("@")[1] for d in sources for _, a in d.people} - PUBLIC_MAIL - {reg.domain}
    taken = {x for e in reg.entities.values() for x in e.domains}
    for dm in sorted(domains - taken):
        fit = [e for e in reg.entities.values() if e.kind == "org" and not e.domains and _own_domain(dm, e.aliases | {e.name})]
        if len(fit) == 1:
            fit[0].domains.add(dm)
    for d in sources:
        for name, addr in d.people:
            dm = addr.split("@")[1]
            if len(name.split()) < 2 or not re.match(r"[A-ZÀ-Ž]", name) or "@" in name:
                continue
            if "," in name:  # "Keller, Jonas"
                a, _, b = name.partition(",")
                name = f"{b.strip()} {a.strip()}"
            p = reg.add("person", name)
            if dm == reg.domain:
                p.staff = True
            elif dm not in PUBLIC_MAIL:
                for e in list(reg.entities.values()):
                    if e.kind == "org" and dm in e.domains:
                        p.org = e.id
                        e.contacts.add(p.id)


_PARTIES = re.compile(
    r"\bbetween\s*:?\s+(?:\(?[1iA]\)\s*)?(?P<a>[A-ZÀ-Ž][^,;(\n]{2,70}?)\s*(?:[,(].{0,160}?)?\s+and\s+(?:\(?[2iB]{1,2}\)\s*)?(?P<b>[A-ZÀ-Ž][^,;(\n]{2,70}?)\s*(?=[,;(\n]|\.(?:\s|$)|$)",
    re.S,
)


def _contract(reg: Registry, d: Doc) -> None:
    head = re.sub(r"[*_#]", "", d.raw[:3000])
    m = _PARTIES.search(head)
    orgs = []
    if m:
        for g in ("a", "b"):
            name = re.sub(r"\s+", " ", m.group(g)).strip(" .")
            name = re.split(r"\s+(?:on|dated|made|with|for|at|as|of the|\d)\b", name)[0].strip(" .")
            if " ".join(core(name)) in reg.company or (
                reg.company and any(set(c.split()) <= set(core(name)) for c in reg.company)
            ):
                continue
            if 1 <= len(name.split()) <= 7:
                orgs.append(
                    reg.find("org", name) or _near(reg, "org", name) or _kin(reg, name) or reg.add("org", name, (d.path, 1))
                )
    ids = set(ID_RX.findall(head))
    owner = next((e for e in reg.entities.values() if e.ids & ids and e.kind == "deal"), None)
    if owner is not None:
        reg.doc_entity[d.path] = owner.id
        if orgs and not owner.parent:
            owner.parent = orgs[0].id
    elif orgs:
        reg.doc_entity[d.path] = orgs[0].id


def _near(reg: Registry, kind: str, name: str) -> Entity | None:
    c = core(name)
    for e in reg.entities.values():
        k = core(e.name)
        if e.kind == kind and len(k) == len(c) and all(_like(x, y) for x, y in zip(k, c, strict=True)):
            return e
    return None


def _kin(reg: Registry, name: str) -> Entity | None:
    """'Hartmann Optik GmbH' in a contract is the 'Hartmann Optics' everybody else writes about."""
    c = core(name)
    if len(c) < 2 or len(c[0]) < 5 or c[0] in COMMON:
        return None
    fit = [
        e
        for e in reg.entities.values()
        if e.kind == "org" and core(e.name)[:1] == c[:1] and similarity(e.name, name) >= 0.6 and not conflict(e.name, name)
    ]
    if len(fit) == 1:
        fit[0].aliases.add(name)
        return fit[0]
    return None


def _distinct(name: str) -> set[str]:
    """The words of a deal's name that could tell it apart in a contract."""
    return {t for t in core(name) if len(t) >= 4 and t not in COMMON and t not in GENERIC and not t.isdigit()}


def _link_by_contract(reg: Registry, docs: list[Doc]) -> bool:
    """A deal filed under no client belongs to the client of the only contract that names every telling word of it
    ('Oak Hill Primary re-roof' in the contract with Oak Hill School Board)."""
    papers = []
    for d in docs:
        org = reg.entities.get(reg.rep(reg.doc_entity.get(d.path, "")))
        if d.kind in ("contract", "amendment") and org is not None and org.kind == "org":
            papers.append((org.id, set(tokens(d.title or "")) | set(tokens(d.raw[:6000]))))
    found = False
    for e in reg.entities.values():
        if e.kind != "deal" or e.parent or len(words := _distinct(e.name)) < 2:
            continue
        orgs = {org for org, said in papers if 3 * len(words & said) >= 2 * len(words)}  # two thirds: "re-roof" is not "roof"
        if len(orgs) == 1:
            e.parent = orgs.pop()
            found = True
    return found


def _link_parents(reg: Registry) -> None:
    """A deal named after its client belongs to it."""
    orgs = [e for e in reg.entities.values() if e.kind == "org"]
    for e in reg.entities.values():
        if e.kind == "deal" and not e.parent:
            t = core(e.name)
            fit = [
                o
                for o in orgs
                if (c := core(o.name)) and (t[: len(c)] == c or (len(c[0]) >= 5 and t[:1] == c[:1] and c[0] not in COMMON))
            ]
            if not fit:  # 'Leek plants from Wierzba Sad'; 'Oak Hill Primary re-roof' of Oak Hill School Board
                fit = [
                    o
                    for o in orgs
                    if (c := core(o.name))
                    and (
                        (len(c) >= 2 and any(t[i : i + len(c)] == c for i in range(1, len(t) - len(c) + 1)))
                        or (len(c) >= 2 and len(t) > 2 and t[:2] == c[:2] and not set(c[:2]) & (COMMON | GENERIC))
                        or (len(c[0]) == 4 and t[:1] == c[:1] and c[0] not in COMMON | GENERIC)
                    )
                ]
                fit = fit if len(fit) == 1 else []
            if fit:
                e.parent = max(fit, key=lambda o: len(core(o.name))).id


def _link_by_text(reg: Registry, docs: list[Doc]) -> bool:
    """A deal nobody filed under a client belongs to the only client its page, or its contract, talks about."""
    found = False
    for d in docs:
        eid = reg.page_entity.get(d.path) or _subject(reg, d)
        e = reg.entities.get(eid or "")
        if e is None or e.kind != "deal" or e.parent or (d.role == "source" and d.kind not in ("contract", "amendment")):
            continue
        orgs = {reg.rep(x) for s in d.statements if not s.heading for r in reg.mentions(s.text) if r.kind == "org" for x in r.ids}
        if len(orgs) == 1:
            e.parent = orgs.pop()
            found = True
    return found


# ── duplicates ─────────────────────────────────────────────────────────────────────────────────


def _grams(s: str) -> set[str]:
    s = f"  {s} "
    return {s[i : i + 3] for i in range(len(s) - 2)}


def similarity(a: str, b: str) -> float:
    x, y = core(a), core(b)
    if x == y:
        return 1.0
    gx, gy = _grams(" ".join(x)), _grams(" ".join(y))
    dice = 2 * len(gx & gy) / (len(gx) + len(gy))
    left, hit = list(y), 0
    for t in x:
        m = next(
            (
                u
                for u in left
                if t == u
                or (len(t) >= 5 and edit1(t, u))
                or (len(t) >= 5 and len(u) >= 5 and (t.startswith(u) or u.startswith(t)))
            ),
            None,
        )
        if m is not None:
            left.remove(m)
            hit += 1
    return max(dice, 2 * hit / (len(x) + len(y)))


SOFT = {
    "fc",
    "rfc",
    "cc",
    "bc",
    "hc",
    "ac",
    "cup",
    "league",
    "marathon",
    "trophy",
    "open",
}  # part of one club's or race's own name


def conflict(a: str, b: str, kind: str = "org", shared: bool = False) -> bool:
    """The names differ in a word that tells two real things apart: a year, 'Women', 'Academy' ..."""
    x, y = set(core(a)), set(core(b))
    if {t for t in x if t.isdigit()} != {t for t in y if t.isdigit()}:
        return True
    diff = x ^ y
    soft = SOFT if kind == "org" and shared else set()
    return any(t in DISCRIMINATORS - soft and not any(edit1(t, u) for u in diff - {t} if len(t) >= 5) for t in diff)


def is_acronym(short: str, long: str) -> bool:
    s = re.sub(r"[^A-Za-z]", "", short)
    c = core(long)
    return 2 <= len(s) <= 6 and s.isupper() and len(c) >= 2 and s.lower() == "".join(t[0] for t in c)


def _duplicates(reg: Registry) -> None:
    for kind in ("org", "deal", "person"):
        es = sorted((e for e in reg.entities.values() if e.kind == kind), key=lambda e: e.id)
        for i, j in _pairs_of(es):
            a, b = es[i], es[j]
            why, score = _same_thing(reg, a, b)
            if not why:
                continue
            keep, other = (
                (a, b) if (len(a.pages), len(a.origins), -len(a.name)) >= (len(b.pages), len(b.origins), -len(b.name)) else (b, a)
            )
            reg.duplicates.append((keep.id, other.id, round(score, 2), why))
            ra, rb = reg.rep(keep.id), reg.rep(other.id)
            if ra != rb:
                reg.group[rb] = ra


BLOCK = 120  # a mark that more names than this share says nothing


def _pairs_of(es: list[Entity]) -> list[tuple[int, int]]:
    """Pairs that can be the same thing at all: they share an identifier, a domain, a contact, a client or a word (up to a
    letter). Every pair of a small workspace would be found; thousands of names stay possible."""
    blocks: dict[str, list[int]] = defaultdict(list)
    for i, e in enumerate(es):
        c = core(e.name)
        joined = "".join(c)
        keys = (
            {f"i:{x}" for x in e.ids}
            | {f"d:{x}" for x in e.domains}
            | {f"c:{x}" for x in e.contacts}
            | {f"j:{joined}", f"j:{joined[:5]}", f"j:{joined[-5:]}"}
        )
        if e.parent:
            keys.add(f"p:{e.parent}")
        for t in c:
            keys.add(f"t:{t}")
            if len(t) >= 5:
                keys |= {f"t:{t[:k]}{t[k + 1 :]}" for k in range(min(len(t), 24))}
        if len(es) <= 60:
            keys.add("all")
        for k in keys:
            blocks[k].append(i)
    return sorted({p for x in blocks.values() if len(x) <= BLOCK for p in combinations(x, 2)})


def _same_thing(reg: Registry, a: Entity, b: Entity) -> tuple[str, float]:
    s = similarity(a.name, b.name)
    if a.kind == "person":
        ca, cb = core(a.name), core(b.name)
        if a.staff != b.staff or (a.org and b.org and a.org != b.org) or len(ca) < 2 or len(cb) < 2:
            return "", s
        if ca[-1] == cb[-1] and (len(ca[0]) == 1 or len(cb[0]) == 1) and ca[0][0] == cb[0][0]:
            return f"“{a.name}” and “{b.name}” are the same surname with an initial", 0.9
        if len(ca) == len(cb) and all(_like(x, y) for x, y in zip(ca, cb, strict=True)):
            return f"the names differ by one letter: “{a.name}”, “{b.name}”", s
        return "", s
    ids, domains, contacts = a.ids & b.ids, a.domains & b.domains, a.contacts & b.contacts
    acro = is_acronym(a.name, b.name) or is_acronym(b.name, a.name)
    if a.ids and b.ids and not ids:
        return "", s
    if conflict(a.name, b.name, a.kind, bool(domains)):
        return ("", s) if not ids else (f"both carry the identifier {sorted(ids)[0]}", max(s, 0.8))
    if a.kind == "deal" and a.parent and b.parent and reg.rep(a.parent) != reg.rep(b.parent):
        return "", s
    if a.domains and b.domains and not domains and s < 0.95:
        return "", s
    if ids:
        return f"both carry the identifier {sorted(ids)[0]}", max(s, 0.9)
    x, y = core(a.name), core(b.name)
    typo = (bool(x) and "".join(x) == "".join(y)) or (len(x) == len(y) and all(_like(p, q) for p, q in zip(x, y, strict=True)))
    if typo or (s >= 0.9 and len(x) >= 2):
        return f"the names match but for spelling or legal form: “{a.name}”, “{b.name}”", s
    if a.kind == "org" and domains and (s >= 0.4 or acro):
        return f"similar names and the same web domain {sorted(domains)[0]}", max(s, 0.7)
    if a.kind == "org" and contacts and (s >= 0.5 or acro):
        who = reg.entities.get(sorted(contacts)[0])
        return f"similar names and the same contact, {who.name if who else sorted(contacts)[0][7:].title()}", max(s, 0.7)
    if a.kind == "deal" and a.parent and b.parent and s >= 0.72 and set(x) != set(y):
        extra = (set(x) ^ set(y)) - GENERIC - {t for p in (a.parent, b.parent) for t in core(reg.entities[p].name)}
        if not any(not any(t != u and (edit1(t, u) or t.startswith(u) or u.startswith(t)) for u in extra) for t in extra):
            return f"the same client and nearly the same title: “{a.name}”, “{b.name}”", s
    return "", s


# ── what a whole document is about ─────────────────────────────────────────────────────────────


def _subject(reg: Registry, d: Doc) -> str | None:
    if d.path in reg.page_entity:
        return reg.page_entity[d.path]
    if d.path in reg.doc_entity:
        return reg.doc_entity[d.path]
    for k in ("deal", "project", "client", "account", "entity", "about", "regarding", "contract"):
        if d.meta.get(k) and (r := _best(reg, reg.mentions(d.meta[k]))):
            return r
    if (r := _best(reg, reg.mentions(d.title))) is not None:
        return r
    if d.kind in ("crm", "sheet"):
        return None
    if d.kind in ("contract", "amendment", "note") and (r := _best(reg, reg.mentions(d.raw[:500].replace("\n", " ")))):
        return r
    for _, addr in d.people:
        dm = addr.split("@")[1]
        if dm != reg.domain:
            for e in sorted(reg.entities.values(), key=lambda e: e.id):
                if e.kind == "org" and dm in e.domains:
                    return e.id
    return None


def _best(reg: Registry, refs: list[Ref]) -> str | None:
    for kind in ("deal", "org"):
        got = {reg.rep(r.ids[0]) for r in refs if r.kind == kind and len({reg.rep(i) for i in r.ids}) == 1}
        if len(got) == 1:
            return got.pop()
        if kind == "deal" and got:
            return None if len(got) > 1 else got.pop()
    many = [r for r in refs if r.kind == "deal"]
    if many:  # "docuseries" names one deal per client: let the client in the same line decide
        orgs = {reg.rep(i) for r in refs if r.kind == "org" for i in r.ids}
        fit = {reg.rep(i) for r in many for i in r.ids if (p := reg.entities[i].parent) and reg.rep(p) in orgs}
        if len(fit) == 1:
            return fit.pop()
    return None
