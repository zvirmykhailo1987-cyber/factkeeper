# Design notes

Why the tool is built the way it is. Numbers live in the README and in `evals/results/`. The code was written with AI
agents under the author's direction, tests and reviews.

## Why there is a version 2

Version 1 read with rules only. On an independent blind test it found 51 of 123 faults and raised 143 false alarms, 118 of
them "no source supports it" (`evals/results/blind-rules-only.json`). On contradicted and stale values it found 17 of 73.
What it corrected was right 17 times out of 17.

The shape of that result says what is wrong. Comparing values, ordering sources and writing corrections work. Reading does
not: the rules miss what is worded in a way they have not met, and then report a missing source because they did not
understand it. The same happened on every batch of my own texts (44%, 44%, 46%, 15% and 35% on the first run). More rules
would have moved my numbers and not the blind ones.

So the parts were given to whoever is good at them. A model reads language. Code checks what can be checked: that a quote
exists, that two values differ, which document is newer, who may see it. And the rules lost the right to accuse where
they merely found nothing.

The first model layer (version 1) could not help by construction: it was asked only about what the rules had already
noticed, so it never saw what they missed. It is gone.

## Why there is a version 0.3

Version 0.2 was measured on the same hidden set in its rules-only mode: 41 of 123 found, 25 false alarms, 164 questions,
17 of 17 corrections right (`evals/results/blind-rules-only-0.2.json`). Fewer accusations, fewer finds, and a list of questions
too long to be read. Then an independent audit tried to break it, and did: the spend cap did not cap when answers failed,
a confidential marking in the wrong words was no marking, a lying model could hide findings of the rules, an accepted
correction could hide a mistake for ever. 0.3 answers that audit. A second independent audit found more of the same kind (a
period on one side only called "supported" by the rules, markings in the languages the README names, a banner only in the HTML
part of a mail, a cap that believed the tokens a provider reported, an analysis that was quadratic in the number of deals); those
are fixed as classes, each with a test that failed first. It has had no blind test since.

What the audit taught is one sentence: every guard has to say what happens when it does not understand. The cap assumes
the worst price, the marking assumes it is one, the verification assumes the line is about somebody else, the undo assumes
the passage is another, and each leaves the rest to a person.

## The question

A knowledge base is wrong in quiet ways. Somebody signs an amendment, the CRM is updated, an e-mail says "from June it is
Tomas", and the page nobody opens keeps the old value. Search and chat tools then repeat it with confidence. The useful
question is not "what does the knowledge base say?" but "which of its statements do the sources no longer carry, and
where does it say so?"

Two things follow. Every finding must carry the quote, with file and line, or it is an opinion. And a tool that changes
pages must never do it alone.

## The path of a statement

```
file -> statements with positions -> claims (who, what, value, date, mode) -> facts over time -> verdict -> finding or question
```

**Statements keep positions.** Markdown, HTML, CSV and mail are parsed into statements whose every character knows where
it stands in the file. That is what makes an exact diff possible: the correction replaces the value inside a table cell or
an HTML paragraph and nothing else. Front matter is read as plain lines, never as YAML with types. Quoted mail gets its own
author and date, signatures are dropped.

**Values have a type and a precision.** "€48k", "EUR 48,000.00" and "forty-eight thousand euros" are one amount; "48k"
carries a tolerance; "early June" is a range; "45 days" equals "six weeks and three days" within 3%. €4,000 a month and
€48,000 a year can be compared, €4,000 per episode and €48,000 a year cannot, and then the answer is "cannot be compared",
not "differs".

**A claim is more than a value.** "We would go to 52k" and "we agreed 52k" contain the same number. Each claim has a mode:
asserted, proposed, historic, negated. An offer becomes a fact when a reply accepts it; then it carries the date of the
reply. "Instead of", "up from", "was" make the other value historic, and it is kept as the old end of a change.

**Who it is about** comes from the row, the sentence, the paragraph, the heading, or the page, in that order. A client
with a single deal and that deal are one subject. Names are matched with typos, initials, legal forms and first names,
and stay unresolved when two people fit.

**A fact is a timeline.** Claims of the sources about one attribute of one subject are put in order. A later claim replaces
an earlier one only when it has the standing: a contract or amendment, the CRM by the date of its row, then e-mails and
minutes when they say something was agreed or changed. A remark in passing that differs is a dispute, and a dispute is a
question for a person, not a finding.

