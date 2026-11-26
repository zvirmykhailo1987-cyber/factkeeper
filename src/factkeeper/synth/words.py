# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""How the people of the synthetic company write: several voices, number and date habits, phrase banks.

This module knows nothing about the checker (it imports nothing from it). It is still written by the same author
as the checker, which makes the measurement circular; see "Limits" in the README.
"""

from __future__ import annotations

from datetime import date
from random import Random

MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 8: "eight", 10: "ten", 12: "twelve", 24: "twenty-four"}
TENS = {20: "twenty", 30: "thirty", 40: "forty", 50: "fifty", 60: "sixty", 70: "seventy", 80: "eighty", 90: "ninety"}


def in_words(n: int) -> str:
    if n in WORDS:
        return WORDS[n]
    small = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
    if n < 100:
        t, u = n // 10 * 10, n % 10
        return TENS.get(t, str(n)) + (f"-{small[u]}" if u else "") if t in TENS else str(n)
    return str(n)


def money(r: Random, n: int, per: str | None, style: str = "any") -> str:
    """An amount as somebody would type it. ``per``: year, month, total, episode or None."""
    k = n / 1000
    whole = n % 1000 == 0
    short = f"{k:g}k" if n >= 1000 and k * 10 == int(k * 10) else f"{n:,}"
    forms = {
        "formal": [f"EUR {n:,}.00", f"EUR {n:,}", f"€{n:,}", f"EUR {n:,}".replace(",", "."), f"€ {n:,}"],
        "email": [
            f"€{short}",
            f"{short} EUR",
            f"€{n:,}",
            f"{n:,} euros",
            f"{short}" if n >= 10000 and whole else f"€{short}",
            f"EUR {short}",
            f"{n:,} €".replace(",", " "),
        ],
        "notes": [short if whole else f"€{n:,}", f"€{short}", f"{short} €", f"EUR {n}", f"{n:,}€".replace(",", ".")],
        "page": [
            f"€{n:,}",
            f"€{short}",
            f"EUR {n:,}",
            f"{n:,} EUR",
            f"€ {n:,}",
            f"{n:,} €".replace(",", " "),
            f"€{n:,}".replace(",", "."),
        ],
    }
    out = r.choice(forms.get(style, [x for v in forms.values() for x in v]))
    if style == "formal" and per and r.random() < 0.5:
        return f"{out} {({'year': 'per annum', 'month': 'per month', 'total': 'in total', 'episode': 'per episode'})[per]}"
    tails = {
        "year": [" per year", " a year", " p.a.", "/year", " per annum", " annually"],
        "month": [" per month", " a month", "/mo", "/month", " monthly", " pcm"],
        "total": [" in total", " all in", " total", ""],
        "episode": [" per episode", " an episode", "/ep"],
    }
    if per:
        out += r.choice(tails[per])
    return out


def day(r: Random, d: date, style: str = "any", year: bool = True) -> str:
    m, mm = MONTHS[d.month - 1], MONTHS[d.month - 1][:3]
    suf = "th" if 10 <= d.day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(d.day % 10, "th")
    full = [
        f"{d.day} {m} {d.year}",
        f"{m} {d.day}, {d.year}",
        d.isoformat(),
        f"{d.day:02d}/{d.month:02d}/{d.year}",
        f"{d.day}.{d.month}.{d.year}",
        f"{d.day} {mm} {d.year}",
        f"{d.day}{suf} {m} {d.year}",
        f"{d.day} {mm} {d.year % 100}",
    ]
    formal = [f"{d.day} {m} {d.year}", f"{m} {d.day}, {d.year}", f"the {d.day}{suf} day of {m} {d.year}"]
    loose = [f"{d.day} {m}", f"{d.day} {mm}", f"{m} {d.day}{suf}", f"the {d.day}{suf} of {m}", f"{mm} {d.day}"]
    if style == "formal":
        return r.choice(formal)
    if style == "iso":
        return d.isoformat()
    if not year:
        return r.choice(loose)
    return r.choice(full)


def month(r: Random, d: date) -> str:
    return r.choice([f"{MONTHS[d.month - 1]} {d.year}", f"{MONTHS[d.month - 1][:3]} {d.year}"])


def first(name: str) -> str:
    return name.split()[0]


# ── page prose: {v} is the value, {d} the deal, {c} the client ─────────────────────────────────

PAGE = {
    "value": ["The contract is worth {v}.", "They pay us {v}.", "Agreed fee: {v}", "We charge {v} for it.", "Contract value: {v}", "Fee: {v}", "It brings in {v}.", "The price we settled on is {v}.", "Retainer of {v}.", "Billing: {v}"],
    "end": ["The agreement runs until {v}.", "Contract end: {v}", "It expires on {v}.", "We are under contract through {v}.", "Ends {v}", "Expiry date: {v}", "The current term finishes on {v}.", "Valid until {v}"],
    "start": ["Work started on {v}.", "Start date: {v}", "The engagement began on {v}.", "In force since {v}.", "Starts {v}", "It kicked off on {v}.", "Effective from {v}"],
    "notice": ["Either side can walk away with {v} notice.", "Notice period: {v}", "Termination needs {v} of notice.", "Notice: {v}", "To cancel, {v} written notice is required."],
    "payment_terms": ["Payment terms: {v}", "Invoices are due {v} after they are issued.", "They pay within {v} of invoice.", "Invoices are payable within {v}.", "Payment: {v}"],
    "owner": ["{v} looks after this account.", "Owner: {v}", "Account manager: {v}", "Our lead is {v}.", "On our side {v} is responsible.", "{v} runs it.", "Account lead - {v}", "Handled by {v}."],
    "contact": ["Main contact: {v}", "Our contact there is {v}.", "Speak to {v} for anything contractual.", "Client contact: {v}", "{v} is our point of contact.", "Day-to-day contact is {v}."],
    "status": ["Status: {v}", "The deal is {v}.", "Currently {v}", "It is {v} at the moment.", "Stage: {v}"],
    "count": ["We deliver {v} under this contract.", "Scope: {v}", "The package covers {v}.", "Deliverables: {v}", "{v} are included."],
    "launch": ["First episode airs on {v}.", "Launch: {v}", "It goes live on {v}.", "Premiere planned for {v}.", "Launch date: {v}"],
    "delivery": ["Final delivery is due on {v}.", "Delivery: {v}", "We hand over the masters by {v}.", "Deadline for delivery: {v}", "The last files are due {v}."],
    "commission": ["Our commission is {v}.", "Revenue share: {v}", "We keep {v} of net revenue.", "Commission: {v}"],
    "exclusivity": ["The rights are {v}.", "Exclusivity: {v}", "It is a {v} arrangement."],
    "territory": ["Territory: {v}", "Rights cover {v}.", "Licensed for {v}."],
    "kill_fee": ["There is a kill fee of {v}.", "Cancellation fee: {v}", "If they cancel, they owe a {v} cancellation fee."],
    "deposit": ["A deposit of {v} was due on signature.", "Deposit: {v}", "They paid {v} upfront."],
    "discount": ["They get a {v} discount on the rate card.", "Discount: {v}", "We gave them {v} off list."],
    "bonus": ["There is a success bonus of {v}.", "Bonus: {v}"],
    "producer": ["Producer: {v}", "{v} is the producer.", "Produced by {v}."],
    "signed": ["Signed on {v}.", "Signature date: {v}", "The contract was signed on {v}."],
    "role": ["{v}"],
}  # fmt: skip

LABELS = {
    "value": ["Fee", "Contract value", "Value", "Annual fee", "Price", "Amount"], "end": ["End", "End date", "Expires", "Until", "Contract end", "Expiry"],
    "start": ["Start", "Start date", "From", "Begins", "Effective"], "notice": ["Notice", "Notice period"], "payment_terms": ["Payment terms", "Payment", "Pays within", "Terms of payment"],
    "owner": ["Owner", "Account manager", "Lead", "AM", "Our lead", "Responsible"], "contact": ["Contact", "Client contact", "Main contact", "Their side", "Point of contact"],
    "status": ["Status", "Stage", "State"], "count": ["Scope", "Deliverables", "Package"], "launch": ["Launch", "Air date", "Premiere", "Go-live"], "delivery": ["Delivery", "Final delivery", "Deadline"],
    "commission": ["Commission", "Rev share", "Revenue share"], "exclusivity": ["Exclusivity"], "territory": ["Territory", "Territories"], "kill_fee": ["Kill fee", "Cancellation fee"],
    "deposit": ["Deposit", "Upfront"], "discount": ["Discount"], "bonus": ["Bonus", "Success bonus"], "producer": ["Producer"], "signed": ["Signed", "Signed on", "Signature date"],
}  # fmt: skip

STATUS_WORDS = {
    "active": ["active", "live", "running", "signed and running", "under contract", "ongoing"],
    "paused": ["on hold", "paused", "on ice"],
    "ended": ["terminated", "ended", "cancelled", "closed"],
    "negotiating": ["in negotiation", "negotiating", "proposal sent"],
}

# ── e-mail voices. Each voice: greeting, sign-off, phrases per kind of news ─────────────────────

VOICES = {
    "terse": {"hi": ["{n},", "", "{n} -"], "bye": ["{me}", "- {me}", "Best\n{me}"]},
    "warm": {
        "hi": ["Hi {n},", "Hello {n},\n\nhope you had a good weekend."],
        "bye": ["All the best,\n{me}", "Speak soon,\n{me}", "Cheers,\n{me}"],
    },
    "formal": {
        "hi": ["Dear {n},", "Dear {n},\n\nthank you for your time on the phone."],
        "bye": ["Kind regards,\n{me}", "Yours sincerely,\n{me}"],
    },
    "casual": {"hi": ["hey {n},", "Hey {n}!", "{n}, quick one."], "bye": ["cheers\n{me}", "thx\n{me}", "Thanks!\n{me}"]},
    "second": {
        "hi": ["Hello {n},", "Good morning {n},"],
        "bye": ["Best regards\n{me}", "Regards,\n{me}"],
    },  # not a native speaker
}

NEWS = {
    "value": {
        "terse": ["Fee goes to {new} from {eff}. Signed.", "{c}: {new} now, was {old}. Amendment is in the folder.", "New fee {new} (old: {old}), agreed with {n2}."],
        "warm": ["Good news - they agreed to the new fee! From {eff} it will be {new} instead of {old}.", "we have just confirmed the uplift with {c}: the fee moves from {old} to {new} as of {eff}."],
        "formal": ["We confirm that, with effect from {eff}, the fee for {d} is increased from {old} to {new}.", "Further to our call, please note that the agreed remuneration for {d} is now {new}."],
        "casual": ["so {c} signed off on {new} for {d}, up from {old}. starts {eff}", "{d} is now {new} - they said yes this morning"],
        "second": ["we have agreed with {c} the new price, it is {new} starting from {eff}, before it was {old}.", "I confirm you the fee of {d} is changed from {old} to {new}."],
    },
    "end": {
        "terse": ["{d} extended to {new}. Confirmed in writing.", "New end date {new}, confirmed by {c}."],
        "warm": ["lovely news from {c}: they confirmed the extension, so {d} now runs until {new}.", "{c} agreed to keep going - the agreement is extended through {new}."],
        "formal": ["This is to confirm that the term of {d} has been extended until {new}.", "The parties have agreed that {d} shall now expire on {new} rather than {old}."],
        "casual": ["{c} extended! {d} now goes until {new} (was {old})", "extension signed, {d} runs through {new}"],
        "second": ["the contract of {d} was prolonged, the new end date is {new}, they confirmed it today.", "I confirm that {d} is extended until {new} instead of {old}."],
    },
    "owner": {
        "terse": ["{new} takes over {d} from {old}, effective {eff}.", "{d}: {new} replaces {old} as account manager."],
        "warm": ["from {eff} {new} will be looking after {d}. {old} hands everything over this week.", "I am handing {d} over to {new} - please give them a warm welcome."],
        "formal": ["Please note that, as of {eff}, {new} is responsible for {d}, taking over from {old}.", "We would inform you that {new} has been appointed account manager for {d}."],
        "casual": ["{new} is picking up {d} from {old} starting {eff}", "{d} is with {new} now, {old} moved to other stuff"],
        "second": ["for {d} the new account manager is {new}, {old} will not follow it anymore.", "{new} takes over {d} from {old} starting {eff}."],
    },
    "contact": {
        "terse": ["{old} has left {c}. Contact is now {new}.", "New contact at {c}: {new}."],
        "warm": ["{old} has moved on from {c}, so our point of contact from now on is {new}.", "just to let you know {new} is our new contact at {c}; {old} left at the end of last month."],
        "formal": ["Please be informed that {old} is no longer with {c}. {new} is now your main contact.", "{new} will replace {old} as our main contact at {c}."],
        "casual": ["heads up, {old} left {c}. talk to {new} from now on", "{new} is now the contact at {c} (instead of {old})"],
        "second": ["{old} left the company, the new contact of {c} is {new}.", "in {c} our contact is now {new}, not {old}."],
    },
    "count": {
        "terse": ["Scope for {d} is now {new} (was {old}). Agreed with {n2}.", "{d}: {new} instead of {old}. Confirmed."],
        "warm": ["we agreed with {c} to go from {old} to {new} for {d}, same fee.", "{c} confirmed the bigger package: {new} instead of {old}."],
        "formal": ["We confirm the revised scope of {d}: {new} in place of {old}.", "It has been agreed that {d} will comprise {new}."],
        "casual": ["{d} is {new} now, not {old} - {n2} confirmed", "ok so agreed on {new} for {d} (we had {old})"],
        "second": ["the client confirmed, {d} will have {new} and not {old}.", "we agreed {new} for {d}, before it was {old}."],
    },
    "payment_terms": {
        "terse": ["{c} moves to {new} payment terms, from {old}. Agreed.", "Payment terms for {d} now {new}."],
        "warm": ["finance on their side asked nicely and we agreed: payment terms go from {old} to {new}.", "we agreed to change payment for {d}: {new} after invoice instead of {old}."],
        "formal": ["It is agreed that invoices under {d} are payable within {new} (previously {old}).", "We confirm the amended payment terms for {d}: {new} from receipt of invoice."],
        "casual": ["payment on {d} is now {new}, we agreed it with their finance (was {old})", "agreed {new} payment terms w/ {c}"],
        "second": ["for the payments of {d} we agreed {new} from invoice, before was {old}.", "payment terms of {d} are changed from {old} to {new}."],
    },
    "launch": {
        "terse": ["{d} launch moved to {new}. Confirmed.", "{d}: launch is now {new} (was {old})."],
        "warm": ["the team agreed to push the launch of {d} from {old} to {new} so we have time for the edit.", "we confirmed with {c} that {d} now launches on {new}."],
        "formal": ["Please note that the launch of {d} has been rescheduled to {new}; this has been confirmed by {c}.", "The launch date of {d} has been moved from {old} to {new}."],
        "casual": ["{d} now goes live {new}, not {old}. all agreed", "pushed the {d} launch to {new} - {c} is fine with it"],
        "second": ["the launch of {d} is postponed, new date is {new}, the client confirmed.", "we agreed to move the launch of {d} from {old} to {new}."],
    },
    "delivery": {
        "terse": ["Final delivery for {d} is now {new}. Agreed.", "{d} delivery moved from {old} to {new}."],
        "warm": ["{c} confirmed they are happy to get the final files on {new} instead of {old}.", "we agreed a new deadline for {d}: delivery on {new}."],
        "formal": ["The final delivery date for {d} has been amended to {new}.", "We confirm the revised delivery deadline of {new} for {d}, previously {old}."],
        "casual": ["delivery for {d} slipped to {new}, {c} said ok", "new deadline on {d}: {new} (was {old}), agreed"],
        "second": ["the delivery of {d} is moved to {new}, confirmed from the client.", "we deliver {d} on {new} and not on {old}, it is agreed."],
    },
    "status:paused": {
        "terse": ["{d} is on hold as of today.", "{c} paused {d}."],
        "warm": ["sadly {c} have asked us to pause and we agreed, so {d} is on hold until further notice.", "quick update: we have put {d} on hold after the call with {c}."],
        "formal": ["Please note that {d} has been suspended with immediate effect.", "We confirm that {d} is paused as of today."],
        "casual": ["{d} is on ice for now, confirmed with {c}", "{c} put {d} on hold, pls stop bookings"],
        "second": ["{d} is paused from today, the client confirmed.", "I inform you {d} is on hold."],
    },
    "status:ended": {
        "terse": ["{c} terminated {d}. Notice received.", "{d} is cancelled, letter attached."],
        "warm": ["unfortunately {c} gave notice today and the contract for {d} is terminated.", "bad news, {c} have decided not to renew and {d} has ended."],
        "formal": ["We hereby confirm the termination of the agreement; {d} has ended.", "Please note that {d} has been terminated by {c}."],
        "casual": ["{c} pulled the plug on {d}", "so {d} is cancelled, they sent the letter today"],
        "second": ["{c} has terminated the contract, {d} is ended.", "I must inform that {d} is cancelled from the client."],
    },
}  # fmt: skip

# talk that must not change anything
OFFERS = {
    "value": ["Would you consider {x} for {d} if we commit for longer?", "We were thinking of something closer to {x} for {d}, what do you think?", "Our ballpark for {d} next season would be {x}, nothing decided yet.", "They asked for {x} on {d}. We said we would think about it.", "I floated {x} for {d} but they want to discuss it internally.", "If we add two more shoots, {d} could go up to {x}."],
    "end": ["They might want to extend {d} until {x}, to be discussed.", "Could we stretch {d} to {x}? No decision yet.", "Maybe we run {d} until {x}, I will ask."],
    "count": ["They would like {x} for {d} instead, not agreed yet.", "Could we do {x} on {d}? Let me know what that would cost."],
    "payment_terms": ["Their finance asked whether {x} would be possible for {d}. We have not agreed to anything.", "They are pushing for {x} payment on {d}; I said no for now."],
    "owner": ["Should we maybe move {d} to {x} next quarter? Just an idea."],
}  # fmt: skip
CHATTER = [
    "The rushes from Saturday look great, thanks to the crew.", "Can someone book the van for the weekend shoot?", "The edit suite is busy until lunch.", "Please send me the logos in vector format.",
    "Travel is booked, hotel details to follow.", "I will be out on Friday afternoon.", "The client loved the trailer.", "We need new batteries for the radio mics.", "Thanks for joining the call at short notice.",
    "Do we have clearance for the music?", "The weather looks bad, let's keep plan B ready.", "Happy to jump on a call if easier.",
]  # fmt: skip

# ── meeting notes ──────────────────────────────────────────────────────────────────────────────

MINUTES = {
    "value": ["{c}: fee agreed at {new} from {eff} (was {old})", "Agreed: {d} goes from {old} to {new}", "{d} - new fee {new}, confirmed by {n2}", "Decision: accept {new} for {d}, up from {old}"],
    "end": ["{d}: extended until {new}, agreed", "Agreed to extend {d} from {old} to {new}", "{c} confirmed extension of {d} through {new}"],
    "owner": ["{new} takes over {d} from {old}", "{d}: owner {old} -> {new} from {eff}", "{old} hands {d} over to {new}", "Decided: {new} runs {d} from now on"],
    "contact": ["{c}: new contact is {new}, {old} has left", "{new} replaces {old} as contact at {c}"],
    "count": ["{d}: scope now {new} instead of {old}, agreed with client", "Agreed {new} for {d} (before: {old})"],
    "payment_terms": ["{d}: payment terms {old} -> {new}, agreed with their finance", "Agreed: {c} pays {d} within {new} from now on"],
    "launch": ["{d}: launch moved from {old} to {new}, confirmed", "New launch date for {d}: {new}, agreed"],
    "delivery": ["{d}: delivery now {new} (was {old}), agreed", "Delivery of {d} moved from {old} to {new}, client confirmed"],
    "status:paused": ["{d} is on hold, agreed with {c}", "{c} - {d} paused as of today"],
    "status:ended": ["{c} gave notice, {d} is terminated", "{d} cancelled by {c}, confirmed"],
}  # fmt: skip

DECISIONS = [
    ("Move the Friday highlights show to a Thursday evening slot", "the Friday highlights show moves to a Thursday evening slot"),
    ("Stop producing printed match programmes after the winter season", "we stop producing printed match programmes after the winter season"),
    ("Use a single shared calendar for all shoots and edit bookings", "all shoots and edit bookings go into a single shared calendar"),
    ("Hire two freelance camera operators for the spring fixtures", "two freelance camera operators are hired for the spring fixtures"),
    ("Archive raw footage for three years and then delete it", "raw footage is archived for three years and then deleted"),
    ("Pilot a women's football newsletter in English and Italian", "pilot a women's football newsletter in English and Italian"),
    ("Replace the old podcast studio microphones before summer", "the old podcast studio microphones get replaced before summer"),
    ("Ask every client for a written brief before quoting", "we ask every client for a written brief before quoting"),
    ("Open a second edit suite in the north office", "open a second edit suite in the north office"),
    ("Cap weekend shoots at two per crew member each month", "weekend shoots are capped at two per crew member each month"),
]  # fmt: skip
DECIDED = [
    "Decided: {t}. {by} signed off.",
    "Decision - {t} ({by}).",
    "We agreed that {t}. {by} approved.",
    "{by} decided that {t}.",
    "Resolved: {t}, approved by {by}.",
]
REVERSED = [
    "We are reversing the decision to {v}.",
    "The decision that {t} is dropped.",
    "Overturned: {t}. We go back to how it was.",
]

STAFF = [
    ("Ana Kovar", "Managing Director"),
    ("Jonas Keller", "Head of Production"),
    ("Mara Bellini", "Senior Account Director"),
    ("Tomas Reyes", "Partnerships Manager"),
    ("Ines Duarte", "Executive Producer"),
    ("Piotr Zielak", "Finance Manager"),
    ("Leila Haddad", "Social Media Lead"),
    ("Owen Brightwell", "Podcast Producer"),
    ("Nadia Verhoeven", "Legal Counsel"),
    ("Samir Okafor", "Account Manager"),
]
ROLE_UPS = [("Head of Content", 0), ("Commercial Director", 1), ("Head of Partnerships", 2), ("Creative Director", 3)]

ORGS = [
    ("Northgate Athletics", "athletics club"),
    ("Halvorsen Cup", "ski tournament"),
    ("Veltrino Cycling", "cycling team"),
    ("Brackwater Rowing", "rowing federation"),
    ("Castellan FC", "football club"),
    ("Ostrava Hoops", "basketball league"),
    ("Pinecrest Swim League", "swimming league"),
    ("Lumen Energy Drinks", "sponsor brand"),
    ("Kestrel Footwear", "sponsor brand"),
    ("Aldermoor Racing", "motorsport team"),
    ("Tessaro Volley", "volleyball club"),
    ("Wexcombe Marathon", "road race"),
    ("Fjordline Sailing", "sailing series"),
    ("Granata Tennis Academy", "tennis school"),
]
CONTACTS = [
    "Helena Strand",
    "Marco Fontana",
    "Julia Petrov",
    "Diego Salas",
    "Emma Lindqvist",
    "Karim Benali",
    "Sofia Marchetti",
    "Lukas Brandt",
    "Priya Raman",
    "Oskar Nyberg",
    "Chiara Donati",
    "Wout Janssens",
    "Agnes Kowal",
    "Rhys Calloway",
    "Yara Mansour",
    "Bastian Roth",
    "Elif Demir",
    "Noel Fabre",
    "Greta Holm",
    "Ivan Markov",
    "Paloma Vega",
    "Stefan Ilic",
    "Tessa Quinn",
    "Hugo Laurent",
    "Mirela Stan",
    "Kofi Mensah",
    "Anouk Visser",
    "Dario Conti",
]
DEALS = [
    ("Docuseries", "episode", (6, 12), "total", (60, 180)),
    ("Podcast", "episode", (12, 40), "month", (3, 9)),
    ("Social Retainer", "post", (80, 240), "month", (4, 12)),
    ("Highlights Package", "match", (18, 40), "year", (36, 120)),
    ("Matchday Live", "event", (10, 30), "year", (48, 160)),
    ("Newsletter", "issue", (12, 52), "year", (12, 30)),
    ("Brand Film", "film", (1, 4), "total", (20, 70)),
    ("Training Clips", "video", (20, 60), "year", (15, 48)),
]
UNITS = {
    "episode": ["{n} episodes", "{w} episodes", "{n} eps"],
    "post": ["{n} posts", "{n} social posts"],
    "match": ["{n} matches", "{n} fixtures"],
    "event": ["{n} events", "{n} live events"],
    "issue": ["{n} issues", "{n} editions"],
    "film": ["{n} films", "{w} films"],
    "video": ["{n} videos", "{n} short videos"],
}
TERRITORIES = ["worldwide", "Europe", "UK and Ireland", "DACH", "the Nordics", "Italy", "Benelux"]


def count(r: Random, unit: str, n: int) -> str:
    t = r.choice(UNITS[unit]).format(n=n, w=in_words(n))
    return t.rstrip("s") if n == 1 and not t.endswith("eps") else t


def duration(r: Random, days: int, style: str = "any") -> str:
    if style == "formal" and days in (30, 60, 90):
        return r.choice([f"{in_words(days)} ({days}) days", f"{days} days"])
    if days == 90 and r.random() < 0.35:
        return r.choice(["three months", "3 months"])
    if days == 14 and r.random() < 0.4:
        return "two weeks"
    return f"{days} days"
