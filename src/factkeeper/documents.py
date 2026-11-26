# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Read pages and sources into statements that remember where they came from.

Pages: Markdown with front matter, Google Docs exported as HTML, Sheets exported as CSV.
Sources: contracts and notes (.md, .txt, .html), e-mails (.eml, with quoted replies kept apart by date),
CRM exports (.csv). Every statement maps each of its characters back to the raw file, so a quote can be
shown with its line and a correction can change exactly the characters it is about.
"""

from __future__ import annotations

import bisect
import email
import email.errors
import email.header
import email.policy
import email.utils
import hashlib
import html
import re
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from factkeeper import marking, values
from factkeeper.lexicon import SKIP_LABELS, label_attr

MAX_BYTES = 2_000_000
MAX_STATEMENT = 1_000
MAX_HEADER = 32_000  # bytes of one header of a mail
MAX_BROKEN = 400  # HTML tags that never close
LEVELS = ("public", "internal", "confidential")
PAGE_SUFFIXES = {".md", ".markdown", ".html", ".htm", ".csv"}
SOURCE_SUFFIXES = {".md", ".markdown", ".txt", ".html", ".htm", ".csv", ".eml"}


@dataclass(slots=True)
class Piece:
    """Text with, for each character, its offset in the raw file."""

    text: str
    pos: tuple[int, ...]

    def slice(self, a: int, b: int) -> Piece:
        return Piece(self.text[a:b], self.pos[a:b])

    def strip(self) -> Piece:
        a = len(self.text) - len(self.text.lstrip())
        b = len(self.text.rstrip())
        return self.slice(a, max(a, b))

    def raw_span(self, a: int, b: int) -> tuple[int, int]:
        return (self.pos[a], self.pos[b - 1] + 1) if 0 <= a < b <= len(self.pos) else (0, 0)


@dataclass(slots=True)
class Statement:
    piece: Piece
    line: int
    label: str = ""  # a field name, a table header, the left side of "Owner: ..."
    key: str = ""  # what the table row is about
    headings: tuple[str, ...] = ()
    when: date | None = None  # a quoted e-mail has its own date
    author: str = ""
    quoted: bool = False
    block: int = 0  # sentences of one paragraph or list item share a block
    parent: int = -1  # the list item this one is nested under
    front: bool = False  # from the front matter
    row: int = -1  # sentences of one table row share a row
    heading: bool = False

    @property
    def text(self) -> str:
        return self.piece.text


@dataclass(slots=True)
class Link:
    target: str
    text: str
    line: int


@dataclass(slots=True)
class Doc:
    path: str
    role: str  # page | source
    kind: str  # page, sheet, contract, amendment, email, crm, meeting, note
    raw: str
    title: str = ""
    when: date | None = None
    named_when: bool = False  # the date is only in the name of the file
    access: str = "internal"
    meta: dict[str, str] = field(default_factory=dict)
    statements: list[Statement] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    people: list[tuple[str, str]] = field(default_factory=list)  # (name, address) of an e-mail's parties
    reply: bool = False
    notes: list[str] = field(default_factory=list)  # what was not read, and why
    marked: str = ""  # the words that make it confidential
    unsure: str = ""  # words that may be a marking and are not understood: confidential until a person says otherwise
    ids: tuple[str, ...] = ()  # of an e-mail: its own id, then those it answers
    _lines: list[int] = field(default_factory=list)
    _rows: list[str] = field(default_factory=list)

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.raw.encode("utf-8", "surrogatepass")).hexdigest()

    def line_of(self, offset: int) -> int:
        if not self._lines:
            self._lines = [0, *(i + 1 for i, c in enumerate(self.raw) if c == "\n")]
        return bisect.bisect_right(self._lines, offset)

    def line_text(self, line: int) -> str:
        if not self._rows:
            self._rows = self.raw.split(chr(10))
        return self._rows[line - 1].rstrip(chr(13)) if 1 <= line <= len(self._rows) else ""

    def list_meta(self, key: str) -> list[str]:
        raw = self.meta.get(key, "").strip()
        if raw.startswith("[") and raw.endswith("]"):
            raw = raw[1:-1]
        return [x.strip().strip("\"'") for x in raw.split(",") if x.strip().strip("\"'")]


class Unreadable(ValueError):
    """A file that cannot be read as a document: binary, too large, or of an unknown type."""


# ── sentences ──────────────────────────────────────────────────────────────────────────────────

_ABBR = re.compile(
    r"(?:\b(?:mr|mrs|ms|dr|no|nr|vs|approx|incl|excl|ca|ltd|inc|co|corp|st|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|e\.g|i\.e|etc|"
    r"p\.a|p\.m|a\.m|art|sec|cl|ref|tel|max|min|est|dept|fig|resp|prof|jr|sr|eps|mo|yr|acct|amt|dir|mgr)|\b[A-Z])$",
    re.I,
)
_END = re.compile(r"[.!?]+[\"'”’)]*\s+(?=[\"“‘(]?[A-Z0-9€$£*])|\s+[·|]\s+|\s//\s|\t+")


def sentences(p: Piece) -> list[Piece]:
    out, start = [], 0
    for m in _END.finditer(p.text):
        if p.text[m.start()] == "." and _ABBR.search(p.text[start : m.start()][-12:]):
            tail = p.text[start : m.start()][-12:]
            if not re.search(r"\b(?:ltd|inc|co|corp|p\.a|p\.m|etc|yr|mo)$", tail, re.I) or not re.match(
                r"[A-Z][a-z]+\s+[a-z]", p.text[m.end() :]
            ):
                continue
        s = p.slice(start, m.start() + (1 if p.text[m.start()] in ".!?" else 0)).strip()
        if s.text:
            out.append(s)
        start = m.end()
    tail_piece = p.slice(start, len(p.text)).strip()
    if tail_piece.text:
        out.append(tail_piece)
    return [c for s in out for c in _chunks(s)]


def _chunks(p: Piece) -> list[Piece]:
    """No statement is longer than MAX_STATEMENT: patterns stay linear on hostile input."""
    if len(p.text) <= MAX_STATEMENT:
        return [p]
    return [p.slice(i, i + MAX_STATEMENT) for i in range(0, len(p.text), MAX_STATEMENT)]


# ── Markdown ───────────────────────────────────────────────────────────────────────────────────

_INLINE = re.compile(
    r"!\[[^\]\n]{0,200}\]\([^)\n]{0,400}\)"  # images: dropped
    r"|\[\[(?P<wt>[^\]|\n]{1,120})(?:\|(?P<wa>[^\]\n]{1,120}))?\]\]"
    r"|\[(?P<lt>[^\]\n]{1,200})\]\((?P<lu>[^)\s\n]{1,500})[^)\n]{0,200}\)"
    r"|<(?P<au>https?://[^>\s]{1,400})>"
    r"|(?P<em>\*\*\*|\*\*|\*|__|~~|`)|(?P<esc>\\[\\`*_{}\[\]()#+.!|~-])"
    r"|<!--(?:[^-]|-(?!->)){0,2000}-->|<br\s*/?>",
    re.I,
)


def inline(raw: str, start: int, end: int, links: list[Link], line: int) -> Piece:
    """Drop inline markup, remember links, map what is left to raw offsets."""
    text: list[str] = []
    pos: list[int] = []

    def put(a: int, b: int) -> None:
        for i in range(a, b):
            text.append(" " if raw[i] in "\n\r\t  " else raw[i])
            pos.append(i)

    at = start
    for m in _INLINE.finditer(raw, start, end):
        put(at, m.start())
        if m.group("wt"):
            links.append(Link(m.group("wt").strip(), (m.group("wa") or m.group("wt")).strip(), line))
            g = "wa" if m.group("wa") else "wt"
            put(m.start(g), m.end(g))
        elif m.group("lt"):
            links.append(Link(m.group("lu"), m.group("lt"), line))
            put(m.start("lt"), m.end("lt"))
        elif m.group("esc"):
            put(m.start() + 1, m.end())
        elif (
            m.group("em")
            and m.group("em") in ("*", "__")
            and raw[m.end() : m.end() + 1] == " "
            and raw[m.start() - 1 : m.start()] in (" ", "")
        ):
            put(m.start(), m.end())  # a lone asterisk between spaces is a character
        elif m.group(0).lower().startswith("<br"):
            text.append(" ")
            pos.append(m.start())
        at = m.end()
    put(at, end)
    return Piece("".join(text), tuple(pos))


_FM_KEY = re.compile(r"^([A-Za-z][\w .&/-]{0,40}?)\s*:\s*(.*)$")


def front_matter(raw: str) -> tuple[list[tuple[str, int, int]], int]:
    """[(key, value start, value end)], offset of the body. Plain ``key: value`` lines and ``- item`` lists only:
    no YAML engine, so no anchors, tags or objects can be smuggled in."""
    if not re.match(r"---[ \t]*\r?\n", raw):
        return [], 0
    at = raw.index("\n") + 1
    out: list[tuple[str, int, int]] = []
    key = ""
    while at < len(raw):
        nl = raw.find("\n", at)
        nl = len(raw) if nl < 0 else nl
        line = raw[at:nl].rstrip("\r")
        if line.strip() in ("---", "..."):
            return out, min(nl + 1, len(raw))
        if m := _FM_KEY.match(line):
            key = m.group(1).strip().lower()
            a, b = at + m.start(2), at + m.end(2)
            while b > a and raw[b - 1] in " \t":
                b -= 1
            if b - a >= 2 and raw[a] == raw[b - 1] and raw[a] in "\"'":
                a, b = a + 1, b - 1
            out.append((key, a, b))
        elif key and (m2 := re.match(r"\s*-\s+(.*)$", line)):
            out.append((key, at + m2.start(1), at + len(line)))
        at = nl + 1
    return [], 0  # never closed: not front matter


_HEAD = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^(\s*)(?:[-*+•–]|\d{1,3}[.)]|\[[ xX]\])\s+(?:\[[ xX]\]\s+)?")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _cells(line: str) -> list[tuple[int, int]]:
    """Cell spans of a Markdown table row (escaped pipes stay inside a cell)."""
    s, e = 0, len(line)
    while s < e and line[s] in " \t":
        s += 1
    if s < e and line[s] == "|":
        s += 1
    end = len(line.rstrip())
    if end > s and line[end - 1] == "|" and line[end - 2 : end - 1] != "\\":
        end -= 1
    out, a = [], s
    for i in range(s, end):
        if line[i] == "|" and line[i - 1 : i] != "\\":
            out.append((a, i))
            a = i + 1
    out.append((a, end))
    return out


class _Builder:
    """Collects statements in document order, with the heading chain and block numbers."""

    def __init__(self, doc: Doc) -> None:
        self.doc = doc
        self.block = self.rows = 0
        self.heads: list[tuple[int, str]] = []
        self.stack: list[tuple[int, int]] = []  # (indent, block) of open list items

    def chain(self) -> tuple[str, ...]:
        return tuple(t for _, t in self.heads)

    def heading(self, level: int, p: Piece) -> None:
        self.heads = [h for h in self.heads if h[0] < level]
        self.heads.append((level, p.text))
        self.stack = []
        if not self.doc.title:
            self.doc.title = p.text
        self.block += 1
        self.add(p, heading=True)

    def add(
        self,
        p: Piece,
        *,
        label: str = "",
        key: str = "",
        parent: int = -1,
        row: int = -1,
        front: bool = False,
        heading: bool = False,
    ) -> None:
        p = p.strip()
        if not p.text:
            return
        parts = [p] if label or heading else sentences(p)
        chain = self.chain()[:-1] if heading else self.chain()
        for part in parts:
            for c in _chunks(part):
                self.doc.statements.append(
                    Statement(
                        c,
                        self.doc.line_of(c.pos[0]),
                        label,
                        key,
                        chain,
                        block=self.block,
                        parent=parent,
                        front=front,
                        row=row,
                        heading=heading,
                    )
                )

    def table(self, rows: list[list[Piece]]) -> None:
        """A table with a header row, or a two-column list of fields."""
        untitled = bool(rows) and not any(c.text.strip() for c in rows[0])  # an empty header row above a list of fields
        rows = [r for r in rows if any(c.text.strip() for c in r)]
        if not rows:
            return
        width = max(len(r) for r in rows)
        head = [c.text.strip() for c in rows[0]]
        if width == 2 and (untitled or _looks_like_fields(rows)):
            for r in rows:
                self.block += 1
                self.rows += 1
                if len(r) == 2:
                    self.add(r[1], label=r[0].text.strip(), row=self.rows)
            return
        j = _label_column(rows)
        if j is not None:  # "A3 | Base fee | EUR 112.000": the second column names the facts
            for r in rows[1:]:
                self.block += 1
                self.rows += 1
                for c in r[j + 1 :]:
                    self.add(c, label=r[j].text.strip(), row=self.rows)
            return
        for r in rows[1:]:
            self.block += 1
            self.rows += 1
            key = next((c.text.strip() for c in r if c.text.strip()), "")
            for i, c in enumerate(r):
                if c.text.strip():
                    self.add(c, label=head[i] if i < len(head) and head[i] else f"column {i + 1}", key=key, row=self.rows)


def _label_column(rows: list[list[Piece]]) -> int | None:
    if len(rows) < 3 or sum(bool(label_attr(c.text.strip())) for c in rows[0]) > 1:
        return None
    for j in range(len(rows[0]) - 1):
        if not re.fullmatch(
            r"(?:subject|item|topic|term|point|clause|field|what|description|heading|matter|position|)s?",
            rows[0][j].text.strip(),
            re.I,
        ):
            continue
        cells = [r[j].text.strip() for r in rows[1:] if len(r) > j + 1]
        hits = sum(bool(label_attr(x)) and len(x.split()) <= 6 and not any(ch.isdigit() for ch in x) for x in cells)
        if hits >= 3 and hits * 5 >= len(cells) * 2:
            return j
    return None


def _looks_like_fields(rows: list[list[Piece]]) -> bool:
    """Two columns whose left side names facts ('Owner', 'Fee', 'Notice'): a list of fields, not a table of records."""
    left = [r[0].text.strip() for r in rows if r and r[0].text.strip()]
    if len(left) > 1 and re.fullmatch(r"field|item|attribute|key|property|what|detail|fact|topic|point", left[0], re.I):
        left = left[1:]
    if len(left) == 1:
        return len(left[0].split()) <= 4 and bool(label_attr(left[0]))
    hits = sum(len(x.split()) <= 6 and bool(label_attr(x) or SKIP_LABELS.match(x)) for x in left)
    nameless = not rows[0][0].text.strip()  # a table whose left column has no title is a list of fields
    return hits >= 2 and hits * (4 if nameless else 2) >= len(left) and len({x.lower() for x in left}) == len(left)


def read_markdown(doc: Doc) -> None:
    raw, b = doc.raw, _Builder(doc)
    fields, at = front_matter(raw)
    for key, a, z in fields:
        doc.meta[key] = f"{doc.meta[key]}, {raw[a:z]}" if key in doc.meta else raw[a:z]
        if z > a:
            b.block += 1
            doc.statements.append(Statement(Piece(raw[a:z], tuple(range(a, z))), doc.line_of(a), key, block=b.block, front=True))
    doc.title = doc.meta.get("title") or doc.meta.get("name") or ""
    para: list[tuple[int, int]] = []
    parent = -1
    in_code = False

    def flush() -> None:
        nonlocal para
        if para:
            b.block += 1 if parent < 0 or not b.stack else 0
            s, e = para[0][0], para[-1][1]
            b.add(inline(raw, s, e, doc.links, doc.line_of(s)), parent=parent)
            para = []

    lines: list[tuple[int, int]] = []
    while at < len(raw):
        nl = raw.find("\n", at)
        nl = len(raw) if nl < 0 else nl
        lines.append((at, nl - 1 if nl > at and raw[nl - 1] == "\r" else nl))
        at = nl + 1
    i = 0
    while i < len(lines):
        s, e = lines[i]
        line = raw[s:e]
        if re.match(r"\s*(?:```|~~~)", line):
            flush()
            in_code = not in_code
        elif in_code:
            pass
        elif not line.strip() or re.fullmatch(r"\s*(?:[-*_=]\s*){3,}", line):
            flush()
            parent = -1 if not line.startswith(" ") else parent
        elif m := _HEAD.match(line):
            flush()
            parent = -1
            b.heading(len(m.group(1)), inline(raw, s + m.start(2), s + m.end(2), doc.links, doc.line_of(s)))
        elif "|" in line and i + 1 < len(lines) and _TABLE_SEP.match(raw[lines[i + 1][0] : lines[i + 1][1]]):
            flush()
            rows = []
            j = i
            while j < len(lines) and "|" in raw[lines[j][0] : lines[j][1]]:
                if j != i + 1:
                    ls, le = lines[j]
                    rows.append([inline(raw, ls + a, ls + z, doc.links, doc.line_of(ls)).strip() for a, z in _cells(raw[ls:le])])
                j += 1
            b.table(rows)
            i = j
            continue
        elif m := _ITEM.match(line):
            flush()
            indent = len(m.group(1).expandtabs(4))
            b.stack = [x for x in b.stack if x[0] < indent]
            parent = b.stack[-1][1] if b.stack else -1
            b.block += 1
            b.stack.append((indent, b.block))
            para = [(s + m.end(), e)]
            k = i + 1  # continuation lines of the same item
            while k < len(lines):
                cs, ce = lines[k]
                c = raw[cs:ce]
                if not c.strip() or _ITEM.match(c) or _HEAD.match(c) or not c.startswith((" ", "\t")) or "|" in c:
                    break
                para.append((cs, ce))
                k += 1
            ps, pe = para[0][0], para[-1][1]
            b.add(inline(raw, ps, pe, doc.links, doc.line_of(ps)), parent=parent)
            para = []
            i = k
            continue
        else:
            off = len(line) - len(line.lstrip("> \t"))
            if not para:
                parent = -1
                b.stack = []
                b.block += 1
            para.append((s + off, e))
            # a short line that looks like "Label: value" stands alone even without a blank line after it
            nxt = raw[lines[i + 1][0] : lines[i + 1][1]] if i + 1 < len(lines) else ""
            short = len(line) < 50 and bool(re.match(r"\s*[A-Z0-9*_]", nxt))
            if _KV_LINE.match(line) or _KV_LINE.match(nxt) or line.endswith("  ") or short:
                b.add(inline(raw, para[0][0], para[-1][1], doc.links, doc.line_of(para[0][0])))
                para = []
        i += 1
    flush()


_KV_LINE = re.compile(r"^\s*(?:>\s*)?\**[A-Za-z][\w /&.'’-]{1,38}\**\s*(?::|=|→)\**\s+\S")


# ── HTML (Google Docs export) ──────────────────────────────────────────────────────────────────

_BLOCK_TAGS = {
    "p",
    "div",
    "li",
    "tr",
    "table",
    "ul",
    "ol",
    "section",
    "article",
    "header",
    "footer",
    "body",
    "blockquote",
    "br",
    "hr",
}


class _HtmlReader(HTMLParser):
    def __init__(self, raw: str) -> None:
        super().__init__(convert_charrefs=False)
        self.raw = raw
        self.starts = [0, *(i + 1 for i, c in enumerate(raw) if c == "\n")]
        self.text: list[str] = []
        self.pos: list[int] = []
        self.blocks: list[tuple[str, Piece, int]] = []  # (tag, piece, table depth id)
        self.rows: list[list[Piece]] = []
        self.row: list[Piece] | None = None
        self.links: list[Link] = []
        self.href: tuple[str, int] | None = None
        self.skip = 0
        self.tag = "p"
        self.title = ""
        self.in_cell = False
        self.depth = 0
        self.tables: list[list[list[Piece]]] = []

    def _at(self) -> int:
        line, col = self.getpos()
        return self.starts[line - 1] + col

    def flush(self) -> None:
        p = Piece("".join(self.text), tuple(self.pos)).strip()
        self.text, self.pos = [], []
        if p.text:
            self.blocks.append((self.tag, p, 0))
        self.tag = "p"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "head", "noscript", "template"):
            if tag != "head":
                self.skip += 1
            return
        if self.skip:
            return
        if tag == "a":
            self.href = (dict(attrs).get("href") or "", len(self.text))
        elif tag == "table":
            if self.depth == 0:
                self.flush()
                self.rows = []
            self.depth += 1
        elif tag == "tr" and self.depth == 1:
            self.row = []
        elif tag in ("td", "th") and self.depth == 1:
            self.text, self.pos, self.in_cell = [], [], True
        elif self.in_cell:
            if tag in _BLOCK_TAGS and self.text:
                self.text.append(" ")
                self.pos.append(self._at())
        elif tag in _BLOCK_TAGS or re.fullmatch(r"h[1-6]|title", tag):
            self.flush()
            self.tag = tag

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "template"):
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag == "a" and self.href:
            url, a = self.href
            self.links.append(Link(_clean_url(url), "".join(self.text[a:]), 0))
            self.href = None
        elif tag in ("td", "th") and self.depth == 1 and self.row is not None:
            self.row.append(Piece("".join(self.text), tuple(self.pos)).strip())
            self.text, self.pos, self.in_cell = [], [], False
        elif tag == "tr" and self.depth == 1 and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif tag == "table":
            self.depth = max(0, self.depth - 1)
            if self.depth == 0:
                self.blocks.append(("table", Piece("", ()), len(self.tables)))
                self.tables.append(self.rows)
                self.rows = []
        elif not self.in_cell and (tag in _BLOCK_TAGS or re.fullmatch(r"h[1-6]|title", tag)):
            self.flush()

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        at = self._at()
        for i, c in enumerate(data):
            self.text.append(" " if c in "\n\r\t  " else c)
            self.pos.append(at + i)

    def handle_entityref(self, name: str) -> None:
        self._ref(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._ref(f"&#{name};")

    def _ref(self, src: str) -> None:
        if self.skip:
            return
        at = self._at()
        for c in html.unescape(src):
            self.text.append(" " if c in "\n\r\t  " else c)
            self.pos.append(at)


def _clean_url(url: str) -> str:
    """Google Docs wraps links: https://www.google.com/url?q=<target>&sa=..."""
    u = urlparse(url)
    if u.netloc.endswith("google.com") and u.path == "/url":
        return parse_qs(u.query).get("q", [url])[0]
    return url