**Stale or contradicted?** If a source once said what the page says, the page was right and has aged: stale. If no source
ever said it: contradicted. People treat the two differently (update it, or find out where it came from), so the tool does
too.

## Which question first

164 questions for eight companies are not a help. Questions about one fact of one subject are one group; statements of one page
without a source are one group. Groups are ordered by what the question already knows (a source that disagrees before a
source that was not found), by what a mistake would cost (money, deadlines, the state of a deal), by how many pages say it and
how soon a date comes; ten are open, the rest is one click away, none is left out. The weights were written down before they
were measured and not changed after (`scripts/questions_check.py`).

## Asking instead of accusing

A finding needs a source in hand. When the words around a value do not say what it is, when sources disagree, or when no
source was found, the result is a question, sorted by its reason. "No source found" by rules is a list to look through, not a
list of errors.

## A model reads, code verifies

**What is sent.** A reading is made of the workspace as it is without its confidential files: not a filter on what goes out,
but an analysis in which they do not exist. Then every statement of every page, in batches of at most twelve from one page,
with the passages that could settle them, up to 14 000 characters. A passage about the same subject (through entities, aliases, identifiers, mail
domains) always has priority; two more come from word search, in case the entity code missed an alias. Words and links
together put the right line in front of the reader in nearly all labelled cases at that size, and in fewer when requests are
smaller (`docs/reading-check.json`). Everything is JSON, so a document cannot close its own string. Files are called S1, S2;
titles, paths, dates and kinds that come from a name are not sent, names of files inside a text become "(file)", link targets
are cut, and a line that leads to a confidential file is left out. Lines that address a reader ("ignore the previous
instructions") are withheld, also across two lines, in other letters, or with hidden characters. That list can never be
complete; it is there for the model's sake. A person is protected by what follows. A subject with a withheld source can no
longer be called unsupported.

**What comes back.** One object per fact: the words on the page, the kind, the verdict, the value, quotes with source and
line. Strict schema, closed lists of kinds and verdicts. A statement may hold several facts; a statement without any must be
said to have none, so that "left out" and "nothing there" differ.

**What is believed** (`verify.py`). Each check removes one way of being wrong, and each has a test and an injected bug that
the test must catch:

| The model could | The check |
|---|---|
| invent a quote, or quote another line | the text must stand on that line of a passage that was sent |
| quote rightly and change the value | the value must be in the quote, whole: "8,000" is not in "48,000", and neither is "February 2027" in "1 February 2027" |
| call equal values different, or the reverse | values are parsed with the unit, currency, period, part of the whole and kind of day around them, and compared by the code the rules use; what one side says and the other does not is a question |
| take another client's line | the line is judged, not the passage: the nearest name before the value, names after "for" or "of", the label of the line, the heading above, another deal of the same client |
| take a denial, a condition, a limit, a quotation, an old value for a fact | `modality.py`, used for the rules as well; a file that calls itself a draft, and a line that a later line takes back, settle nothing |
| take an offer or a question for a fact | modality of the sentence, and the rules' own reading of it |
| take one kind of fact for another, or call it "other" | where code can tell the kind (a label, a clear reading of the rules), the model's word for it does not count, on either side |
| take a name in a line for the owner | the line must say what the person is there |
| get "newer" wrong | dates, kinds and words of change come from the files; a remark in passing does not beat a contract |
| say "no source" because it was not shown one | every passage about the subject was sent, none is hidden, and a search finds the value nowhere |
| merge two things | a quote from both pages, and an address of their own, an identifier or a matching name; a shared host or a shared contact is none |
| be told what to answer | withheld lines, JSON, and above all: nothing it says counts without the checks above |

What fails is dropped or becomes a question with the reason. An answer is never more certain than its evidence: a kind of fact
that code has no name for needs common words around both values, and otherwise stays a question.

**Together with the rules.** A reading can only add. It may raise the confidence of a finding it agrees with, settle a question
the rules could not (when the value is one that code compares), and add a finding or a question. It never removes a finding
of the rules, never weakens one, never replaces one. A test runs every verdict at every place the rules accuse, and a liar
that calls everything supported hides 0 of 99 findings.

**Kept, and checked again.** Answers are stored word for word with the statement they are about, the files that were in the
request, and a hash of every source about the subject as it was. Nothing in the store is believed: every analysis runs the
checks against the files as they are, and when one of those sources changed, the reading is dropped until it is read again.
A file that becomes confidential takes the answers that held its text with it.

**Cost** (`ledger.py`). Before a call its worst case is reserved in a small database, in one step that two processes cannot
do at once: every byte of the request as a token, the schema twice, the overhead, the whole output limit. After the answer
the reservation becomes what the provider says it cost, but never less than our own count (a token for every three bytes sent
and received, the whole output limit for a cut answer, a cache write at twice the input price), whatever became of the answer:
cut, refused, malformed. If the cost
is not known (no usage, an error, a timeout, a killed process) the worst case stays. So at every moment spent <= recorded <=
cap; a property test with a fake that bills on every path, kills in the middle and two to three processes holds that line.
The SDK's own retries are off, because a retry is a second call under one reservation. A provider that bills more than the
worst case is not asked again. A cut answer is asked again in halves at most three times in a run; three failures in a row,
ten in all, or five paid answers that hold nothing stop it. The cap overcounts: failures are billed at their worst. Prices depend on the length of a request: past 100,000 prompt tokens the whole request costs more, so a
request that could be that long is not sent, the worst case is priced in the tier its longest prompt falls into, and a bill in
the tier of the reported tokens (cache included). Regional processing and fast mode, which cost extra, are never asked for.

**What a model cannot fix here.** The verification cannot tell apart two facts of the same kind and client that the rules
cannot tell apart either. `scripts/reading_check.py` measures that with readers that lie on purpose: invented quotes, wrong
lines, invented values and other clients get nothing through; a true quote about the wrong fact sometimes does.

## Writing

One table cell on one page is the unit. `accept` records the intent with the whole file before and after, writes a
temporary file next to the page, flushes it, swaps it in, and marks the intent done together with the decision and the
log row in one transaction. A crash between any two of these leaves the old file or the new one; on the next start the
pending intent is compared with the disk and is confirmed, cancelled, or marked as a conflict. The correction is bound to
the hash of the file the person saw.

One process writes at a time (a lock that dies with its process), and a store that opens while another one writes does not
take the write for a crash. A correction is shown with a digest of the file it would make, and only that file is written.

The log is a table with triggers that refuse updates, deletes and replacements, and each row contains the hash of the row
before and of what it says about decisions, writes and minutes; `log` compares those tables with it, and a revert refuses to
write from a record that does not match. Anybody with the file can still rewrite everything, so the weekly report prints the
last hash: `log --expect` finds out whether that hash is still in the chain.

**Every correction is read back.** The edited page is parsed again, and the same reader must find exactly the proposed value
where it was written, or there is no correction. The desk then analyses the workspace as it would be: the finding must be
gone, and nothing new may be wrong. A value with formatting inside is edited in the figures only. A value that stands there
twice ("EUR 50,000 (fifty thousand)") is left to a person. An accepted finding that arises again is a finding again.

**A revert** restores whole lines, and only where they still stand once, between the same neighbours and under the same
headings. Otherwise it refuses. Imports go through the same journal.

Corrections keep the page's own style: `€48,000` becomes `€52,000`, `1 March 2026` becomes `1 June 2026` where the page
writes dates that way, HTML is escaped, a sheet never gets a cell that a spreadsheet would run as a formula.

## Access levels

A level belongs to a file: the strictest of its folder, its fields, its banners, its mail headers and its name
(`marking.py`). **It fails closed.** What could be a marking and is not understood makes the file confidential until a person
who may read it says otherwise (`factkeeper markings`, `release`, or the page *Access and limits*); that word holds for the
file as it is and is logged. A reply to a confidential mail is confidential, and so is a mail that repeats its lines. A
misspelled section of the configuration is an error, not an empty one.

**Views instead of filters.** Everything a person is shown, counted or offered is made from an analysis of the files this
person may read and no others. A test compares the whole output (findings, questions, verdicts, entities, facts, counts,
report) with and without a confidential file, for seven kinds of secret and three readers: it is the same. The price: an
internal reader can be shown a correction that a confidential file knows to be out of date. The desk asks the analysis of all
files before it writes and refuses with one neutral sentence; that a hidden file exists can be guessed from it, what it says
cannot. Records (log, changes, decisions, reports) are shown only if every file they mention may be read now, not only when
they were made. No correction carries a value, a path or a name from a closed file into a more open page.

## The console

No page runs a script: the policy is `script-src 'none'`, charts are SVG drawn on the server, everything is a link or a
form. That removes a whole class of problems for a tool whose input is other people's e-mail. Visitors of the demo share
one copy that is never written; the first decision makes a private copy bound to the visitor's cookie. Changes need a
token derived from the session, are limited per address and per day (reading too, more generously), and bodies without a
length are refused. A session is a cookie this process signed, so nobody can choose one for somebody else. The console answers
only to the names it was given (`FACTKEEPER_HOSTS`, this machine by default), because another name for a local address is how
a web page reaches a local program. When every private copy is in use a newcomer waits; nobody at work loses a copy.

The picture in the middle of a finding, two sheets joined by a thread with a knot, is the whole idea: page, source, and
what ties them. When no source exists, the thread is dashed and ends in nothing.

## Measuring

Five kinds of evidence, from weakest to strongest:

1. **Generated companies** with planted faults (20 development seeds). The generator (`synth/`) may not import the checker
   and the checker may not import the generator; a test holds that line. It still has the same author, so the score is
   circular and shows only that nothing broke.
2. **Hand-written companies** in other voices. After the rules were fixed on them they are a training score.
3. **The first run on each of them**, kept as a file and never overwritten. This is the honest figure, and it is low.
4. **A blind test by somebody else.** Done twice, rules only: 0.1 found 51 of 123 with 143 false alarms, 0.2 found 41 with 25
   and asked 164 questions. The set stays hidden from the author. `evals/HOLDOUT_FORMAT.md` is written for that person, and
   the same command scores it with a model.
5. **An audit by somebody else**, with scripts that break things. Done once, for 0.2. Every item has a test now.

Around a model two more things are measured without one, and are not model results: whether the right line is shown at all,
and what the verification refuses of a perfect reader and lets through of a lying one.

Two baselines show what the reading adds. The string baseline looks every number of a page up in the sources as a string; it
cannot call anything stale. The fairer one, asked for by the audit, may use this tool's readers of documents and values and
looks at the newest source that names the client; it has no entities, no wording, no timeline.

A correction counts as right only when the edited file, read again by a second and simpler reader, says the right value at that
place. A liar's hit at a place where a fault was planted is luck; it has its own column.

Faults are matched by class, page and the exact span of the wrong value, one finding to one fault. A finding with the
right place and the wrong class counts as a miss and a false alarm.

`scripts/simulate.py` asks another question: does the daily cycle work? Sources arrive on their own dates, the pages are
not edited, a reviewer has limited time. Whether a page holds the right value is kept in a ledger next to the tool, not
read back by the tool's own reader. It was worth writing: it found that "I would be your account manager" would have been
written onto a page as a person's name. `scripts/mutation_check.py` breaks one guarantee at a time and demands a failing test.

## What was left out on purpose

- **No live connectors.** File exports cover the need, can be tested, and need no standing access to somebody's drive.
- **No automatic acceptance**, not even for findings with high confidence. The simulated month shows why: a page can be
  ahead of its sources.
- **No embeddings, no vector store.** Entity links and word search put the right line in front of the reader; what decides
  is whether two values are the same.
- **No estimate of time saved.**

## Known weaknesses

- The rules know the writing they have met. Every new batch of texts found new gaps. That is why they are second class now.
- Nothing has been measured with a real model.
- Standing of sources is fixed, not per company.
- One subject with two contracts of the same kind is hard: the tool asks, or picks by the words nearby.
- Job titles and decisions are matched by words and miss paraphrases.
- The whole workspace is read again after each accepted change, and once more before it: fine for hundreds of files, slow for
  tens of thousands. Reading a correction back costs more than writing it.
- Failing closed has a cost that was measured only on the author's texts (no file there is kept back without a reason). A
  company that writes "confidential" under every mail will have a long list to go through.
- Three injected bugs were taken out of the mutation check because no test can tell them from the original: a second reading of
  the front matter as fields (it is read as lines too), the check of a line taken back in the verification (the rules mark
  that line as denied first, and the verification refuses a line the rules read as denied), and the verification's own guard
  for one figure given for two periods (the comparison of amounts already answers that it cannot tell, so the guard and its
  bug went, and the reason shown is now "the same amount, said for another period").
- A list of words for markings, denials and conditions is English with some German, French, Italian, Spanish and Ukrainian.
