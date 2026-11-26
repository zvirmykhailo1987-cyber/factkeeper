# factkeeper

**The knowledge base says 60 days' notice. The amendment says 90.** `factkeeper` reads a folder of knowledge pages
and a folder of sources (contracts, e-mails, CRM exports, minutes), finds the statements that no longer hold, and shows
each one next to the quote that proves it. It proposes a correction as a diff. A person accepts or rejects it; what is
accepted is written with a log entry and can be taken back.

## Start here: two blind tests and an audit

**The newest blind number** ([second blind set](evals/results/blind2-model.json), 26.11.2026: 8 new invented companies, 131
planted faults, written by an author who read only the test format): **rules and a model find 81 of 131 (62%, 53–70%) with 26
false alarms (precision 76%, 67–83%) and 187 questions over 8 companies.** Rules alone: 53 of 131 (40%), 20 false alarms; the model
alone 52, with 8. Comparing strings finds 22 with 47. Strong: missing fields 16 of 16, orphans 7 of 7, contradicted values 29 of
39, unsupported 9 of 18 with no false alarm. Weak: stale values 16 of 36 with 12 false alarms, two pages disagreeing 0 of 8,
duplicates 4 of 7. The run cost $1.23 for 327 calls; the estimate said $0.67.

Before that, somebody else wrote a test I have never seen (8 companies, 123 planted faults) and ran it on three versions. Only the totals
are known to me ([0.1](evals/results/blind-rules-only.json), [0.2](evals/results/blind-rules-only-0.2.json),
[0.3 with a model](evals/results/blind-model-0.3.json)):

| | Found | False alarms | Questions for a person | Corrections right |
|---|---|---|---|---|
| factkeeper 0.1, rules only | **51 of 123** (41%, 33–50%) | **143** (118 of them "no source") | 36 | 17 of 17 |
| factkeeper 0.2, rules only | **41 of 123** (33%, 26–42%) | **25** | **164** | 17 of 17 |
| factkeeper 0.3, rules and a model | **70 of 123** (57%, 48–65%) | 37 | 233 | 17 of 17 |
| factkeeper 0.3, the model alone | 44 of 123 (36%) | 15 | | |
| comparing strings, on the same set (measured for 0.1) | 30 of 123 | 49 | | |

0.1 found 9 of 38 contradicted values, 8 of 35 stale ones, 0 of 5 duplicates. That is not good enough: rules know the wording
they have met, and what they do not understand they either miss or accuse. So 0.2 changed who reads: **a model reads every
statement next to the source passages that could settle it; code decides what of its answer is believed.** Rules keep what they
do well (missing fields, orphans, dates, arithmetic, corrections, the log, undo) and, where they find no source, they ask
instead of accusing. That is the second line of the table: fewer accusations, fewer finds, and too many questions.

Then an independent **audit of 0.2** broke it in many places: the spend cap did not cap when answers failed, markings in other
words were no markings, a lying model could hide findings, an accepted correction could hide a mistake for ever.
**0.3 is the answer to that audit.** A second independent audit of 0.3 found more of the same classes (a period said on one
side only, markings in the languages named here, banners outside the plain part of a mail, a cap that believed reported tokens,
quadratic analysis); they are fixed, each with a test that failed first. **It has had no blind test since, and no third audit.**

**With a model (26.11.2026).** The third line of the table is the first real model run: claude-haiku-5-5 reads, claude-sonnet-5-5
reads again what it could not settle. Rules alone on 0.3 give the same 41 of 123 as 0.2. The model adds 29 finds, most of them
contradicted values (9 → 21 of 38), unsupported ones (0 → 9 of 17) and stale ones (8 → 14 of 35); it also adds 12 false
alarms, 10 of them contradicted values, and 66 questions. 57% is still far from what a person needs. The first hidden run did not
count: both models think before they answer by default, the thinking is written inside the output limit, and 383 of 421 statements
were never read. That was found on one of the author's companies (4,209 output tokens with thinking, 1,407 without), thinking was
turned off, and the hidden set was run again with that one change. The hidden run cost $1.02 for 214 calls; the estimate said
$0.42.

