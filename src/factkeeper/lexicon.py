# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The words people use around a fact: which attribute a value belongs to, and how sure the writer is.

Written from general business English, not from the text of the synthetic generator (``synth`` may not
import this module and this module may not import ``synth``; a test holds that line). Weights are coarse on purpose.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# attribute -> how it is shown to a person
NAMES = {
    "value": "contract value", "rate": "unit price", "budget": "budget", "deposit": "deposit", "kill_fee": "cancellation fee",
    "penalty": "penalty", "bonus": "bonus", "start": "start date", "end": "end date", "signed": "signature date",
    "renewal": "renewal date", "notice_by": "notice deadline", "delivery": "delivery date", "launch": "launch date",
    "payment_due": "payment date", "payment_terms": "payment terms", "notice": "notice period", "term": "term", "commission": "commission",
    "discount": "discount", "uplift": "yearly increase", "vat": "VAT rate", "owner": "owner", "producer": "producer", "contact": "client contact",
    "signatory": "signatory", "decided_by": "decision maker", "decided_on": "decision date", "status": "status", "exclusivity": "exclusivity",
    "territory": "territory", "role": "role",
}  # fmt: skip


def name_of(attr: str) -> str:
    if attr.startswith("count:"):
        return f"number of {plural(attr[6:])}" if attr[6:] else "count"
    if attr.split(":")[0] == "other":
        return "value"  # the text does not name it; the words around it are kept in the attribute for comparing
    return NAMES.get(attr, attr)


def plural(n: str) -> str:
    return (
        "people"
        if n == "person"
        else n
        if n in ("crew", "staff")
        else n + "es"
        if n.endswith(("ch", "sh", "x", "s"))
        else n[:-1] + "ies"
        if n.endswith("y") and n[-2:-1] not in "aeiou"
        else n + "s"
    )


@dataclass(frozen=True)
class Cue:
    attr: str
    before: re.Pattern[str] | None  # the cue stands before the value
    after: re.Pattern[str] | None
    weight: float


def _c(attr: str, weight: float, before: str = "", after: str = "") -> Cue:
    return Cue(
        attr,
        re.compile(rf"(?<![\w-])(?:{before})(?!\w)", re.I) if before else None,
        re.compile(rf"(?<![\w-])(?:{after})(?!\w)", re.I) if after else None,
        weight,
    )


MONEY = [
    _c("kill_fee", 1.3, r"kill[- ]fee|cancellation (?:fee|charge)|termination fee|break(?:age)? fee|exit fee|if (?:they|we|either side|the client) cancels?",
       r"kill[- ]fee|cancellation (?:fee|charge)|if (?:they|we|either side|the client) cancels?"),
    _c("deposit", 1.2, r"deposit|up ?-?front|advance(?: payment)?|down[- ]payment|(?:first|initial) instal?lment|(?:up)?on signature|on signing",
       r"deposit|up ?-?front|advance(?: payment)?|down[- ]payment|(?:up)?on signature|on signing|at signature"),
    _c("penalty", 1.2, r"penalt(?:y|ies)|late (?:fee|charge|delivery)|liquidated damages|fine of|fined", r"penalt(?:y|ies)|late (?:fee|charge)|for (?:each|every) (?:day|week) (?:late|of delay)"),
    _c("bonus", 1.2, r"bonus(?:es)?|success fee|performance (?:fee|payment)|incentive", r"bonus|success fee|on top if"),
    _c("budget", 1.1, r"budget(?:ed)?(?: is| of| at| for)?|cost (?:ceiling|cap)|production costs?|spend(?:ing)? (?:cap|limit)|to make it with",
       r"budget|(?:of |in )?production costs?|to make it"),
    _c("other", 1.15, r"invoice(?:d)? (?:no|number|#)|outstanding|overdue|turnover|revenue(?! share)|profit|prize|salary|expenses?|travel|insurance|licen[cs]e cost|media spend|ad spend|refund(?:ed)?|credit note|fine print|raised|funding|valuation",
       r"prize|turnover|(?:in|of) revenue|of expenses|in expenses|refund|credit note"),
    _c("value", 0.95, r"(?:contract|deal|total|annual|yearly|monthly|agreed|fixed|base|service|rights|licen[cs]e|sponsorship|production|partnership|media) (?:value|fee|fees|price|amount|rate|retainer|consideration)|fees?|"
       r"retainer|value|worth|price[sd]?|sponsorship|consideration|remuneration|acv|tcv|arr|mrr|ticket|package|amount",
       r"(?:contract|deal|total|annual|yearly|monthly) (?:value|fee|price)|fee|retainer|deal|contract|package|sponsorship|licen[cs]e fee"),
    _c("value", 0.8, r"pays?|paying|paid|brings? (?:us |in )+|earns? us|generates|nets us|gets us|makes us|charg(?:e|es|ed|ing)|bill(?:s|ed|ing)?|costs? (?:them|the client)|signed (?:at|for)|agreed (?:at|on|to|is)?|settled (?:at|on)|closed at|fixed at|set at|"
       r"(?:goes|going|went|moves?|moved|bump(?:ed|s)?|rais(?:e|es|ed)|increase[sd]?|reduced?|cut|lifted|up|down|revised|renegotiated|renewed) (?:(?:it|this|that|the fee|the price) )?(?:from|to|at)|now(?: at)?|rate|sum|sitting at|landed (?:at|on)|figure|number",
       r"a (?:year|month)|all[- ]in|in total|flat|(?:is|was) agreed|agreed|from (?:them|the client)|on the table"),
    _c("value", 0.5, r"at|for|is|of|to", ""),
]  # fmt: skip