def _sane_html(raw: str) -> None:
    """Tags that never close make the parser of the standard library slow beyond use."""
    if len(re.findall(r"<[a-zA-Z/!?][^<>]*(?=<|$)", raw)) > MAX_BROKEN:
        raise Unreadable("the HTML is broken: too many tags that never close")


def read_html(doc: Doc) -> None:
    _sane_html(doc.raw)
    r = _HtmlReader(doc.raw)
    r.feed(doc.raw)
    r.close()
    r.flush()
    b = _Builder(doc)
    for tag, p, table in r.blocks:
        if tag == "table":
            rows = r.tables[table]
            _meta_table(doc, rows)
            b.table(rows)
        elif tag == "title":
            doc.title = doc.title or p.text
        elif re.fullmatch(r"h[1-6]", tag):
            b.heading(int(tag[1]), p)
        else:
            b.block += 1
            if tag != "li":
                b.stack = []
            m = re.match(r"(type|access|updated|id|client|aliases|duplicate_of)\s*:\s*(.+)$", p.text, re.I)
            if m and not b.heads[1:]:
                doc.meta.setdefault(m.group(1).lower(), m.group(2).strip())
            b.add(p)
    for ln in r.links:
        doc.links.append(ln)
    doc.title = doc.meta.get("title") or doc.title