**After that run the hidden set was used to find faults, so it is not blind any more.** Counting where each of the 53 misses was
lost showed that in about 60% of them the model had answered right and code had turned the answer into a question. Two causes
were fixed, each with a test that failed first: a deal named otherwise than its client ("Oak Hill Primary re-roof" of Oak Hill
School Board) belonged to nobody, so no source about the client counted for it; and minutes that name a person by first name
("Greta hands the account to Lena") could not settle "Lena Brandt". On the same set, no longer blind: **79 of 123 (64%), 44
false alarms, 198 questions** (rules alone 46 and 30). Two more, for stale values: an old value marked "so far" in the line that
changes it, and a contract line headed by the page's own label ("Substantial Completion:") taken for another party's: 81 of 123
with 42 false alarms. On the second blind set these two changed nothing (run again: the same 81 of 131). The fixes cost 7 more false alarms, all of them old weaknesses of the rules
that now see the right contract: a line with two dates, a price per instalment against a price per year, the date of a change
order taken for the date of the contract. On the author's companies one find was lost, to another answer of the model. A new
blind set is needed before any of this counts. Every number below this section is by the author, on the author's own texts.

**Who wrote what.** Every author here is a language model: the code, the tests, the hand-written companies and the generator of
the others were written by AI agents under my direction, tests and reviews. All data are synthetic: every company, person, mail
and contract is invented. The hidden test was written by somebody else, as I am told also with a language model and on invented companies.

![A finding: the page on the left, the contract on the right, the correction below](docs/screenshot-finding.png)

## What it reports

| Class | Meaning |
|---|---|
| Contradicted | a source gives another value, and no source ever gave the page's value |
| Stale | an older source supports the page, a newer one changes the fact |
| Unsupported | a model read every source about the subject, and code found the value in none of them (rules alone only ask) |
| Two pages disagree | and no source settles it |
| Required field missing | this type of page needs it |
| Duplicate entity | two pages about the same client, deal or person |
| Orphan | no link leads to the page |

Where it is not sure, it asks a question instead of reporting a finding.

## How a model's answer becomes a finding, or does not

1. **Cut and search, locally.** Pages are split into statements (sentences, list items, fields, table rows with their
   headers), sources into passages. Passages are found by word search (BM25, with amounts and dates in any spelling as
   terms) and by links between entities, aliases, mail domains and documents.
2. **Ask.** The statements of one page go out in small batches with those passages, as JSON, with short names instead of
   file names. The answer is strict JSON: the words on the page, the kind of fact, a verdict, the value the sources give,
   and quotes with source and line. A second pass asks about pages that may be the same thing, and about statements of
   different pages on one subject. A cheap model reads first; a stronger one only what the first could not settle.