PERCENT = [
    _c("commission", 1.1, r"(?:to |we |may )(?:keep|retain)s?|commission|rev(?:enue)?[- ]?share|royalt(?:y|ies)(?: of)?|agency (?:cut|fee)|our (?:cut|share|split)|split|take rate|share(?: of)?|(?:we|the (?:studio|agency|league|producer|company|publisher)) (?:receives?|keeps?|retains?|gets?|takes?)",
       r"commission|rev(?:enue)?[- ]?share|(?:share|cut|slice) of|of (?:the )?(?:\w+ ){0,3}(?:revenues?|receipts|income|sales|proceeds)|royalt(?:y|ies)|split"),
    _c("discount", 1.1, r"discount(?:ed)?(?: by| of)?|rebate|reduction", r"discount|off(?! the| season)|rebate|reduction|off the (?:list|rate card|price)"),
    _c("vat", 1.2, r"vat|tax|iva|mwst", r"vat|tax"),
    _c("other", 1.2, r"probab\w+|likelihood|chance|confidence|completion|progress|done|about", r"probab\w+|likely|likelihood|chance|done|complete|of (?:the )?(?:viewers|audience|fans|traffic|time|work|people)"),
    _c("uplift", 1.0, r"indexation|index(?:ed)?|uplift|annual increase|increases? (?:annually |yearly |each year )?by|rises? by|escalat\w+|cpi", r"(?:annual|yearly) (?:increase|uplift)|uplift|increase|a year|per year|each year"),
    _c("penalty", 1.0, r"penalt(?:y|ies)|late (?:fee|interest)|interest", r"penalt(?:y|ies)|interest"),
    _c("deposit", 1.0, r"deposit|up ?-?front|advance|on signature", r"deposit|up ?-?front|in advance|on signature|on signing"),
]  # fmt: skip

DATE = [
    _c("notice_by", 1.25, r"notice (?:has to be given |must be given |to be given |is due |given |served )?(?:by|before|no later than|until|deadline)|cancel(?:lation)? (?:by|before|deadline|window)|opt[- ]out (?:by|date|until)|terminate by|object by|break (?:clause|date|option)",
       r"(?:is the )?(?:notice|cancellation|opt[- ]out) (?:deadline|date)|to (?:give|serve) notice|is the last day to cancel"),
    _c("renewal", 1.1, r"renew(?:s|al|als|ed|able|ing)?(?: date| is| on| due| comes up| falls)?|auto[- ]?renews?|rolls? over|option (?:date|to renew|to extend|must be)|up for renewal|renegotiat\w+", r"renewal|is the renewal|for (?:the )?renewal"),
    _c("signed", 1.1, r"signed(?! (?:copy|version))(?: off)?(?: on)?|signature(?: date)?|counter-?signed|executed|concluded on|inked|dated|put pen to paper|date of signature|signing(?: date)?", r"\(?signature|signature date|when (?:it|the contract) was signed"),
    _c("delivery", 1.0, r"deliver(?:s|y|ed|able|ables|ies|ing)?|due|deadline|hand(?:s|ed|ing)?[- ]?(?:over|in)|rough[- ]cut|final[- ]cut|fine[- ]cut|master(?:s|ing)?|submit(?:ted)?|picture[- ]lock|handover|turnaround|files|send (?:over|in)|arriv(?:es|ing)",
       r"deadline|delivery|(?:is |for )(?:the )?(?:handover|hand-over|final delivery|rough cut|master)"),
    _c("launch", 1.0, r"launch(?:es|ed|ing|date)?|premi[eè]r(?:e|es|ed|ing)|go(?:es|ing)?[- ]live|went live|live on|air(?:s|ed|ing|[- ]?date)|release[sd]?|releasing|publish(?:es|ed|ing)?|broadcasts?|debuts?|first (?:episode|issue|show)|on air", r"launch|premi[eè]re|air ?date|release"),
    _c("payment_due", 1.0, r"payable (?:on|by)|payment (?:on|by|due|date)|invoice (?:on|by|date|due)|pay by", r"payment date"),
    _c("end", 0.95, r"until|till|til|through(?: to)?|thru|expir(?:e|es|y|ed|ing|ation)(?: date| on| is)?|end(?:s|ed|ing)?(?! of)(?: date| on| is)?|runs? (?:out|to|until|through)|up to|up until|valid (?:to|until|through)|lapses?|terminat(?:es|ion|ing)(?: date| on)?|finish(?:es|ed|ing)?|conclud(?:es|ing)|wraps?(?: up)?|last day(?: is)?|over on|extend(?:s|ed|ing)?(?: to| until| through)?|continu(?:e|es|ed|ing)(?: to| until| through)?|prolong(?:ed|s)?(?: to| until)?|longstop|term end|closes?|the last (?:one )?on|(?:another|one more|a further) (?:year|season|twelve months|12 months)[^.;]{0,50}?,? (?:to|until|till)|(?:done|finished|completed?|wrapped(?: up)?) (?:by|on)|contract done|will be over",
       r"(?:is )?(?:the )?(?:end|expiry|expiration)(?: date)?|end date|expiry"),
    _c("start", 0.9, r"start(?:s|ed|ing)?(?: date| on| is| from)?|begin(?:s|ning)?(?: on)?|began|commenc\w+(?: on| date)?|effective(?: date)?(?: from| as of| on)?|tak(?:es|ing) effect(?: on| from)?|(?:came|comes|coming) into (?:effect|force)(?: on)?|with effect from|kick(?:s|ed|ing)?[- ]?off|in force (?:from|since|as of)|live (?:from|since)|runs? from|the first (?:one )?on|from|since|as (?:of|from)|onboard\w*|client since",
       r"(?:is )?(?:the )?(?:start|commencement|effective)(?: date)?|start|onwards?|kick-?off"),
    _c("other", 0.85, r"meet(?:ing|s)?|call|catch[- ]up|sync|review(?:ed)?|workshop|visit(?:ed)?|spoke|talked|met|e?mail(?:ed)?|born|founded|established|joined|training|match|final|race|tournament|updated|exported|next step|follow[- ]up|chase|sent|received|created|asked|on leave|holiday|away|back|in touch",
       r"meeting|call|catch[- ]up|sync|match|race|workshop"),
]  # fmt: skip