def _meta_table(doc: Doc, rows: list[list[Piece]]) -> None:
    for row in rows:
        if len(row) == 2 and re.fullmatch(r"(?:type|access|updated|id|client|aliases)", row[0].text.strip(), re.I):
            doc.meta.setdefault(row[0].text.strip().lower(), row[1].text.strip())


# ── CSV (Sheets export, CRM export) ────────────────────────────────────────────────────────────


def csv_rows(raw: str) -> list[list[Piece]]:
    """RFC 4180 cells with raw offsets. The delimiter is the most frequent of , ; tab in the first line."""
    start = 1 if raw.startswith("﻿") else 0
    first = raw[start : raw.find("\n", start) if "\n" in raw else len(raw)]
    delim = max(",;\t", key=first.count)
    rows: list[list[Piece]] = []
    row: list[Piece] = []
    text: list[str] = []
    pos: list[int] = []
    quoted, blank = False, True
    i = start

    def cell() -> None:
        nonlocal text, pos, blank
        row.append(Piece("".join(text), tuple(pos)))
        text, pos, blank = [], [], True

    while i < len(raw):
        c = raw[i]
        if quoted:
            if c == '"':
                if raw[i + 1 : i + 2] == '"':
                    text.append('"')
                    pos.append(i)
                    i += 1
                else:
                    quoted = False
            else:
                text.append(" " if c in "\n\r\t  " else c)
                pos.append(i)
        elif c == '"' and blank:
            text, pos, quoted, blank = [], [], True, False
        elif c == delim:
            cell()
        elif c == "\n":
            cell()
            rows.append(row)
            row = []
        elif c != "\r":
            text.append(" " if c in "\t  " else c)
            pos.append(i)
            blank = blank and not c.strip()
        i += 1
    if text or row:
        cell()
        rows.append(row)
    return rows