3. **Verify, in code.** The words must be on the page, whole. Every quote must stand on the line it names, in a passage that was
   sent. The value must be a whole value of the quote, with its unit, currency and period, the part of the whole it is ("Phase 1
   only", "a first instalment") and the kind of day ("business days"); a period, a part or a kind of day that one side says and
   the other does not is a question, never "supported", for the rules as for a model. The *line* must be about the same
   subject: the nearest name, the label, the heading above. A line that denies the value, makes it depend on something, only
   bounds it, only quotes it or calls it past settles nothing; neither does a draft, or a line that is taken back. Where code can
   tell what kind of fact it is, the model's word does not count. Which source is newer, and which outranks which, comes from
   the files. "No source" is a finding only when every passage about the subject was sent, none was hidden, and a search finds
   the value in none. Duplicates need a quote from both pages and an address of their own, an identifier or a matching name.
   **A reading can only add: it never removes or weakens what the rules found.**
4. What does not hold is dropped or becomes a question, with the reason.

Answers are kept, and are checked again against the files every time. When a source about the subject changed since, the reading
is dropped until it is read again.

**What that code can do, measured without any model** (`docs/reading-check.json`; author's own companies, not model results):

| Question | Result |
|---|---|
| Is the very line a person labelled as settling a planted fault among what a reader is shown? (86 faults; at 14,000, 6,000, 3,000 characters a request; the tool sends 14,000) | 85, 85, 76 of 86; by words alone 76, 76, 75 |
| A weaker question on generated companies of about 120 files: is *some* line shown that names the subject and holds the right value? | 45, 36, 18 of 46; by words alone 26, 25, 24 |
| A reader that never errs: wrong values the verification lets through | 72 of 86 |
| The same, statements no source gives | 14 of 20, the rest become questions |

Liars (a hit at a planted place is luck: not a find, not a false alarm; 3 of them in each row are duplicates a liar happened to
name, which code confirmed):

| A reader that | Answers | False alarms reaching a person | Hits at a planted place |
|---|---|---|---|
| invents quotes | 199 | 0 | 3 |
| names wrong lines | 199 | 0 | 3 |
| quotes rightly and invents the value | 192 | 0 | 3 |
| quotes another client | 171 | 0 | 3 |
| quotes another client's line from a passage that also names ours | 19 | 0 | 1 |
| quotes rightly and gives part of the number | 183 | 0 | 3 |
| takes any value of any line shown | 192 | 6 | 5 |
| takes another value of the same type | 186 | 7 | 6 |
| finds no source for anything | 192 | 8 | 6 |
| calls everything supported | 199 | 0 | 3 |

A liar that calls everything supported hides 0 of 99 findings of the rules; quoting any line with the same figures,
0 of 99. In 0.2 it was 33 of 95 (the audit's measurement).

The real risk is a true quote about the wrong fact of the right client. It is refused when the rules can tell the two facts
apart, and otherwise gets through.

**Which question first?** ([`docs/questions-check.json`](docs/questions-check.json), own texts, no model.) Questions about one fact are one
group, and groups are ranked. My own companies get few questions (29), so a third of the sources was also taken away, three times:

| | Questions | Groups | Planted faults asked about | Seen in the first 5 entries: ranked | in page order | at random |
|---|---|---|---|---|---|---|
| all sources | 29 | 22 | 18 | 18 | 17 | 16.6 |
| a third taken away, draw 1 | 105 | 63 | 28 | 21 | 7 | 10.8 |
| a third taken away, draw 2 | 128 | 85 | 41 | 25 | 13 | 18.1 |
| a third taken away, draw 3 | 93 | 65 | 27 | 18 | 13 | 16.6 |

First 5 per company, summed over 11 companies. An entry is a group, so five entries can hold more than five questions.

## Run the model reading

```
python -m factkeeper read my-company --estimate          # tokens and dollars, nothing is asked
python -m factkeeper read my-company --max-usd 0.50      # refuses to start when the estimate is above the cap
```

The key is taken from the environment of the process (`ANTHROPIC_API_KEY`, or `GEMINI_API_KEY` with
`FACTKEEPER_PROVIDER=gemini`), or from this project's own git-ignored `.env.local`; it is never printed.

**The cap** (`src/factkeeper/ledger.py`). Before each call its worst case (every byte a token, the schema, the whole
output limit) is reserved in `.factkeeper/spend.sqlite`, shared by every process; after it, the reservation becomes what the answer
cost, also when it was cut, refused or malformed; a cost that is not known stays at the worst case. What is billed is never less
than our own count: one token for every three bytes sent and every three bytes that came back, and the whole output limit for an
answer cut at it; a provider that reports one token is billed by that count. Cache reads are billed as plain input, cache writes at
twice the input price (the one-hour write). The cap holds on these assumptions, and only on them: the prices in `llm.py` (or
`FACTKEEPER_PRICE_IN`/`_OUT`) are the provider's list prices; a token is at least one byte of the request; the provider keeps the
output limit; and `.factkeeper/spend.sqlite` is not deleted between runs (see Limits). `--max-usd` caps a run,
`[model] max_usd` in `factkeeper.toml` ($1 by default) caps the workspace over all runs. nan, infinity and negative amounts are
refused, and so is a model without a known price. A prompt over 100,000 tokens is billed at a higher price for the whole
request (Haiku: $0.50 / $2.50 instead of $0.10 / $0.50), so no request that could be that long (every byte a token) is sent:
a reading splits its requests below that, and a bill is priced by the tier of the tokens the provider reports. A run stops after three failures in a row, ten in all, or five paid answers
that hold nothing. Answers are kept, so running again asks only about what changed. The estimate for the demo company (35 pages an
internal reader sees, 88 sources) is $0.38, most of it for the stronger model (assumed to be asked a quarter of it all).

To produce the numbers that are missing here:

```
python -m factkeeper.evals --model --estimate                 # 418 requests, estimated $1.51; it really cost $3.32
python -m factkeeper.evals --model --probe 10                 # reads 10 pages, prints the real cost and the projected total
python -m factkeeper.evals --model --max-usd 2                # everything -> evals/results/model.json; the cap is over every run so far
python -m factkeeper.evals --model --score FOLDER --max-usd 2 --out result.json     # a blind test, see evals/HOLDOUT_FORMAT.md
python -m factkeeper.evals --model --replay-only --verify     # CI: recorded answers must give the recorded numbers
```

They come out for rules only, model only, and both, on the hand-written companies by the batch in which the rules first
saw them, and on three generated ones. The recorded run is [`evals/results/model.json`](evals/results/model.json), and its answers are
in `evals/llm_cache/`, so the replay in CI costs nothing; an answer that was cut is kept as cut, so a replay asks again in halves
exactly as the paid run did.

**The estimate is about half of the bill.** It assumes the stronger model is asked a quarter of the statements; on these texts it
was asked 41% on the hand-written companies, 26% on the generated ones and 63% on the hidden set. Plan for twice the estimate, and let the cap stop the run.

| By the author, with a model | Faults | Rules | Model | Both | False alarms, both |
|---|---|---|---|---|---|
| batch 1 (3 companies) | 25 | 22 | 18 | 25 | 5 |
| batch 2 (2) | 18 | 17 | 11 | 18 | 0 |
| batch 3 (2) | 27 | 22 | 13 | 24 | 3 |
| batch 4 (2) | 34 | 19 | 19 | 26 | 2 |
| batch 5 (2) | 20 | 15 | 12 | 18 | 1 |
| generated (3) | 139 | 121 | 46 | 130 | 12 (rules alone: 0) |

On the generated companies the rules were written for them and the model adds 9 finds for 12 false alarms; on the hand-written ones
it is the other way round. The full run cost $3.32 for 548 calls.

## Rules only, by the author

First runs on texts the rules had not seen, kept as they were (version 0.1 rules, which still accused where they now ask):
`evals/results/first-run-batch1.json` to `first-run-batch5.json`. The baseline looks every number of a page up in the sources as
a string.

| Batch | Workspaces, files | Faults | Found (95% interval) | False alarms | Precision (95% interval) | Baseline: found | Baseline: false alarms |
|---|---|---|---|---|---|---|---|
| 1 | 3, 51 | 25 | 11: 44% (27–63%) | 31 | 26% (15–41%) | 4 | 26 |
| 2 | 2, 34 | 18 | 8: 44% (25–66%) | 16 | 33% (18–53%) | 4 | 20 |
| 3 | 2, 37 | 24 | 11: 46% (28–65%) | 26 | 30% (18–46%) | 3 | 30 |
| 4 | 2, 39 | 27 | 4: 15% (6–32%) | 35 | 10% (4–24%) | 4 | 14 |
| 5 | 2, 34 | 20 | 7: 35% (18–57%) | 16 | 30% (16–51%) | 4 | 14 |
| all | 11, 195 | 114 | 41 | 124 | | 19 | 104 |

The truth of these batches was changed after the first run: in batches 1, 3, 4 and 5 planted faults turned out to be mislabelled
or incomplete. The 11 companies had 114 faults when they were first run and have 124 in the files of today, so the table above and the one
below do not count the same thing.

After the rules were fixed on them, version 0.3 (`evals/results/latest.json`):

| Set | Faults | Found | Missed but asked about | False alarms | Corrections | String baseline: found, false alarms | Fairer baseline: found, false alarms |
|---|---|---|---|---|---|---|---|
| Generated, 20 companies, 2 393 files | 924 | 797 | 123 | 0 | 331 offered, 331 right, 4 refused | 345, 1778 | 430, 834 |
| Hand-written, 11 companies, 195 files | 124 | 95 | 18 | 5 | 74 offered, 74 right, 3 refused | 21, 103 | 20, 40 |

After the second audit (a period, a part or a kind of day said on one side only became a question), 3 generated faults found
before are missed now (2 of them asked about), and 3 corrections on each set are no longer offered: the source gives the fee for a period
and the page or sheet gives none. These numbers are not blind: the hand-written companies were in view while fixing.

The first row is **circular**: generator and checker have the same author. The second is a training score. A correction is *right*
when the edited file, read again by a second and simpler reader, says the right value at that place (0.2 compared the parsed value
and called it right before anything was written). The string baseline cannot report anything as stale; the fairer one uses this
tool's readers of documents and values and looks at the newest source that names the client. A generated company of about 120
files is read in 625 ms (median). Model cost: $0, no call was made.

**A simulated month** (`docs/simulation.json`, synthetic, same author, rules only): three companies, 784 statements about
their deals, 31 days, nobody edits a page. 51 statements are wrong on the first day. Unchecked,
72 are wrong at the end. With a reviewer who looks at up to 8 findings a working day, 4 are: 68 corrections accepted,
2 rejected because the page was ahead of its sources or the ledger did not hold that statement. A reviewer who
accepts everything took those 2 as well. (Before the second audit it was 2 wrong at the end and 70 accepted: two fees that one side
gives for a period and the other does not are now questions, and no correction is offered for them.)

**Tests**: `docs/test-results.json` (1146 tests, 95.9% branch coverage), `docs/mutation-results.json` (217 bugs injected on
purpose, 217 caught, among them the eight kinds that survived the first audit and 31 for the classes of the second; the 186 older
ones were run on the code before the second audit's fixes and not all again after them; bugs that survived a run were caught after
tests were added and run again with `--again`; three that no test can tell from the original were taken out, see DESIGN), `evals/results/e2e.json` (46 of 46 checks against the live
process, the MCP server and the command line), `evals/results/e2e-container.json` (26 of 26 against the read-only container). Every
step of `.github/workflows/ci.yml` was run in a `python:3.12-slim` container with the environment the file sets; GitHub itself has
not run it.

## Run it

```
python -m venv .venv
.venv/Scripts/python -m pip install -c requirements.lock -e ".[dev]"     # .venv/bin/python on Linux and macOS
```

Python 3.12. On Windows set `PYTHONUTF8=1`. The commands below assume the environment is active.

```
python -m factkeeper check data/demo                                  # every open finding of the synthetic company
python -m factkeeper check data/demo --class contradicted --json
python -m factkeeper show data/demo KEY                               # one finding with its correction as a diff
python -m factkeeper accept my-company KEY --actor "Your Name"        # writes the page, the log entry, and how to undo it
python -m factkeeper reject my-company KEY --actor "Your Name" --reason "agreed by phone"
python -m factkeeper revert my-company 1 --actor "Your Name"
python -m factkeeper fact data/demo --entity "Ostrava Hoops Matchday Live" --attr notice
python -m factkeeper report data/demo --audience internal             # the weekly page as Markdown
python -m factkeeper log my-company                                   # the audit log, its hash chain verified
python -m factkeeper handover data/demo --out pack                    # skills with tests, one-page guides
python -m factkeeper import my-company --pages data/import/page.zip --folder deals --actor "Your Name"
python -m factkeeper import my-company --sources data/import/mail.mbox --folder email --actor "Your Name"
python -m factkeeper check my-company --questions 10                  # also the ten groups of questions to look at first
python -m factkeeper markings my-company --clearance confidential     # files that may be confidential, and the words
python -m factkeeper release my-company PATH --reason "only a rebate" --actor "Your Name" --clearance confidential
python -m factkeeper check my-company --fail-on contradicted,stale    # exit 1 in CI
```

The console, on the synthetic company with a private copy per visitor, or on your own folder:

```
FACTKEEPER_DEMO=1 FACTKEEPER_COOKIE_SECURE=0 python -m factkeeper.web     # http://127.0.0.1:8161
python -m factkeeper serve my-company
```

`FACTKEEPER_COOKIE_SECURE=0` is for plain http on your own machine; behind https leave it out. The console answers to localhost only;
set `FACTKEEPER_HOSTS=kb.example.com` for another name. The console never calls a
model; it shows what `read` left in the workspace.

For other agents, over MCP (five read-only tools; an agent gets only what its clearance may read, and names are understood
only with those files, so an alias found in a confidential page names nothing):

```
FACTKEEPER_WORKSPACE=data/demo python -m factkeeper.mcp_server            # stdio; --http for 127.0.0.1:8171
```

In a container (read-only file system, uid 10001, demo data):

```
docker build -t factkeeper:local .
docker run --rm --read-only --tmpfs /tmp:rw,size=256m --cap-drop ALL --security-opt no-new-privileges -p 127.0.0.1:8161:8161 factkeeper:local
```

Everything that produced the numbers:

```
python scripts/test_report.py               # pytest with coverage, writes docs/test-results.json
python -m factkeeper.evals                  # rules only; and: --verify, --score FOLDER
python scripts/reading_check.py             # retrieval and verification without a model; and: --check
python scripts/questions_check.py           # the order of the questions; and: --check
python scripts/simulate.py                  # and: --check
python scripts/mutation_check.py            # and: --check
python scripts/e2e_check.py --url http://127.0.0.1:8161
python -m ruff check . && python -m ruff format --check . && python -m mypy
python -m bandit -q -r src -c pyproject.toml && python -m pip_audit -r requirements.lock --strict
```

## A workspace

A folder with `pages/` (Markdown with front matter, exported Docs as HTML, exported Sheets as CSV), `sources/` (Markdown,
text, HTML, CSV, `.eml`) and an optional `factkeeper.toml` (company name and domain, access levels, required fields, the
model cap). State is kept in `.factkeeper/` inside it. Checking alone writes nothing.

## People decide

- Every write needs a person's name. It goes through a journal (intent, atomic replace, done) and one process writes at a time,
  so a crash leaves the old page or the new page, and the next start says which. Imports go through the same journal.
- The page must still be the one the person looked at, and what is written must be what was shown, byte for byte.
- Every correction is read back before it is offered: the edited page must give exactly the proposed value at that place.
- The log is append-only (database triggers) with a hash chain that also covers decisions, writes and minutes. `log --expect HASH`
  notices a log cut short.
- A revert restores only the corrected lines, where they still stand between the same neighbours, and refuses otherwise.
- A mistake that comes back after a correction is a finding again.
- Time saved is never estimated. The weekly report adds up only the minutes people typed in themselves.

## Access levels and privacy

Pages and sources are public, internal or confidential: the strictest of the folder and of what the file says itself (fields, banners,
sentences, mail subjects and headers, its name). **What could be a marking and is not understood counts as confidential until a
person says otherwise**; the list is in `factkeeper markings` and on the page *Access and limits*. Replies to confidential mail are
confidential. Everything a person is shown, counted or offered is made from an analysis of the files this person may read, as if the
others were not there; a file that is kept back is in none of the shareable report, the MCP server and a request to a model. A
file is kept back when its folder is named in `factkeeper.toml` or a marking is found in it; a marking that is not recognised (see
Limits) keeps nothing back. Folder patterns are literal except for `*`, `**` and `?` (a `[` is a letter), and a pattern that matches
no file is listed as a problem of `factkeeper.toml` for those who may read everything. When you run
`read`, statements and passages of the other files go to the provider you chose; names of files, titles and links do not. A file that
becomes confidential takes the stored answers that held its text with it. There are no user accounts: your sign-in goes in front. The
demo contains invented companies and people only.

## Not tested against the live service

- **Anthropic**: measured on 26.11.2026 with claude-haiku-5-5 and claude-sonnet-5-5 (the numbers above). Other models are not.
- **Gemini**: no real call was made. Its thinking is not turned off by this code.
- **Google Workspace**: import was tested on files shaped like its exports, not on a real export.
- **`connectors/apps-script/Export.gs`**: checked for syntax only, never run in Apps Script.
- **GitHub Actions**: the steps were run in a local container, not on GitHub.

## Limits

- English only. No scans, no PDF, no images, no attachments.
- Without a model it is second class: see the blind tests. With one it finds 62% of the faults of the second blind set, with
  26 false alarms and 187 questions over 8 companies: it is a first reader for a person, not a judge.
- The first hidden set has been run five times and its misses were studied: it is not blind any more. The 64% on it after
  the fixes is a development number; the second blind set (62%) is the number to quote, and it has been run once.
- Stale values are the weakest class (16 of 36 on the second blind set, with 12 false alarms), and two pages that disagree are
  not found at all there (0 of 8).
- A person named by first name counts only when the registry knows exactly one person of that name; nicknames ("Fitz",
  "Skip") are not known.
- The verification was written with the hand-written companies in view. How much of a real model's reading it refuses
  wrongly on other texts is not known; a perfect reader loses more to it than in 0.2.
- A true quote about the wrong fact of the right client can get through (see the liars above).
- A model decides what it calls supported; a page statement it wrongly calls "not a fact" is simply not checked by it.
- Subjects the entity code cannot recognise get passages by word search only, and "no source" about them is a question.
- Which source wins is decided by kind and date (contract, CRM, e-mail or minutes, note). A company with other habits
  needs other rules.
- A source that gives the page's value and then a later or conditional one ("EUR 48,000 in the first year and EUR 52,000 in the
  second", "60 days, extended to 90 after the first year", "EUR 52,000 if the option is taken, which it was") is read by the rules
  as supporting the page's value. The second audit found this; it was not fixed.
- A page that is ahead of its sources looks contradicted until the source arrives. A reviewer who accepts everything
  would undo it (it happens in the simulated month).
- **The cap** rests on the assumptions above: list prices, a token is at least one byte, an output limit is kept, the record is
  kept. Our own floor of one token for three bytes guards against a provider that reports too little, not against every one: text
  of digits, signs or another script can be more tokens than that, and a provider that bills such a call far above what it reports
  can go past the floor (never past the reservation of that call). One that bills more than the reservation is noticed on the first
  such call and not asked again; that one call is over. Failed calls are billed at their worst case, so the record overcounts.
  Whoever deletes `.factkeeper/spend.sqlite` between two runs deletes the memory of the cap.
- **Markings** are recognised by words in English, Italian, French, Spanish, German, Polish and Ukrainian (the wordings that are
  tested are in `tests/test_round3.py` and `tests/test_access.py`), anywhere in the text, in every part and every header of a mail, and
  in the title, meta fields and image texts of HTML. Before they are read, letters of other alphabets that look Latin, digits written
  for letters, marks laid over letters, hidden characters and letters spelled out one by one are undone. Words that limit readers
  without being understood ("Board members only", "for internal use", "restricted distribution") keep the file back until a person
  looks. A marking in a picture, in another language or in words nobody thought of is not seen: name the folders in `factkeeper.toml`. Failing closed means that a company with "confidential"
  under every mail has a long list to go through.
- An internal reader can be shown a correction that a confidential file knows to be out of date. It is refused when it is accepted, with
  one neutral sentence; that some hidden file exists can be guessed from that, from the agent's "no source gives this fact, or you may
  not read it", and from the hash at the end of the log.
- Text of a file that becomes confidential later stays in the log and the journal (`.factkeeper/state.sqlite`), which nobody without the
  right to read it is shown, and which is never rewritten.
- The list of wordings that instruct a reader is never complete. What protects a person is the verification, not the list.
- Two people at two machines on one network folder are not supported: the locks are SQLite's.
- A console upload is limited to 150 kB and 3,000 statements; a large export comes in on the command line. Analysis time grows about
  linearly: a CSV of 250, 1,000 and 3,000 deals took 0.36 s, 1.9 s and 3.1 s on the author's laptop (`tests/test_round3.py` checks
  that four times the rows take less than eight times as long). Other shapes cost more: in the second audit's CSV (four statements a
  row) 250, 1,000 and 3,000 rows took 0.7 s, 4.7 s and 20.7 s, so time still grows faster than the rows; a CSV of many distinct
  names near the upload limit took 18 s.
- One machine, one SQLite file. The console is meant for a team, not for a thousand people.

Why it is built this way: [`docs/DESIGN.md`](docs/DESIGN.md). Five-minute tour: [`docs/DEMO.md`](docs/DEMO.md).

MIT licence, © 2026 Mykhailo Zvir. Fonts: IBM Plex (OFL 1.1); icons: Lucide (ISC); licences in `src/factkeeper/static/fonts/`.