DURATION = [
    _c("payment_terms", 1.1, r"net|payment(?: terms?| due| is)?|pay(?:s|able|ing)?(?: within| in| after)?|invoices? (?:are |is )?(?:due|paid|settled|payable)|settle[sd]?(?: within| in)?|(?:we )?invoic(?:e|es|ed|ing)(?: them)?(?: with| at| on)?|terms(?: are| of)?",
       r"net|(?:from|after|of|following) (?:the )?(?:date of )?(?:receipt of |receiving )?(?:(?:the|an|our|each) )?invoic(?:e|es|ing)(?: date)?|payment terms?|to pay|eom|credit"),
    _c("notice", 1.15, r"notice(?: period)?(?: is| of)?|terminat(?:e|ion|ed)(?: on| with| by giving)?|cancel(?:led|lation)?(?: with| on)?|walk away with|give", r"(?:'|’)?\s?(?:written |prior )*notice|to (?:cancel|terminate|get out)"),
    _c("term", 0.9, r"term(?: is| of)?|contract length|duration|initial (?:term|period)|runs? for|lasts?(?: for)?|period of|for(?: a)?(?: further| another| the next)?|extend(?:ed|s)?(?: for| by)?|renew(?:ed|s)? for|signed (?:up )?for|length|commit(?:ted|ment)?",
       r"term|deal|contract|agreement|extension|commitment|initial term|from (?:the )?(?:effective|start|signature)"),
    _c("other", 1.0, r"within|respon[sd]\w*|turnaround|embargo|window|every|lead time|delay(?:ed)?|behind|late|trial|rehearsal|holiday|leave|shoot(?:ing)?|hold[- ]?back", r"turnaround|embargo|window|late|behind|shoot|delay|hold[- ]?back|in advance"),
]  # fmt: skip

PERSON = [
    _c("producer", 1.1, r"(?<!the )producer(?!'s|’s| shall| will| retains)(?: is| on it is)?|produced by|executive producer|line producer|showrunner(?: is)?", r"(?:is |as |will be )?(?:the |our )?(?:producer|showrunner)|produces|is producing|will produce|producing"),
    _c("owner", 1.05, r"owner(?: is)?|owned by|account (?:manager|lead|owner|director|exec(?:utive)?|handler|mgr)(?: is)?|am|key account|lead(?: is)?|led by|managed by|run by|handled by|looked after by|responsible(?: person)?(?: is)?|in charge(?: is)?|point person(?: is)?|"
       r"internal (?:lead|owner)|relationship (?:owner|manager|lead)|accountable|with us it is|on our side(?: it is)?|hand(?:s|ed|ing)?\b[^.;]{0,50}?\bto|passed? (?:it )?to|reassigned to|(?:is|are) (?:now )?with|mov(?:e|es|ed)(?: over)? to|goes to|assigned to|now with|over to|belongs to|sits with|main lead|in[- ]house,?(?: (?:it is|ask))?|in the hands of|under (?:the care of )?",
       r"(?:is |as |becomes |became |remains |stays |will be |appointed |named )(?:now |still )?(?:the |our )?(?:new )?(?:owner|lead|account (?:manager|lead|owner|director|exec\w*)|point person|am)|owns|leads|runs|manages|handles|looks after|(?:is )?tak(?:es|ing) (?:it |them |this |the (?:account|client|deal) )?over|"
       r"took (?:it |them |the (?:account|client) )?over|will take (?:it )?over|takes (?:on )?(?:the |this )?(?:account|client|relationship|deal)|has (?:always |long )?(?:had|held|kept)? ?(?:the )?(?:account|client|relationship)|picks? (?:it |this |them )?up|picked (?:it |this |them )?up|covers|heads|(?:is|will be) in charge|is responsible|is running|(?:will be |is )?(?:now )?looking after|is now on|will (?:own|lead|run|manage|handle|look after|cover)|(?:is |will be )?(?:leading|managing|handling|covering)|follows|is now responsible|has (?:taken on |got )?the (?:account|client|relationship)|keeps the (?:account|client)|inherits|steps in|is the one (?:who|to)"),
    _c("contact", 1.2, r"(?:their|the (?:client|club|organi[sz]er|sponsor|federation)(?:['’]s)?) (?:\w+ ){0,2}(?:lead|manager|person|head|director|side)(?: there)?(?: is)?", ""),
    _c("contact", 1.05, r"(?:main |primary |key |day[- ]to[- ]day |client |our )*(?:contact|point of contact|poc|counterpart)(?: there| person| is)*|our person (?:there|at \w+)(?: is)?|speak (?:to|with)|reach out to|on (?:their|the (?!producer|studio|agency)\w+?(?:['’]s)?) side(?: it(?:['’]s| is)| is)?|client[- ](?:lead|side)|get in touch with|goes? through|liaise with|talk to|deal(?:ing)? with|write to|we work with|questions? to|commercial lead there(?: is)?|(?:send|address|direct|forward)\b[^.;]{0,50}\bto|(?:their|the) (?:person|lead|go-to(?: person)?)(?: there)?(?: is)?|at [A-Z]\w+(?: the go-to person)? is|for the (?:client|organi[sz]er|customer|federation|broadcaster|club|sponsor),?",
       r"(?:is |as |becomes |remains |stays |will be )(?:now |still )?(?:the |our |your |their )?(?:new |main |primary |key |day[- ]to[- ]day )*(?:contact|point of contact|poc|counterpart)|is (?:who|the person) (?:we|to)|on (?:their|the client(?:'s)?) side|is our (?:person|guy|go-to)|at their end|represents|speaks for|signs off for|is responsible at"),
    _c("signatory", 1.0, r"signed by|signatory(?: is)?|signs for|for and on behalf of", r"signed (?:it|for)|signs|is the signatory"),
    _c("decided_by", 1.0, r"decided by|approved by|decision (?:by|maker|owner)|sponsor(?:ed)? by|signed off by|call by", r"decided|approved|made the call|signed (?:it )?off|took the decision"),
]  # fmt: skip