def read_csv(doc: Doc) -> None:
    rows = [r for r in csv_rows(doc.raw) if any(c.text.strip() for c in r)]
    # "# access: confidential" lines above the header carry the page's metadata
    while rows and rows[0][0].text.strip().startswith("#"):
        m = re.match(r"#\s*([\w ]+?)\s*[:=]\s*(.+)$", ",".join(c.text for c in rows[0]).strip().rstrip(","))
        if m:
            doc.meta[m.group(1).lower()] = m.group(2).strip()
        rows = rows[1:]
    doc.title = doc.meta.get("title") or Path(doc.path).stem.replace("-", " ").replace("_", " ")
    b = _Builder(doc)
    b.table([[c.strip() for c in r] for r in rows])


# ── e-mail ─────────────────────────────────────────────────────────────────────────────────────

_HEADERS = re.compile(
    rb"^(?:content-[a-z-]+|to|cc|bcc|from|sender|subject|references|in-reply-to|received|reply-to|mime-version|date)[ \t]*:[^\n]*(?:\n[ \t][^\n]*)*",
    re.I | re.M,
)
_ON_WROTE = re.compile(
    r"^(?:>\s*)*(?:On|Am|Il|Le)\s+(?P<d>.{6,90}?),?\s+(?P<who>[^,<>\n]{2,60}?)\s*(?:<[^>\n]{3,80}>\s*)?(?:wrote|schrieb|ha scritto|a écrit)\s*:\s*$",
    re.I,
)
_FWD = re.compile(r"^(?:>\s*)*[-_]{2,}\s*(?:original message|forwarded message|ursprüngliche nachricht)\s*[-_]*\s*$", re.I)
_HDR = re.compile(r"^(?:>\s*)*\**(From|Sent|Date|To|Cc|Subject)\**\s*:\s*(.+)$", re.I)
_SIG = re.compile(
    r"^(?:--\s*|(?:best|kind|warm|many)?\s*(?:regards|wishes|thanks)[,!.]?|best[,!]?|cheers[,!]?|thanks(?: again| a lot)?[,!.]?|thx[,!]?|"
    r"br[,.]?|ciao[,!]?|all (?:the )?best[,!]?|yours(?: sincerely)?[,]?|speak soon[,!.]?|talk soon[,!.]?|sent from my .{2,30}|rgds[,.]?)\s*$",
    re.I,
)
_GREET = re.compile(
    r"^(?:hi|hello|hey|dear|good (?:morning|afternoon)|morning|ciao|team|all|folks)\b[^.:;€\d]{0,40}[,!:]?\s*$", re.I
)


