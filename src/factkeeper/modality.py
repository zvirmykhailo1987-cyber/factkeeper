# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Does a sentence state the value in it, or deny it, make it depend on something, bound it, quote it, or call it past?

Used for what the rules read and for what a model quotes, so that both fall for the same things or, better, for none.
It only ever makes a reading weaker: a person is asked instead.
"""

from __future__ import annotations

import re

_BOUND = r"(?:(?:no|not|never|nothing)\s+(?:a\s+\w+\s+)?(?:more|less|later|earlier|fewer|longer|shorter|higher|lower|before|after|under|over|beyond|above|below|exceed(?:ing)?)(?:\s+than)?|not\s+(?:to\s+)?exceed(?:ing)?|not only)"
_NEG = re.compile(
    r"\b(?:not|never|nobody|no one|none|neither|nor|nothing|untrue|false(?:ly)?|wrong(?:ly)?|incorrect(?:ly)?|mistaken(?:ly)?|contrary|den(?:y|ies|ied|ying)|disput(?:e|es|ed)|"
    r"rumou?rs?|rumou?red|alleged(?:ly)?|supposed(?:ly)?|typo|erroneous(?:ly)?|no longer|myth|\w+n['’]t|no (?:agreement|deal|decision|change|obligation))\b",
    re.I,
)
_WRONG_AFTER = re.compile(
    r"^[^,;.]{0,60}?\b(?:(?:is|was|were|are)(?: simply| just| plainly| clearly)? (?:wrong|false|untrue|incorrect|not (?:right|true|correct|agreed)|a typo|a typing error|a mistake|an error|outdated|out of date|superseded|obsolete|void|no longer)|"
    r"(?:does|do|did) not (?:apply|hold|count)|never (?:happened|applied|came))\b",
    re.I,
)
_IF = re.compile(
    r"\b(?:if|in (?:the )?event|in case|should (?:the|we|they|it|you)|were to|suppose|assuming|hypothetical(?:ly)?|unless and until)\b",
    re.I,
)
_WOULD = re.compile(
    r"\b(?:would|could|might)\b(?! (?:like to |also |hereby |just )?(?:inform|confirm|remind|let you know|note|add|point out|have (?:ended|expired|run|been))\b)",
    re.I,
)
_LIMIT = re.compile(
    r"(?:\bup to|\bat (?:most|least)|\b(?:no|not|never) (?:more|less|higher|lower) than|\bnot (?:to )?exceed(?:ing)?|\bmore than|\bless than|\bmax(?:imum)?(?: of)?|\bmin(?:imum)?(?: of)?|"
    r"\bunder|\bover|\bbelow|\babove|\bbeyond|\bstarting (?:at|from)|\bfrom (?:about |around )?|\bbetween|\bsomewhere (?:near|around)|\bnorth of|\bsouth of)\s*(?:a (?:total|fee|sum|budget) of |the |eur |€|\$|£|usd |gbp )?$",
    re.I,
)
_PAST = re.compile(
    r"\b(?:previously|formerly|used to|in the past|historically|until (?:then|now|last)|the old|old|former|earlier|instead of|rather than|in place of|replacing|replaced(?! by)|up from|down from|superseded|no longer|back then|originally|initially)\b[^,;.]{0,24}$",
    re.I,
)
# attributes whose normal wording is an "if": a kill fee, a notice period
_IFS_MATTER = {
    "value",
    "rate",
    "start",
    "end",
    "term",
    "status",
    "owner",
    "contact",
    "commission",
    "exclusivity",
    "territory",
    "producer",
    "launch",
    "discount",
}
_LIMITS_MATTER = {"value", "rate", "commission", "discount", "deposit", "bonus"}
_VOID = re.compile(
    r"\b(?:draft|superseded|obsolete|withdrawn|void|not (?:yet )?(?:agreed|approved|final|signed|valid)|unapproved|wrong (?:numbers|figures|version)|old version|for discussion(?: only)?|do not use|cancelled version|template|specimen|sample text|example only)\b",
    re.I,
)
_FIXES = re.compile(
    r"\b(?:correction|corrigendum|erratum|typo|typing error|clerical error|ignore (?:the|that|this|it|what)|disregard|scratch that|strike that|"
    r"(?:the )?(?:line|figure|number|sentence|amount|date|paragraph|point|entry|item)s? (?:above|before)|(?:above|previous) (?:line|figure|number|sentence|amount|date) (?:is|was)|was (?:wrong|a mistake|an error))\b",
    re.I,
)
_QUOTES = re.compile(r"[\"“„«]([^\"“”„«»\n]{3,300})[\"”“»]|(?<!\w)['‘]([^'’‘\n]{12,300})['’](?!\w)")


def clause(text: str, start: int, end: int, commas: bool = True) -> tuple[int, int]:
    """The part of the sentence that holds the place."""
    cut = r"[.!?](?=\s+[A-ZÀ-Ž0-9\"'“(])|[;|\n]|\s[–—]\s" + (
        r"|,(?!\d)|\bbut\b|\bwhereas\b|\bwhile\b|\band\b(?=\s+(?:is|are|was|were|the|we|it|they|he|she|pays?|will|gets?|has|have|now|then)\b)"
        if commas
        else ""
    )
    a, z = 0, len(text)
    for m in re.finditer(cut, text):
        if m.end() <= start:
            a = m.end()
        elif m.start() >= end:
            z = m.start()
            break
    return a, z


def why_not(text: str, start: int, end: int, attr: str = "", paper: bool = False) -> str:
    """Why the sentence does not state the value at this place; '' when it does. ``paper``: a contract, an amendment."""
    attr = attr.split(":")[0]
    a, z = clause(text, start, end)
    sa = clause(text, start, end, commas=False)[0]
    before, after = text[a:start], text[end:z]
    near = re.sub(_BOUND, " ", before, flags=re.I)
    if _NEG.search(near) and not re.search(r"\bnow\b[^,;]{0,30}$", near, re.I):
        return "denied"
    if _WRONG_AFTER.search(text[end : min(z, end + 100)]):
        return "denied"
    if attr in _IFS_MATTER and (_IF.search(text[sa:start]) or _WOULD.search(before)):
        return "conditional"
    if attr in _LIMITS_MATTER and (
        _LIMIT.search(before) or re.match(r"\s*(?:or (?:more|less|so|thereabouts)|at (?:most|least)|max\b|minimum)", after, re.I)
    ):
        return "only a limit"
    for m in _QUOTES.finditer(text) if not paper else ():  # an amendment quotes what it writes
        if m.start() < start and end <= m.end() and len((m.group(1) or m.group(2)).split()) >= 3:
            return "only quoted"
    if text.count("~~") >= 2 and len(re.findall("~~", text[:start])) % 2:
        return "struck out"
    if not paper and _PAST.search(before):
        return "called past"
    return ""


def void(title: str, head: str) -> bool:
    """The file calls itself a draft, superseded, not agreed."""
    return bool(_VOID.search(title) or any(_VOID.search(x) for x in head.split("\n")[:3] if len(x) <= 140))


def taken_back(later: list[str]) -> bool:
    """One of the next lines says that what stands above is an error."""
    return any(_FIXES.search(x) for x in later[:4])