LABELS: list[tuple[str, re.Pattern[str]]] = [
    (a, re.compile(rx, re.I))
    for a, rx in [
        ("kill_fee", r"kill[- ]?fee|cancellation (?:fee|charge)|termination fee|break fee"),
        ("deposit", r"deposit|up-?front|advance|down[- ]payment"),
        ("penalty", r"penalt|late fee|liquidated"),
        ("bonus", r"bonus|success fee"),
        ("budget", r"budget|cost (?:cap|ceiling)"),
        ("signatory", r"signatory|signed by|signs for"),
        ("decided_by", r"decided by|approved by|decision (?:maker|owner)|who decided|approver"),
        ("decided_on", r"decided(?: on)?$|decision date|date decided|date of decision"),
        ("producer", r"producer(?!['’]s)|produced by|showrunner"),
        ("contact", r"\bcontact|counterpart|client[- ](?:lead|side)|\bpoc\b|speak to|their (?:side|lead|person|people)|representative|who to (?:call|ask|write to)|client['’]?s side"),
        ("owner", r"\bowner|account (?:manager|lead|director|exec|handler|mgr)|^am$|^lead$|\blead$|responsible|point person|look(?:s|ed) after|managed by|run by|assigned|relationship (?:manager|lead)|accountable|in charge|who runs|our side|(?:producer|agency|supplier|provider|studio|contractor)['’]s side|account mgr|handled by|our person"),
        ("notice_by", r"notice (?:by|deadline|date|due)|cancel(?:lation)? (?:by|deadline)|opt[- ]out|break (?:clause|date)|last day to cancel"),
        ("payment_terms", r"pay(?:ment)?s? ?(?:terms?|days|within)|^payment$|payment$|^pays$|invoice terms|credit (?:terms|days)|terms of payment|days to pay"),
        ("payment_due", r"payment (?:date|due)|invoice date|pay by"),
        ("notice", r"notice"),
        ("renewal", r"renew|option date"),
        ("signed", r"sign(?:ed|ature|ing)|executed|^dated$|closed on|close date"),
        ("delivery", r"deliver(?!able)|deadline|^due|due date|hand-?over|rough cut|final cut|master|hand-?in"),
        ("launch", r"launch|premi|air ?date|go[- ]live|release|publish|on air|first (?:episode|show)"),
        ("end", r"\bend|expir|until|ends?$|valid to|term(?:ination)? date|runs to|closes|finish|through"),
        ("start", r"\bstart|begin|commenc|effective|valid from|kick-?off|since|runs from|^from$"),
        ("term", r"^term$|^(?:contract )?period$|term length|contract length|duration|length of|^length$|initial term|contract term|runs for|commitment"),
        ("commission", r"commission|rev(?:enue)?[- ]?share|royalt|agency (?:cut|fee)|\bsplit\b|our (?:cut|share)"),
        ("discount", r"discount|rebate"),
        ("uplift", r"uplift|indexation|annual increase|yearly increase|escalat"),
        ("vat", r"\bvat\b|\btax\b"),
        ("exclusivity", r"exclusiv"),
        ("territory", r"territor|^usage(?: rights)?$|\bregions?\b|markets?$|where$|geograph"),
        ("status", r"status|\bstage\b|\bstate\b|where (?:we are|it stands)|phase$"),
        ("role", r"^role$|^title$|job title|position|function"),
        ("rate", r"(?:per|/|each) ?(?:episode|event|match|post|video|day)|day rate|unit price|episode (?:fee|price)|price per|rate card|\brate$"),
        ("value", r"\bfees?\b|value|price|amount|retainer|worth|\bacv\b|\btcv\b|\barr\b|sponsorship|consideration|annual \(|€|eur\b|gbp|usd|contract sum|deal size|cost to client|they pay"),
    ]
]  # fmt: skip

LABEL_KIND = {
    "kill_fee": "money", "deposit": "money", "penalty": "money", "bonus": "money", "budget": "money", "value": "money", "rate": "money",
    "signatory": "person", "decided_by": "person", "producer": "person", "contact": "person", "owner": "person",
    "notice_by": "date", "payment_due": "date", "renewal": "date", "signed": "date", "delivery": "date", "launch": "date",
    "end": "date", "start": "date", "decided_on": "date", "payment_terms": "duration", "notice": "duration", "term": "duration",
    "commission": "percent", "discount": "percent", "uplift": "percent", "vat": "percent", "exclusivity": "exclusivity", "territory": "territory",
    "status": "status", "role": "role",
}  # fmt: skip

# labels that name the row or the record, not a fact about it
SKIP_LABELS = re.compile(
    r"^(?:title|name|type|id|ref(?:erence)?|aliases?|also known as|client|account|customer|company|deal|project|access|classification|tags?|updated|"
    r"last (?:updated|reviewed|modified|touched|activity|edited)|reviewed|modified|created|exported|as of|author|editor|notes?|comments?|summary|description|website|domain|web|url|"
    r"e-?mail|phone|mobile|#|no\.?|topic|subject|item|attendees?|present|apologies|location|place|time|root|source_of_truth|source of truth|"
    r"duplicate_of|relationship|industry|sector|initials|short|decision|language|format|platform|employee|person|contact id|probability|"
    r"next step|priority|team|city|country|related|see also|links?|cc|date|record|meeting|kind|status note|agreement(?: no\.?)?|contract(?: no\.?| id)?|parties|modified by|column \d+)$",
    re.I,
)