def _text_body(msg: email.message.EmailMessage, notes: list[str]) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        body = part.get_content()
    except (LookupError, ValueError, UnicodeError, AssertionError):
        payload = part.get_payload(decode=True)
        body = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""
        notes.append("the body's declared encoding could not be used")
    if not isinstance(body, str):
        return ""
    if part.get_content_type() == "text/html":
        _sane_html(body)
        r = _HtmlReader(body)
        r.feed(body)
        r.close()
        r.flush()
        lines = []
        for tag, p, table in r.blocks:
            if tag == "table":
                lines += [" | ".join(c.text for c in row) for row in r.tables[table]]
            elif tag != "title":
                lines.append(("- " if tag == "li" else "") + p.text)
        return "\n\n".join(lines)
    return body.replace("\r\n", "\n")


def _headers(msg: email.message.Message) -> list[tuple[str, str]]:
    """Every header as it stands in the file, whole: the library may refuse to decode a malformed one."""
    out = []
    for name, value in msg.raw_items():
        try:
            out.append((str(name), str(email.header.make_header(email.header.decode_header(str(value))))))
        except (ValueError, LookupError, TypeError, AssertionError, email.errors.MessageError):
            out.append((str(name), str(value)))
    return out


MAX_PARTS = 200


def _mark_mail(mark: marking.Marking, msg: email.message.EmailMessage, notes: list[str]) -> None:
    """Every header of every part and every text part counts, not only the part that is read: a banner can stand in the
    HTML alternative, in its title, a meta field or the text of an image."""
    parts = 0
    for part in msg.walk():
        parts += 1
        if parts > MAX_PARTS:
            mark.doubt(f"more than {MAX_PARTS} parts: not all of them were looked at")
            return
        pairs = _headers(part)
        for name, value in pairs:
            if name.lower() == "subject":
                marking.subject(mark, re.sub(r"\s+", " ", value))
        marking.headers(mark, pairs)
        marking.any_header(mark, pairs)
        if part.get_content_maintype() != "text":
            continue
        try:
            body = part.get_content()
        except (LookupError, ValueError, UnicodeError, AssertionError, KeyError):
            payload = part.get_payload(decode=True)
            body = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""
        if not isinstance(body, str):
            continue
        if part.get_content_subtype() in ("html", "xhtml+xml"):
            rows, meta = marking.html_rows(body)
            marking.fields(mark, meta)
            marking.lines(mark, rows, False)
        else:
            marking.lines(mark, body.replace("\r\n", "\n").split("\n"), False)


