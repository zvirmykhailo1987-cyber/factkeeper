# How to write a blind test

Two blind tests have been done, rules only: version 0.1 (`evals/results/blind-rules-only.json`) and 0.2
(`evals/results/blind-rules-only-0.2.json`), on one hidden set. Everything else published in this repository was measured on
texts by the author of the checker. This page lets somebody
else write a test without reading the code. Please do not read `src/`, `evals/handwritten/` or `data/demo/` first, and
write in your own words.

Score it with:

```
python -m factkeeper.evals --score path/to/folder --out result.json --details details.csv
```

`folder` is one workspace, or a folder of workspaces. Nothing is called over the network. With a model reading (costs money; the first command does not):

```
python -m factkeeper.evals --model --score path/to/folder --estimate
python -m factkeeper.evals --model --score path/to/folder --max-usd 2 --out result.json --cassette path/outside/the/repository
```

That prints and writes three results: rules only, model only, rules and model. `--cassette` keeps the answers (and with them
text of your test) and the record of spending where you want them: `--max-usd` is a cap over every run that used that folder. Without a model `result.json` has precision
and recall per class with counts and Wilson 95% intervals, the same for two baselines, and how many proposed
corrections leave a page that says the right value. `details.csv` lists every miss and every false alarm.

## A workspace

```
my-company/
  factkeeper.toml      optional
  pages/               what the company believes: .md (front matter allowed), .html (exported documents), .csv (exported sheets)
  sources/             what it can be checked against: .md, .txt, .html, .csv, .eml
  truth.json           the faults you planted
```

`factkeeper.toml`, every line optional:

```toml
[company]
name = "My Company"          # so that the company itself is not taken for a client
domain = "mycompany.example" # whose e-mail addresses are colleagues
day_first = true             # 3/4/2026 is 3 April
as_of = 2026-10-30           # what "today" is

[access]
confidential = ["pages/board/**"]

[required]                   # replaces the built-in list for that page type
client = ["owner", "status", "contact"]
```

A file is confidential by its folder, or by what it says itself ("access: ...", a banner, a mail header, its name). Anything that
could be such a marking and is not understood counts as one: a model never sees that file and no correction is copied out of
it. Faults in such files are scored by the rules only.

Folders inside `sources/` are free. `contracts/`, `agreements/`, `email/`, `mail/`, `crm/`, `meetings/`, `minutes/` are
recognised by name; otherwise the text decides. Use invented companies and people and `.example` domains.

A page's type is its `type:` line, or else its folder: `clients/`, `partners/`, `accounts/` hold clients; `deals/`,
`projects/`, `campaigns/`, `shows/` hold deals; `people/` holds people. Other pages have no required fields.
Built-in required fields: client: owner, status, contact. Deal: value, start, end, owner, status (a price per unit counts
as value, an open-ended contract counts as end). Person: role. Orphans are only reported when there is an index
(`index`, `home` or `README` at the top of `pages/`).

## The classes

| Class | When it is right |
|---|---|
| `contradicted` | A source gives another value for the same fact, and no source ever gave the page's value (an offer that was never agreed does not count as giving it). |
| `stale` | An older source supports the page, a newer source with the standing to do so changes the fact. For a status, an earlier stage of life counts as older support: the page says "lead", a source says it was signed. |
| `unsupported` | No source about this subject gives the value, and none gives another one. Rules alone never report this class, they ask; only the reading with a model can. |
| `pages_disagree` | Two pages give different values and no source settles it. If a source does settle it, the wrong page is `contradicted` or `stale`. |
| `missing_field` | The page's type needs the field and the page does not give it, in any wording. |
| `duplicate_entity` | Two pages describe the same client, deal or person. |
| `orphan` | No chain of links leads to the page from the index. |

Standing: a contract or amendment, then the CRM (by the date of the row), then e-mails and minutes, then notes. Something
agreed or announced as a change in an e-mail or in minutes does change a contract; a mention in passing does not.
Where you are not sure yourself, leave the case out: the tool asks a question there and questions are not scored.

## truth.json

```json
{
  "faults": [
    {"class": "stale", "page": "pages/clients/acme.md", "attr": "owner", "quote": "Ana Ruiz", "correct": "Ben Okoye"},
    {"class": "contradicted", "page": "pages/deals/film.md", "attr": "value", "quote": "€48k", "correct": "52000"},
    {"class": "unsupported", "page": "pages/deals/film.md", "attr": "deposit", "quote": "20%"},
    {"class": "pages_disagree", "page": "pages/a.md", "quote": "5%", "related": "pages/b.md", "quote_related": "8%"},
    {"class": "missing_field", "page": "pages/clients/acme.md", "attr": "contact"},
    {"class": "duplicate_entity", "page": "pages/clients/acme-inc.md", "related": "pages/clients/acme.md"},
    {"class": "orphan", "page": "pages/old-list.md"}
  ]
}
```

- `class` and `page` are always needed. `quote` is needed for the first four classes: the wrong value copied exactly from
  the page file (in an HTML file, as it stands in the file). If the same text appears on several lines, add `line_has`
  with other text of that line.
- `correct` (for `contradicted` and `stale`) is the right value in plain form: `2026-03-01`, `52000`, `30` (days), `15`
  (percent), `12 episodes`, `Ben Okoye`, `active`, `paused`, `ended`, `lost`, `Head of Audio`.
- `attr` is only used for `missing_field` and for reading the details. Names: `value`, `rate` (price per unit), `budget`,
  `deposit`, `kill_fee`, `penalty`, `bonus`, `start`, `end`, `signed`, `renewal`, `notice_by`, `delivery`, `launch`,
  `payment_due`, `payment_terms`, `notice`, `term`, `commission`, `discount`, `uplift`, `vat`, `owner` (our person),
  `contact` (the client's person), `producer`, `signatory`, `status`, `exclusivity`, `territory`, `role`, `decided_on`,
  `decided_by`, `count` (how many of something).

## What counts

A finding is a hit when it has the right class, is on the right page and touches the quoted text (for `missing_field`:
the right field; for `duplicate_entity` and `pages_disagree`: the right pair). Each finding can hit one fault. Every
other finding is a false alarm, so a true mistake that you did not list counts against the tool: list them all. Statements
that nothing in `sources/` supports are faults too (`unsupported`), job titles on a team page included.