def label_attr(label: str) -> str | None:
    s = re.sub(r"[*_:?]", "", label).strip()
    if not s or SKIP_LABELS.match(s):
        return None
    for attr, rx in LABELS:
        if rx.search(s):
            return attr
    return None


# ── how sure the writer is ─────────────────────────────────────────────────────────────────────

HEDGE = re.compile(
    r"\b(?:propos(?:e|es|ed|al|als|ing)|suggest(?:s|ed|ing|ion)?|offer(?:s|ed|ing)?|ask(?:s|ed|ing)? (?:for|if|whether|us|them|about)|asking price|(?:would|'d)(?: also| really| still| rather)? (?:like|love|prefer|want|need|be)|want(?:s|ed|ing)? (?:to|us|a|it|more|the|\S{0,3}\d)|"
    r"could|might|(?-i:may)(?! \d)|maybe|perhaps|possibly|if (?:we|they|you|it|that|all|the)|consider(?:s|ed|ing)?|thinking (?:of|about)|float(?:s|ed|ing)?|talk(?:ing|s|ed)? about|hop(?:e|es|ed|ing)|aim(?:s|ing)?(?: for)?|target(?:s|ing)?|"
    r"ball ?park|estimat(?:e|es|ed|ion)|tbc|tbd|to be (?:confirmed|agreed|decided|discussed|defined)|subject to|pending|counter(?:-?offer(?:ed)?|ed|ing)?|indicative|pitch(?:ed|ing)?|quot(?:e|ed|ing) (?:them|us|for|at)|"
    r"forecast(?:ed|s)?|expect(?:s|ed|ing)?|likely|probably|draft|not (?:yet )?(?:agreed|confirmed|signed|final|approved)|unconfirmed|rumou?r|apparently|let'?s (?:discuss|talk|see)|open question|would (?:it|that|you|they|we)|should we|"
    r"what (?:if|about)|how about|can we|could we|opening (?:bid|position)|wish(?:es|ed)?|negotiat(?:e|ing)|discuss(?:ed|ing)? (?:going|moving|raising|lowering|a|an|whether)|ambition|in principle|provisional(?:ly)?|pencil(?:led)?|shooting for|looking for|push(?:ed|ing)? for|came back with)\b",
    re.I,
)
REJECT = re.compile(
    r"\b(?:reject(?:ed|s)?|declin(?:ed|es)|turned (?:it |that |this |them )?down|said no|not going (?:to|with|for)|no to|won'?t (?:do|work|accept|go|pay)|can'?t (?:do|accept|go|agree)|cannot (?:do|accept|agree)|refus(?:ed|es)|"
    r"ruled out|off the table|dropped the idea|didn'?t (?:agree|accept|fly)|did not (?:agree|accept)|do not agree|don'?t agree|too (?:high|much|low|early|late)|not happening|withdr(?:ew|awn))\b",
    re.I,
)
ASSERT = re.compile(
    r"\b(?:agreed|agreement reached|confirm(?:ed|s|ing)?|sign(?:ed|s)|counter-?signed|approved|amended|replac(?:ed|es)|final(?:ly|ised|ized)?|settled|locked|decided|decision|revised|updated|effective|hereby|done deal|"
    r"it'?s a (?:deal|yes|go)|we have a deal|going with|shook (?:hands )?on|green ?light(?:ed)?|accepted|went with|official(?:ly)?|in writing|formal(?:ly)?|executed|all set|closed at|closed)\b",
    re.I,
)
CHANGE = re.compile(
    r"\b(?:now|new|chang(?:e|ed|es)|moved?|moves|moving|increase[sd]?|rais(?:e|ed|es)|reduc(?:ed|es)|cut|lowered|extend(?:ed|s)|extension|amend(?:ed|ment|s)?|replac(?:ed|es|ing)|revis(?:ed|es)|updated?|instead|from now on|as of|going forward|"
    r"takes? over|took over|taking over|hand(?:ed|s|ing)|promoted|no longer|brought forward|pushed(?: back)?|postponed|slipped|shifted|switch(?:ed|es|ing)?|renewed|continu(?:e|es|ed|ing)|(?:take|takes|took|taken|exercis\w+) (?:up )?the option|will be (?:your|the|our) (?:new )?(?:main )?(?:contact|account)|bumped|upgraded|downgraded|reassigned|promoted|appointed|becomes|became|steps? up|prolong(?:ed|s)?|reschedul(?:ed|es)|suspend(?:ed|s)?|succeeds?|shortened|up from|down from|effective|left|leaves|leaving|joined|another (?:year|season)|later than planned|earlier than planned)\b",
    re.I,
)
HISTORIC = re.compile(
    r"\b(?:was|were|used to(?: be)?|previous(?:ly)?|former(?:ly)?|old|earlier|last (?:year|season)(?:'s)?|prior|originally|original|initially|no longer|had been|before (?:the (?:amendment|change|renewal)|that)|up from|down from|"
    r"replacing|instead of|rather than|in place of|compared (?:to|with)|versus|vs\.?|not)\s*(?:the |a |at |of |our |fee of |price of |by )*$",
    re.I,
)
PAST_SENTENCE = re.compile(
    r"\b(?:previously|formerly|used to|originally|in the past|historically|last (?:year|season)|the old (?:contract|deal|fee|terms)|prior to|before the (?:amendment|renewal|change)|until then|at the time)\b",
    re.I,
)
AFFIRM = re.compile(
    r"(?:^|\b)(?:agreed|confirmed|that works(?: for us)?|works for (?:us|me)|sounds good|happy (?:with|to go)|go ahead|let'?s (?:do it|go with)|approved|we accept|accepted|deal|perfect,? (?:let'?s|go|agreed)|"
    r"fine (?:by|with|for) (?:us|me)|all good(?: from our side| on our side)?|good to go|yes(?:,| -| to| please|\.|!)|ok(?:ay)? (?:from|by|for|with) (?:us|me|our)|ok,? (?:let'?s|go|agreed|confirmed)|we'?re (?:in|on board)|you have a deal|go for it|signed (?:copy|version|contract|and)|go\.|green light|signed(?: and)? (?:attached|returned)|please proceed)\b",
    re.I,
)
REFUSE = re.compile(
    r"\b(?:no,|not (?:yet|able|possible|sure|quite|there|happy|going)|can'?t|cannot|won'?t|doesn'?t work|does not work|too (?:high|much|low|early|late|expensive)|need to (?:think|check|discuss|talk)|let me (?:check|think|get back)|will come back|get back to you|counter|however|but|unfortunately|except|unless)\b",
    re.I,
)
QUESTION = re.compile(r"\?\s*$")