def read_eml(doc: Doc, data: bytes) -> marking.Marking:
    msg = email.message_from_bytes(data, policy=email.policy.default)
    assert isinstance(msg, email.message.EmailMessage)

    def header(name: str) -> str:
        try:
            return re.sub(r"\s+", " ", str(msg.get(name, "") or ""))[:500]
        except (ValueError, IndexError, AttributeError, TypeError):  # malformed headers make the parser raise
            return ""

    subject, sender = header("Subject"), header("From")
    body = _text_body(msg, doc.notes)
    try:
        for part in msg.iter_attachments():
            doc.notes.append(f"attachment not read: {str(part.get_filename() or 'unnamed')[:80]}")
    except (TypeError, AttributeError, KeyError, ValueError):
        pass
    doc.title = re.sub(r"^(?:\s*(?:re|fwd?|aw|wg)\s*:\s*)+", "", subject, flags=re.I).strip()
    doc.reply = bool(re.match(r"\s*(?:re|aw)\s*:", subject, re.I))
    doc.when = _mail_date(header("Date"))
    for name, addr in email.utils.getaddresses([sender, header("To"), header("Cc")]):
        if addr and "@" in addr:
            doc.people.append((name.strip().strip('"'), addr.lower()))
    who = doc.people[0][0] if doc.people else ""
    mark = marking.Marking()
    _mark_mail(mark, msg, doc.notes)
    doc.ids = tuple(
        dict.fromkeys(re.findall(r"<[^<>\s]{3,200}>", " ".join(header(h) for h in ("Message-ID", "In-Reply-To", "References"))))
    )
    if not header("Message-ID"):
        doc.ids = ("", *doc.ids)
    # what is analysed is the readable text: the headers a person sees, then the body
    doc.raw = f"From: {sender}\nTo: {header('To')}\nDate: {header('Date')}\nSubject: {subject}\n\n{body}"
    at = len(doc.raw) - len(body)
    _mail_body(doc, at, who)
    return mark


def _mail_date(s: str) -> date | None:
    try:
        return email.utils.parsedate_to_datetime(s).date()
    except (ValueError, TypeError, IndexError, OverflowError):
        pass
    found = values.find_dates(s, date(2026, 1, 1))
    v = found[0].value if found else None
    return v.lo if isinstance(v, values.DateRange) and v.lo == v.hi else None


