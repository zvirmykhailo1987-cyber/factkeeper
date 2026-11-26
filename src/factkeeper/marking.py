# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Is a file marked as one that not everybody may read? Fails closed.

A marking can be a field, a banner, a mail header, a subject, a file name, or a sentence. What is understood is used.
What could be a marking and is not understood makes the file confidential until a person says otherwise, and the file
is listed with the words that did it (``factkeeper markings``). A word list is never complete: the folders named in
``factkeeper.toml`` are the part that does not depend on how people write.
"""

from __future__ import annotations

import difflib
import html
import re
import unicodedata
from dataclasses import dataclass, field

LEVELS = ("public", "internal", "confidential")
RANK = {x: i for i, x in enumerate(LEVELS)}

_KEYS = {
    "access", "access level", "access levels", "access control", "access class", "classification", "class of access", "confidentiality", "confidential", "confidentiality level",
    "sensitivity", "sensitivity label", "security", "security level", "security class", "security classification", "security label", "visibility", "privacy", "privacy level",
    "protective marking", "marking", "markings", "handling", "handling instructions", "restricted", "restricted to", "secrecy", "secret", "private", "tlp", "traffic light protocol",
    "data class", "data classification", "information class", "information classification", "document classification", "document class", "permission", "permissions", "readers", "who may read",
    "sharing", "share with", "vertraulichkeit", "klassifizierung", "confidentialite", "classificazione", "riservatezza", "clasificacion", "klauzula", "доступ", "гриф", "класифікація",
}  # fmt: skip
_FUZZY = ("access", "classification", "confidentiality", "sensitivity", "visibility", "clearance", "protective marking")
_PUBLIC = {
    "public",
    "everyone",
    "open",
    "external",
    "anyone",
    "world",
    "tlp white",
    "tlp clear",
    "white",
    "clear",
    "unrestricted",
}
_INTERNAL = {
    "internal", "all staff", "staff", "company", "team", "internal use", "internal use only", "internal only", "company internal", "for internal use", "for internal use only",
    "everyone in the company", "employees", "all employees", "none", "normal", "general", "unclassified", "default", "tlp green", "green", "standard", "0", "false", "no",
}  # fmt: skip
STRONG = re.compile(
    r"confidential(?!ity)|confidentiel|vertraulich|confidencial|riservat[oaie]\b|poufn[aey]|конфіденц|конфиденц|strictly private|top secret|\beyes only\b|need[- ]to[- ]know|"
    r"not for (?:distribution|circulation|forwarding|release|sharing|general|publication|onward)|\b(?:do not|don't|please do not|never) (?:forward|share|distribute|circulate|disclose|pass (?:this )?on)\b|"
    r"\bprivileged (?:and|&|\+|/)|attorney[- ]client|commercial[- ]in[- ]confidence|\bin (?:strict(?:est)? )?confidence\b|\bbetween (?:us|you and me)\b|\boff the record\b|under embargo|\bembargoed\b|"
    r"\b(?:hr|board|management|directors?|partners?|legal|finance|leadership|exec(?:utive)?s?|owners?)[ -]only\b|\bfor (?:the )?(?:hr|board|management|directors?|partners?|legal|finance|leadership|exec(?:utive)?s?|owners?)(?: team)? only\b|"
    r"\bkeep (?:this|it) (?:quiet|secret|private|to yourself|between)|\btlp[ :_-]*(?:red|amber)|nur für (?:den )?dienst|streng geheim|\bgeheim\b|\bsecretissime?\b|цілком таємно|\bтаємно\b|для службового|"
    r"\bnot to be (?:shared|forwarded|distributed|disclosed|circulated|copied|passed on|published|released)\b|"
    r"confidenzial[ei]|\bsegret[oaie]\b|\bnon (?:divulgare|diffondere|inoltrare)\b|"
    r"diffusion (?:restreinte|limitée|limitee)|\bne pas (?:diffuser|divulguer|transmettre)\b|secret[- ]défense|"
    r"\breservad[oa]s?\b|\bsecret[oa]s?\b|\bno (?:distribuir|divulgar|difundir|reenviar)\b|difusión limitada|"
    r"nicht (?:weitergeben|weiterleiten|verbreiten)|"
    r"\btajne\b|ściśle tajne|\bzastrzeżone\b|\bnie (?:rozpowszechniać|udostępniać|przekazywać)\b|"
    r"секретн|не для (?:поширення|розповсюдження|розголошення|распространения|разглашения|передачі|передачи)|для служебного|"
    r"\bдсп\b|обмежен(?:ий|ого) доступ|ограниченн(?:ый|ого) доступ",
    re.I,
)
_WEAK = re.compile(
    r"\b(?:secret|restricted|private|sensitive|classified|privileged|personal|segreto|privat|intern nur|privato|privé|privado|prywatne|приватно)\b",
    re.I,
)
# words that limit who may read, and are not understood: the file waits for a person
_LIMIT = re.compile(
    r"\binternal use\b|\bfor internal\b|\binternal only\b|\buso interno\b|\busage interne\b|\busage restreint\b|internen gebrauch|\bnur intern\b|"
    r"do użytku wewnętrznego|для внутрішнього (?:користування|використання)|для внутреннего (?:пользования|использования)|"
    r"\brestricted (?:distribution|access|circulation|to)\b|\blimited (?:distribution|circulation)\b|\bdistribution (?:limited|restricted)\b",
    re.I,
)
_WHO = r"(?:members?|staff|team|teams|employees|people|persons?|recipients?|addressees?|eyes|readers?|partners?|directors?|managers?|management|owners?|committee|council|board|investors?|shareholders?|personnel|insiders?|admins?|administrators?|founders?|group|department|attendees|participants|named|internal|hr|legal|finance|leadership|executives?|officers?)"
_ONLY = re.compile(
    rf"^\W*(?:[\w'-]+\W+){{0,3}}{_WHO}\W+only\W*$|^\W*only\W+(?:for|to)\W+(?:the\W+)?(?:[\w'-]+\W+){{0,2}}{_WHO}\W*$", re.I
)  # "Board members only"
_PATH = re.compile(
    r"(?:^|[^a-z])(?:confidential|confidenzial[ei]|confidentiel(?:le)?s?|confidencial(?:es)?|vertraulich|riservat[oaie]|reservad[oa]s?|"
    r"secret[oa]?s?|segret[oaie]|geheim|top-?secret|restricted|privileged|poufn[aey]|tajne|секретн\w*|конфіденц\w*|конфиденц\w*|таємн\w*)(?:[^a-z]|$)",
    re.I,
)
# words of a contract about keeping secrets: understood, and no marking of the file
_CLAUSE = re.compile(
    r"\b(?:part(?:y|ies)|recipient|disclos\w+|receiving|confidential information|information received|neither|each side|both sides|obligations?|undertak\w+)\b",
    re.I,
)
_THIS = re.compile(
    r"\b(?:this|these|the (?:present|attached|enclosed|following))\b[^.]{0,60}\b(?:document|memo|page|paper|letter|mail|e-?mail|message|note|file|minutes|contract|agreement|content|attachments?|is|are)\b[^.]{0,60}(?:confidential|vertraulich|privileged|secret)",
    re.I,
)
_KV = re.compile(r"^\W{0,6}([^\W\d_][\w .\-/]{1,38}?)\W{0,4}\s*[:=]\s*(\S.*)$")
_TWINS = str.maketrans(
    "аеорсхуіјѕқԁԛԝһӏАВЕКМНОРСТХУІЈЅΑΒΕΖΗΙΚΜΝΟΡΤΥΧοατνϹϲϳЅΙΟℂⅭⅮⅠⅤⅩ",
    "aeopcxyijsqdqwhlABEKMHOPCTXYIJSABEZHIKMNOPTYXoatvCcjSIOCCDIVX",
)
_LUNATE = str.maketrans("ϹϲϽϾϿ", "CcCCC")  # symbols that look like C, and that NFKC turns into a sigma
_DIGITS = str.maketrans("0134578$@|!", "oieastbsail")  # C0NFIDENTIAL, 5ECRET: digits and signs written for letters
_HIDDEN = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0]"
)


@dataclass
class Marking:
    level: str = ""  # what a marking that is understood says; "" when there is none
    secret: str = ""  # the words that make the file confidential
    unsure: str = ""  # words that could be a marking and are not understood: confidential until a person says otherwise
    reasons: list[str] = field(default_factory=list)

    def say(self, level: str, why: str) -> None:
        if level == "confidential":
            self.secret = self.secret or why
        elif not self.level or RANK[level] > RANK[self.level]:
            self.level = level

    def doubt(self, why: str) -> None:
        self.unsure = self.unsure or why


_TARGET = re.compile(r"\]\([^()\s]{1,300}\)|\bhttps?://\S{1,300}", re.I)  # where a link goes is no text of this file


def clean(text: str) -> str:
    """The text without tricks: one width, no hidden characters, no marks laid over letters (strike-through, joiners),
    and no letters written one by one with a space or a sign between them (C.O.N.F.I.D.E.N.T.I.A.L)."""
    t = _HIDDEN.sub("", unicodedata.normalize("NFKC", text.translate(_LUNATE)))
    t = "".join(c for c in t if unicodedata.category(c) not in ("Mn", "Me", "Cf"))
    t = unicodedata.normalize("NFC", t)
    return re.sub(r"\b(?:\w[ .\-_*·•|/+~]){5,40}\w\b", lambda m: re.sub(r"[ .\-_*·•|/+~]", "", m.group(0)), t)


def _letters(m: re.Match[str]) -> str:
    return m.group(0).translate(_DIGITS)


def readings(text: str) -> tuple[str, ...]:
    """The text, its Latin look-alike reading, and the reading with digits in words taken as the letters they imitate."""
    t = clean(text)
    out = [t, t.translate(_TWINS)]
    out.append(re.sub(r"(?<![\w$@|!])(?=[\w$@|!]*[^\W\d_])(?=[\w$@|!]*[\d$@|!])[\w$@|!]{4,}", _letters, out[1]))
    return tuple(dict.fromkeys(out))


def key_of(label: str) -> bool:
    k = " ".join(re.sub(r"[\W_]+", " ", clean(label).lower()).split())
    k = re.sub(r"^(?:x|doc|document|page|file) ", "", k)
    if k in _KEYS:
        return True
    return 5 <= len(k) <= 24 and bool(difflib.get_close_matches(k, _FUZZY, 1, 0.86))


def level_of(value: str) -> str:
    """public, internal or confidential; '' when the value is not understood."""
    for t in readings(value):
        if STRONG.search(t) or _WEAK.search(t):
            return "confidential"
    t = clean(value).lower()
    t = re.sub(r"\s+#.*$", "", t)  # a comment of the front matter
    t = " ".join(re.sub(r"[^\w ]+", " ", t).split())
    return "public" if t in _PUBLIC else "internal" if t in _INTERNAL else ""


def _short(text: str) -> str:
    return " ".join(text.split())[:80]


def fields(m: Marking, pairs: list[tuple[str, str]]) -> None:
    """Front matter, file metadata: every field counts, the strictest wins."""
    for label, value in pairs:
        if key_of(label):
            if not value.strip() or level_of(value) == "":
                m.doubt(f"{_short(label)}: {_short(value)}")
            else:
                m.say(level_of(value), f"{_short(label)}: {_short(value)}")
        elif any(STRONG.search(t) for t in readings(value)) or any(STRONG.search(t) for t in readings(label)):
            m.doubt(f"{_short(label)}: {_short(value)}")


def lines(m: Marking, rows: list[str], contract: bool) -> None:
    """The text itself: banners, sentences, fields written as lines."""
    rows = [r for r in rows if r.strip()]
    for row in rows:
        for t in readings(_TARGET.sub(" ", row)):
            kv = _KV.match(t)
            understood = False
            if kv and key_of(kv.group(1)):
                value = kv.group(2)
                got = level_of(value)
                clause = contract and len(value.split()) >= 5
                if clause:
                    pass
                elif got:
                    m.say(got, _short(row))
                    understood = True
                elif len(value.split()) <= 8:
                    m.doubt(_short(row))
            bare = " ".join(re.sub(r"[^\w ]+", " ", t).split())
            if STRONG.search(t):
                if contract and len(bare.split()) >= 6 and _CLAUSE.search(t) and not _THIS.search(t):
                    continue
                if len(bare.split()) <= 6 or _THIS.search(t):
                    m.say("confidential", _short(row))
                else:
                    m.doubt(_short(row))
            elif _WEAK.search(t) and len(bare.split()) <= 3 and not re.search(r"\d", bare) and not _TARGET.search(row):
                m.doubt(_short(row))
            elif understood:
                continue
            elif (_LIMIT.search(t) and not (contract and _CLAUSE.search(t))) or (
                len(bare.split()) <= 5 and len(t) <= 120 and _ONLY.match(t)
            ):
                m.doubt(_short(row))


def subject(m: Marking, text: str) -> None:
    for t in readings(text):
        if STRONG.search(t):
            m.say("confidential", f"Subject: {_short(text)}")
        elif re.search(r"[\[(*{<]\s*(?:secret|restricted|private|sensitive|classified|personal)\b", t, re.I) or re.match(
            r"\W*(?:(?:re|fwd?|aw|wg)\s*:\s*)*(?:secret|restricted|private|sensitive|classified|personal)\s*[:\-–—]", t, re.I
        ):
            m.doubt(f"Subject: {_short(text)}")


_HEADER = re.compile(
    r"sensitiv|classif|confiden|msip|privacy|protective|marking|restrict|secrecy|^x-access|x-label|keywords", re.I
)


def headers(m: Marking, pairs: list[tuple[str, str]]) -> None:
    for name, value in pairs:
        if not _HEADER.search(name):
            continue
        got = level_of(value)
        if not got and re.search(r"msip", name, re.I):
            said = re.findall(r"_Name\s*=\s*([^;]+)", value, re.I)
            got = level_of(said[-1]) if said else ""
        if got == "" and re.search(r"keywords|x-label", name, re.I):
            continue  # free words: only those that say something count
        if got:
            m.say(got, f"{name}: {_short(value)}")
        else:
            m.doubt(f"{name}: {_short(value)}")


_MACHINE = re.compile(
    r"^(?:received|dkim-signature|x-google-dkim-signature|domainkey-signature|arc-seal|arc-message-signature|arc-authentication-results|"
    r"authentication-results|received-spf|message-id|in-reply-to|references|content-transfer-encoding|content-id|x-received|return-path|"
    r"mime-version|date|x-ms-exchange-.*|x-microsoft-antispam.*|x-forefront-.*)$",
    re.I,
)


def any_header(m: Marking, pairs: list[tuple[str, str]]) -> None:
    """A header of any name that carries a marking: a company may call its label what it likes."""
    for name, value in pairs:
        if _MACHINE.match(name) or _HEADER.search(name) or name.lower() == "subject":
            continue
        for t in readings(re.sub(r"\s+", " ", value)):
            if STRONG.search(t) or _LIMIT.search(t):
                m.doubt(f"{_short(name)}: {_short(value)}")
                break
            if _WEAK.search(t) and len(t.split()) <= 3 and name.lower() not in ("from", "to", "cc", "bcc", "reply-to", "sender"):
                m.doubt(f"{_short(name)}: {_short(value)}")
                break


def path(m: Marking, name: str) -> None:
    if _PATH.search(name) or any(STRONG.search(t) for t in readings(re.sub(r"[-_.]+", " ", name))):
        m.doubt("the name of the file or of its folder")


def html_rows(raw: str) -> tuple[list[str], list[tuple[str, str]]]:
    """(the visible rows of an HTML file, twice: cut at every tag, and cut only at blocks; its metadata)"""
    meta = [
        (n.group(2), c.group(2))
        for t in re.findall(r"<meta\b[^<>]{0,400}>", raw, re.I)
        if (n := re.search(r"\b(name|property|http-equiv)\s*=\s*[\"']?([^\"'>\s]+)", t, re.I))
        and (c := re.search(r"\b(content)\s*=\s*[\"']([^\"']*)", t, re.I))
    ]
    blocks = re.sub(
        r"</?(?:p|div|h\d|li|ul|ol|tr|td|th|table|br|body|html|head|title|section|header|footer|span)\b[^<>]*>",
        "\n",
        raw,
        flags=re.I,
    )
    one = html.unescape(re.sub(r"<[^<>]*>", "", blocks)).split("\n")
    two = html.unescape(
        re.sub(
            r"<[^<>]*>",
            "",
            re.sub(r"</?(?:span)\b[^<>]*>", "", re.sub(r"</?(?:p|div|h\d|li|tr|table|br|title)\b[^<>]*>", "\n", raw, flags=re.I)),
        )
    ).split("\n")
    had = set(one)
    said = [
        html.unescape(v) for v in re.findall(r"\b(?:alt|title|aria-label|label|summary)\s*=\s*[\"']([^\"'<>]{1,400})", raw, re.I)
    ]
    return [*one, *(x for x in two if x not in had), *said], meta