# ── status ─────────────────────────────────────────────────────────────────────────────────────

STATUS: list[tuple[str, str]] = [
    ("lost", r"lost|closed[- ]lost|walked away|fell through|went (?:to|with) (?:a )?(?:competitor|another)|rejected|declined|dead|no deal|turned us down|passed on (?:it|us)"),
    ("ended", r"ended|terminated|termination|cancell?ed|expired|lapsed|closed(?! (?:won|at|on))|completed?|finished|wrapped|over\b|discontinued|churned|former client|former|inactive|archived|not renew(?:ed|ing)|did(?:n'?t| not) renew|won'?t (?:be )?renew(?:ing)?|called off|wound down|stopped|delivered and closed"),
    ("paused", r"paused|on[- ]hold|on ice|suspended|frozen|parked|dormant|on pause|standby|stood down for now"),
    ("negotiating", r"negotiat(?:ing|ion|ions|ed)|in talks|in discussions?|proposal(?: sent)?|proposed|draft(?:ing)?|contract (?:sent|out)|out for signature|awaiting signature|pending(?: signature)?|verbal(?:ly agreed)?|pitching|pitch|quoted|under (?:negotiation|discussion)|not (?:yet )?signed|unsigned|nothing signed|term sheet|redlin(?:e|ing)"),
    ("lead", r"lead|prospect(?:ing|ive)?|new enquiry|cold|warm|qualified|discovery|early (?:stage|days)|exploring|exploratory"),
    ("active", r"active|applies|appl(?:y|ied)|in place|stands|decided|approved|agreed|in full swing|going strong|going ahead|live|running|signed|in force|won|closed[- ]won|ongoing|under contract|current|renewed|in production|in progress|under way|underway|up and running|open|resumed|back on|restarted|valid|contracted|executing|in delivery|on air|(?:paying |existing )?customer"),
]  # fmt: skip
_STATUS_RX = [(g, re.compile(rf"(?<![\w-])(?:{rx})(?![\w-])", re.I)) for g, rx in STATUS]
PIPELINE = {"lead", "negotiating"}


def status_of(text: str) -> str | None:
    """The status group a short text states ('Closed - won' -> active). Negated words come first in STATUS order."""
    if re.search(r"\bclosed[\s:/–-]*won\b", text, re.I):
        return "active"
    if re.search(r"\bclosed[\s:/–-]*lost\b", text, re.I):
        return "lost"
    if re.search(r"\b(?:not|no longer|in-?)\s?(?:active|live|running|in force|valid|under contract)\b", text, re.I):
        return "ended"
    if re.search(r"\bnot (?:on hold|paused|suspended)\b|\boff hold\b", text, re.I):
        return "active"
    for g, rx in _STATUS_RX:
        if rx.search(text):
            return g
    return None


STATUS_PROSE = re.compile(
    r"\b(?:(?:is|are|was|been|be|stays?|remains?|went|gone|goes|now|currently|officially|has been|have been|marked(?: as)?|moved to|set to|status(?: is|:)?|put|as)\s+(?:now |currently |officially |still |again |fully |finally |back )*"
    r"(?P<a>active|live|running|ongoing|closed|proposal sent|on pause|signed|in force|won|lost|closed[- ](?:won|lost)|ended|terminated|cancell?ed|expired|lapsed|paused|on[- ]hold|on ice|suspended|frozen|parked|dormant|negotiating|in (?:talks|negotiations?|discussions?)|under negotiation|out for signature|awaiting signature|"
    r"unsigned|not (?:yet )?signed|renewed|in production|under contract|completed?|finished|wrapped|called off|dead|over|resumed|inactive|discontinued|back on|in delivery|up and running|underway|under way|a (?:lead|prospect)|churned)"
    r"|(?P<b>(?:has|have|had) (?:now |just |also |finally )?(?:signed|terminated|cancell?ed|renewed|paused|lapsed|expired|ended|walked away|churned|pulled out|resumed)|fell through|walked away|went with (?:a competitor|another \w+)|"
    r"(?:we|they) (?:have )?(?:lost|won|signed|terminated|cancell?ed|paused|renewed|resumed|stopped) (?:the (?:deal|contract|account|client|agreement|project)|it|them|with|all)|"
    r"(?:chose|chosen|choosing|decided|elected) not to renew|will not (?:be )?renew(?:ing)?|won'?t (?:be )?renew(?:ing)?|not renewing|pulled the plug|pulling out|put\b[^.;]{0,70}?\bon (?:hold|ice)|terminat(?:e|es|ing) (?:the|our|this) (?:agreement|contract)|gave notice|given notice|served notice|give notice|(?:will not|won['’]t|not) continu(?:e|ing)|lifted the pause|kills? the (?:project|deal)))\b",
    re.I,
)
_EXTRA_STATUS = [
    (
        re.compile(
            r"g[ai]ven? notice|served notice|not continu|won['’]t continu|terminat|pull(?:ed|ing) (?:the plug|out)|not (?:to )?(?:be )?renew|won'?t (?:be )?renew|stopped|cancell?ed|churned|kills? the",
            re.I,
        ),
        "ended",
    ),
    (re.compile(r"lost|walked away|fell through|went with", re.I), "lost"),
    (re.compile(r"on (?:hold|ice)|paused", re.I), "paused"),
    (re.compile(r"renewed|resumed|lifted the pause|won|signed", re.I), "active"),
]