def _mail_body(doc: Doc, at: int, who: str) -> None:
    raw, b = doc.raw, _Builder(doc)
    b.heads = [(1, doc.title)] if doc.title else []
    when, author, quoted, sig = doc.when, who, False, False
    para: list[tuple[int, int]] = []
    rows: list[list[Piece]] = []
    prev_blank = True

    def flush() -> None:
        nonlocal para, rows
        before = len(doc.statements)
        if rows:
            b.table(rows)
            rows = []
        if para:
            b.block += 1
            b.add(_unquote(raw, para))
            para = []
        for st in doc.statements[before:]:
            st.when, st.author, st.quoted = when, author, quoted

    lines = []
    while at <= len(raw):
        nl = raw.find("\n", at)
        nl = len(raw) if nl < 0 else nl
        lines.append((at, nl))
        at = nl + 1
    i = 0
    while i < len(lines):
        s, e = lines[i]
        line = raw[s:e]
        bare = re.sub(r"^(?:>\s?)+", "", line)
        joined = line + " " + (raw[lines[i + 1][0] : lines[i + 1][1]] if i + 1 < len(lines) else "")
        m = _ON_WROTE.match(line) or (_ON_WROTE.match(joined) if re.match(r"^(?:>\s*)*On\s", line) else None)
        if m:
            flush()
            if not _ON_WROTE.match(line):
                i += 1
            when, author, quoted, sig = _mail_date(m.group("d")) or when, m.group("who").strip(), True, False
        elif _FWD.match(line) or (
            _HDR.match(line) and re.match(r"^(?:>\s*)*\**From", line, re.I) and prev_blank and quoted_header(raw, lines, i)
        ):
            flush()
            j = i + (1 if _FWD.match(line) else 0)
            while j < len(lines) and not raw[lines[j][0] : lines[j][1]].strip("> \t"):
                j += 1
            while j < len(lines) and (h := _HDR.match(raw[lines[j][0] : lines[j][1]])):
                if h.group(1).lower() in ("sent", "date"):
                    when = _mail_date(h.group(2)) or when
                elif h.group(1).lower() == "from":
                    author = re.sub(r"<.*?>", "", h.group(2)).strip().strip('"')
                j += 1
            quoted, sig = True, False
            i = j
            prev_blank = True
            continue
        elif not bare.strip():
            flush()
            if sig and quoted:
                sig = False
        elif _SIG.match(bare.strip()) and len(bare.strip()) < 40:
            flush()
            sig = True
        elif not sig:
            off = len(line) - len(bare)
            if _ITEM.match(bare):
                flush()
                im = _ITEM.match(bare)
                assert im is not None
                para = [(s + off + im.end(), e)]
            elif bare.count("|") >= 2:
                if para:
                    flush()
                if not _TABLE_SEP.match(bare):
                    rows.append(
                        [inline(raw, s + off + a, s + off + z, doc.links, doc.line_of(s)).strip() for a, z in _cells(bare)]
                    )
            elif _GREET.match(bare.strip()):
                flush()
            else:
                if rows:
                    flush()
                para.append((s + off, e))
                if _KV_LINE.match(bare):
                    flush()
        prev_blank = not bare.strip()
        i += 1
    flush()


def quoted_header(raw: str, lines: list[tuple[int, int]], i: int) -> bool:
    """'From: ...' starts a quoted message when a Sent/Date/To line follows within three lines."""
    nxt = " ".join(raw[a:b] for a, b in lines[i + 1 : i + 4])
    return bool(re.search(r"(?:^|\s)\**(?:Sent|Date|To)\**\s*:", nxt))


def _unquote(raw: str, para: list[tuple[int, int]]) -> Piece:
    text: list[str] = []
    pos: list[int] = []
    for s, e in para:
        if text:
            text.append(" ")
            pos.append(s)
        p = inline(raw, s, e, [], 0)
        text.append(p.text)
        pos.extend(p.pos)
    return Piece("".join(text), tuple(pos))


# ── loading ────────────────────────────────────────────────────────────────────────────────────

_FOLDER_KIND = [
    (re.compile(r"(?:^|/)(?:contracts?|agreements?|legal|amendments?)/"), "contract"),
    (re.compile(r"(?:^|/)(?:e-?mails?|mail|inbox|gmail)/"), "email"),
    (re.compile(r"(?:^|/)(?:crm|hubspot|pipedrive|salesforce)/"), "crm"),
    (re.compile(r"(?:^|/)(?:meetings?|minutes|notes|calls)/"), "meeting"),
]


_PAPER = re.compile(
    r"\b(?:agreement|contract|statement of work|order confirmation|purchase order|insertion order|engagement letter|confirmation of (?:order|engagement))\b",
    re.I,
)


def source_kind(path: str, text: str) -> str:
    head = text[:1500]
    if path.endswith(".eml"):
        return "email"
    if path.endswith(".csv"):
        return "crm"
    if re.search(r"\b(?:amendment|addendum|side letter|variation)\b", path + "\n" + head[:300], re.I):
        return "amendment"
    for rx, kind in _FOLDER_KIND:
        if rx.search(path.lower()):
            return kind
    if re.search(r"\b(?:agreement|contract)\b", head, re.I) and re.search(r"\bbetween\b", head, re.I):
        return "contract"
    top = [x.strip(" #*_") for x in text.split("\n") if x.strip()][:2]
    if any(
        len(x) <= 70 and _PAPER.search(x) and not re.search(r"[.?:]$|\b(?:draft|notes?|call|review|re)\b", x, re.I) for x in top
    ):
        return "contract"
    return "meeting" if re.search(r"\b(?:minutes|meeting|call notes|attendees|stand-?up|sync)\b", path + head, re.I) else "note"


_WHEN_KEYS = ("updated", "last updated", "last reviewed", "date", "meeting date", "modified", "exported", "as of")