_AGAIN = re.compile(
    r"\b(?:pause|hold|break|freeze|stop) is over\b|\b(?:running|active|live|back on) again\b|\bpick(?:ed|ing|s)? (?:it |this |things |everything )?(?:back )?up again\b|"
    r"\bsigned (?:copy|version|contract|agreement|order|form)(?: is| are)? (?:attached|enclosed|returned|back)\b|\b(?:is|are) ours\b|"
    r"\b(?:please |we |can |to )(?:now )?(?:restart|resume|relaunch|carry on with)\b|\bback on track\b|\bin full swing\b|\bgoing strong\b|\b(?:no longer|not) (?:on hold|paused|suspended)\b|\boff hold\b",
    re.I,
)


def prose_status(text: str) -> tuple[int, int, str] | None:
    if m := _AGAIN.search(text):
        return (m.start(), m.end(), "active")
    for m in STATUS_PROSE.finditer(text):
        s = m.group("a") or m.group("b")
        if re.search(
            r"\b(?:will|shall|to|would|should) be$",
            text[max(0, m.start() - 10) : m.start("a") if m.group("a") else m.start()].strip(),
            re.I,
        ) or re.match(r"\s*(?:will|shall) be", m.group(0), re.I):
            continue  # "will be over on 31 December"
        if re.match(r"live|under contract|running", s, re.I) and re.match(
            r"\s+(?:on|from|through|until|till|to)\s", text[m.end() :], re.I
        ):
            continue  # "goes live on 7 June", "under contract through March" give a date
        if (
            re.match(r"signed|renewed|won", s, re.I)
            and re.match(r"\s*(?:on|in|at|by|for)\b|\s*[(:]", text[m.end() :], re.I)
            and m.group("a")
        ):
            continue  # "was signed on 28 May" is a date, not where things stand
        g = status_of(s) if m.group("a") else next((g for rx, g in _EXTRA_STATUS if rx.search(s)), status_of(s))
        if g:
            return (m.start("a") if m.group("a") else m.start("b"), m.end(), g)
    return None


# ── exclusivity, territory, role ───────────────────────────────────────────────────────────────

NONEXCLUSIVE = re.compile(
    r"\bnon[- ]?exclusiv\w*|\bnot (?:an? )?exclusiv\w*|\bno exclusivity\b|\bwithout exclusivity\b|\bexclusivity\s*[:=–-]\s*(?:no|none)\b",
    re.I,
)
EXCLUSIVE = re.compile(
    r"\bexclusiv(?:e(?! of\b| interview| content| look| clip| vat)|ely|ity)\b|\bsole (?:and exclusive|partner|licen[sc]ee|supplier|right)|\b(?:for|with|any) no other\b[^.;]{0,40}\b(?:brand|sponsor|partner|client|company|supplier|competitor)",
    re.I,
)

_REGIONS = {
    "worldwide": r"world[- ]?wide|global(?:ly)?|the (?:whole )?world|world rights|all territories|all markets",
    "uk+ie": r"(?:uk|united kingdom|great britain)\s*(?:and|&|\+|/)\s*(?:the republic of )?(?:ireland|roi|eire)|british isles",
    "uk": r"uk|u\.k\.|united kingdom|great britain",
    "ireland": r"ireland|roi",
    "europe": r"europe(?:an union)?|eu(?:/eea)?|eea|european markets",
    "dach": r"dach|german[- ]speaking (?:markets|countries|europe)|germany,? austria(?:,)? (?:and|&) switzerland",
    "nordics": r"nordics?|nordic (?:countries|markets|region)|scandinavia",
    "benelux": r"benelux|low countries",
    "iberia": r"iberia|spain (?:and|&) portugal",
    "north america": r"north america|us (?:and|&) canada|usa? & canada",
    "us": r"us|usa|u\.s\.a?\.?|united states",
    "italy": r"italy",
    "france": r"france",
    "spain": r"spain",
    "germany": r"germany",
    "poland": r"poland",
    "austria": r"austria",
    "switzerland": r"switzerland",
    "belgium": r"belgium",
    "netherlands": r"(?:the )?netherlands|holland",
    "portugal": r"portugal",
    "denmark": r"denmark",
    "sweden": r"sweden",
    "norway": r"norway",
    "finland": r"finland",
    "greece": r"greece",
    "ukraine": r"ukraine",
    "canada": r"canada",
    "australia": r"australia",
    "japan": r"japan",
    "apac": r"apac|asia[- ]pacific",
    "mena": r"mena|middle east",
    "latam": r"latam|latin america",
}
_REGION_RX = [(k, re.compile(rf"(?<![\w-])(?:{v})(?![\w-])", re.I if k not in ("us",) else 0)) for k, v in _REGIONS.items()]
TERRITORY_CUE = re.compile(
    r"\b(?:usage(?: rights)?|territor(?:y|ies)|rights (?:for|in|are|cover|to)|licen[cs]ed? (?:for|in|covers)|covers?|covering|valid in|broadcast in|distribut(?:e|ion) in|market(?:s)? cover|limited to|restricted to|(?:show|broadcast|air|distribute|use|exploit|sell)\b[^.;]{0,40}\bin|extends? to|geograph\w+)\b",
    re.I,
)


def regions(text: str) -> tuple[int, int, str] | None:
    """Normalised set of regions, longest names first, as 'a+b'."""
    taken: list[tuple[int, int, str]] = []
    for k, rx in _REGION_RX:
        for m in rx.finditer(text):
            if not any(m.start() < b and a < m.end() for a, b, _ in taken):
                taken.append((m.start(), m.end(), k))
    if not taken:
        return None
    taken.sort()
    return (taken[0][0], max(t[1] for t in taken), " + ".join(sorted({t[2] for t in taken})))


_ROLE_HEAD = (
    r"(?<![A-Za-z])(?:head|director|manager|producer|editor|lead|coordinator|officer|executive|analyst|designer|engineer|assistant|partner|founder|"
    r"president|ceo|cfo|coo|cto|cmo|counsel|accountant|controller|journalist|presenter|host|strategist|planner|researcher|photographer|videographer|specialist|administrator|bookkeeper|owner of marketing)(?![a-z])"
)
ROLE = re.compile(
    rf"(?P<r>(?:(?:senior|junior|deputy|acting|interim|executive|managing|creative|commercial|group|chief|associate|assistant|line|series|social|digital|video|content|finance|legal|sales|account|marketing|production|operations|partnerships?|post-production|studio|audio|data|people|hr|office|brand|editorial|programme|project|key)\s+){{0,3}}"
    rf"(?-i:(?:[A-Z][\w&-]+\s+){{0,3}}){_ROLE_HEAD}(?:[\s-]in[\s-]chief)?(?:\s+(?:of|for)\s+(?:the\s+)?(?:[A-Za-z&-]+)(?:\s+(?:and|&)\s+[A-Za-z-]+|\s+(?:production|partnerships|operations|content|media|sales|marketing|video|affairs|development|success))?)?)",
    re.I,
)
ROLE_CUE = re.compile(
    r"(?:,\s*(?:our |the |now |currently )?|\bis (?:now |currently )?(?:our |the |a |an )?(?:new )?|\bas (?:our |the )?(?:new )?|\bpromoted to |\bbecomes? (?:our |the )?(?:new )?|\bbecame (?:our |the )?|\bappointed (?:as )?(?:our |the )?|\bmoves? (?:in)?to (?:the )?(?:role of )?|\bmoved (?:in)?to (?:the )?(?:role of )?|\b(?:join(?:s|ed)|work(?:s|ed)) (?:us |here )?as (?:our |the |a |an )?|\b(?:stays|remains) (?:our |the )?|\bnow (?:our |the )?|\bsteps? up (?:as|to) (?:our |the )?|\btakes? on (?:the )?(?:role of )?|\brole\s*[:–-]\s*|\s\(|\s[–—-]\s)$",
    re.I,
)


def role_norm(s: str) -> str:
    words = [w for w in re.findall(r"[a-z]+", s.lower()) if w not in ("of", "the", "for", "and", "our", "a", "new")]
    return " ".join(sorted(words))


# ── qualifiers: one contract has several deliveries, several deposits ──────────────────────────

QUALIFIERS = [
    {"rough cut": r"rough[- ]?cut|first cut", "fine cut": r"fine[- ]?cut", "final": r"final(?: cut| delivery| master| version| files)?|masters?", "trailer": r"trailer", "teaser": r"teaser", "pilot": r"pilot", "script": r"scripts?", "treatment": r"treatment", "edit": r"first edit"},
    {"phase 1": r"phase (?:1|one|i)\b|first phase|stage one", "phase 2": r"phase (?:2|two|ii)\b|second phase|stage two", "phase 3": r"phase (?:3|three|iii)\b"},
    {"first": r"first (?:half|instal?lment|tranche|batch)|1st (?:instal?lment|tranche|batch)", "second": r"second (?:half|instal?lment|tranche|batch)|2nd (?:instal?lment|tranche|batch)|balance"},
]  # fmt: skip
_QUAL_RX = [{k: re.compile(rf"\b(?:{v})\b", re.I) for k, v in fam.items()} for fam in QUALIFIERS]


def qualifiers(text: str) -> frozenset[str]:
    return frozenset(f"{i}:{k}" for i, fam in enumerate(_QUAL_RX) for k, rx in fam.items() if rx.search(text))


def clash(a: frozenset[str], b: frozenset[str]) -> bool:
    """Both texts name a part (a rough cut, a first instalment) and they name different ones."""
    for i in range(len(_QUAL_RX)):
        x = {q for q in a if q.startswith(f"{i}:")}
        y = {q for q in b if q.startswith(f"{i}:")}
        if x and y and not x & y:
            return True
    return False


UNIT_SYNONYMS = {
    "ep": "episode", "eps": "episode", "instalment": "episode", "installment": "episode", "clip": "clip", "short": "clip", "reel": "clip",
    "cutdown": "clip", "vid": "video", "film": "film", "documentary": "film", "spot": "spot", "advert": "spot", "ad": "spot", "game": "match",
    "fixture": "match", "matchday": "match", "subscriber": "subscriber", "sub": "subscriber", "fan": "follower", "staffer": "person",
    "employee": "person", "colleague": "person", "camera": "camera", "photo": "photo", "image": "photo", "picture": "photo",
    "show": "episode", "programme": "episode", "program": "episode", "newsletter": "issue", "piece": "article", "story": "story", "update": "update", "issue": "issue", "edition": "issue",
}  # fmt: skip
COUNTABLE = {
    "show", "copy", "page", "session", "workshop", "concert", "logo", "placement", "minute", "shirt", "user", "venue", "location", "report",
    "episode", "clip", "video", "film", "spot", "match", "event", "post", "article", "newsletter", "issue", "photo", "interview", "trailer",
    "teaser", "stream", "broadcast", "ticket", "board", "camera", "follower", "subscriber", "listener", "viewer", "person", "crew", "podcast",
    "race", "stage", "shoot", "guide", "route", "portrait", "recap", "preview", "column", "chapter", "leg", "stop", "map", "banner", "story", "seat", "branch", "client", "deliverable", "highlight", "package", "bout", "round",
}  # fmt: skip


def unit_key(lem: str) -> str:
    return UNIT_SYNONYMS.get(lem, lem)