def _doc_date(doc: Doc) -> date | None:
    ref = date(2026, 1, 1)
    for k in _WHEN_KEYS:
        if doc.meta.get(k):
            got = values.find_dates(doc.meta[k], ref)
            if got and isinstance(got[0].value, values.DateRange):
                return got[0].value.lo
    stem = Path(doc.path).stem
    if m := re.search(r"(20\d{2})[-_.]?([01]\d)[-_.]?([0-3]\d)", stem):
        try:
            doc.when = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            doc.named_when = True
            return doc.when
        except ValueError:
            pass
    if doc.role == "page":
        m2 = re.search(
            r"(?:last (?:updated|reviewed|edited)|updated(?: on)?|reviewed(?: on)?)\s*:?\s*(.{6,24})", doc.raw[:4000], re.I
        )
        found = values.find_dates(m2.group(1), ref) if m2 else []
        return found[0].value.lo if found and isinstance(found[0].value, values.DateRange) else None
    head = doc.raw[:1200] if doc.kind in ("contract", "amendment") else doc.raw[:400]
    if doc.kind in ("contract", "amendment"):
        m3 = re.search(
            r"(?:dated|effective(?: date)?|entered into|made|signed|executed)\b[^.\n]{0,40}?(?=\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)([^\n]{6,40})",
            doc.raw[:6000],
            re.I,
        )
        found = values.find_dates(m3.group(1), ref) if m3 else []
        exact = [f for f in found if isinstance(f.value, values.DateRange) and f.value.lo == f.value.hi]
        if exact:
            assert isinstance(exact[0].value, values.DateRange)
            return exact[0].value.lo
    for f in values.find_dates(head, ref):
        if (
            isinstance(f.value, values.DateRange)
            and f.value.lo == f.value.hi
            and re.search(r"\d{4}|'\d\d|\d{1,2}[./-]\d{1,2}[./-]\d{2}", head[f.start : f.end])
        ):
            return f.value.lo
    return None


def decode(data: bytes) -> str:
    if b"\x00" in data[:8192]:
        raise Unreadable("the file is binary")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def parse(path: str, data: bytes, role: str, default_access: str = "internal", explicit: bool = False) -> Doc:
    """One file as a document. ``path`` is relative to the workspace, with forward slashes. ``explicit``: the level was
    set for the folder, so a marking in the file can only make it stricter."""
    if len(data) > MAX_BYTES:
        raise Unreadable(f"larger than {MAX_BYTES // 1_000_000} MB")
    suffix = Path(path).suffix.lower()
    if suffix == ".eml" and any(len(h) > MAX_HEADER for h in _HEADERS.findall(data)):
        raise Unreadable("a header of the mail is too long")
    if suffix not in (PAGE_SUFFIXES if role == "page" else SOURCE_SUFFIXES):
        raise Unreadable(f"{suffix or 'no suffix'} is not a supported type")
    bom = data.startswith(b"\xef\xbb\xbf")
    text = "" if suffix == ".eml" else decode(data)
    if suffix == ".csv" and bom:
        text = "﻿" + text  # keep offsets of what is on disk
    kind = ("sheet" if suffix == ".csv" else "page") if role == "page" else source_kind(path, text)
    doc = Doc(path, role, kind, text, access=default_access)
    mark = marking.Marking()
    try:
        if suffix == ".eml":
            mark = read_eml(doc, data)
        elif suffix == ".csv":
            read_csv(doc)
        elif suffix in (".html", ".htm"):
            read_html(doc)
        else:
            read_markdown(doc)
    except Unreadable:
        raise
    except Exception as exc:  # the libraries underneath raise anything on files made to break them
        raise Unreadable(f"the file could not be understood ({type(exc).__name__})") from exc
    if doc.when is None:
        doc.when = _doc_date(doc)
    _mark(doc, mark, explicit)
    doc.title = doc.title or Path(path).stem.replace("-", " ").replace("_", " ")
    return doc


def _mark(doc: Doc, m: marking.Marking, explicit: bool) -> None:
    """The level of the file: the strictest of its folder, its fields, its banners and its name."""
    contract = doc.kind in ("contract", "amendment")
    rows: list[str] = doc.raw.split("\n")
    extra: list[tuple[str, str]] = []
    if doc.path.lower().endswith((".html", ".htm")):
        rows, extra = marking.html_rows(doc.raw)
    front = [(k, x) for k, x in doc.meta.items() if k not in ("title", "name")]
    marking.fields(m, [*front, *extra])
    for s in doc.statements:  # cells and fields
        if s.label and not s.front and marking.key_of(s.label) and marking.level_of(s.text) == "confidential":
            m.say("confidential", f"{s.label}: {s.text[:60]}")
    marking.lines(m, rows, contract)
    marking.path(m, doc.path)
    if m.secret:
        doc.access, doc.marked = "confidential", m.secret
    elif m.unsure:
        doc.access, doc.unsure = "confidential", m.unsure
    elif m.level and (not explicit or marking.RANK[m.level] > marking.RANK[doc.access]):
        doc.access = m.level


def link_target(page: str, target: str) -> str:
    """A link on ``page`` as a workspace path without suffix, lower-cased, or '' for an outside address."""
    t = unquote(target.split("#")[0].split("?")[0]).strip()
    if not t:
        return ""
    if re.match(r"[a-z]+:", t, re.I):
        name = t.rstrip("/").rsplit("/", 1)[-1]  # an exported Drive/wiki address: only its last part can match a page
        return _slug(name) if re.match(r"https?:", t, re.I) else ""
    parts = [] if t.startswith("/") else page.split("/")[:-1]
    for x in t.lstrip("/").split("/"):
        if x == "..":
            parts = parts[:-1]
        elif x not in ("", "."):
            parts.append(x)
    return _slug("/".join(parts))


def _slug(path: str) -> str:
    return re.sub(r"\.(?:md|markdown|html?|csv)$", "", path.lower())
