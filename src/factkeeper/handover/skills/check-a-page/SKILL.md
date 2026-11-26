---
name: check-a-page
description: Check one page of the knowledge base against its sources before it is sent, quoted or changed. Use when someone asks "is this page still right?", "can I send this to the client?", or after a contract, amendment or e-mail changed a fact on it.
---

# Check a page

1. Run `factkeeper check {workspace} --page PAGE --json` (PAGE is the path under `pages/`).
2. Read `findings`. Each one has a class, the text on the page, the value the source gives and the quote with file and line.
3. Tell the person, in this order: contradicted, stale, two pages disagree, unsupported, missing. Give the quote and where it is. Never paraphrase a number.
4. `questions` are things the tool could not settle. Pass them on as questions. Do not answer them yourself.
5. Do not change the page. A person accepts a correction in the console or with `factkeeper accept {workspace} KEY --proposal ID --actor NAME`.

If the command says the page does not exist or may not be read, say exactly that. Pages marked confidential are not shown to you; do not try other ways to read them.

## What good looks like

> `pages/deals/x.md` says the fee is €48k. `sources/contracts/x-amendment.md:7` says "The fee of EUR 48,000 is replaced by EUR 52,000". Stale. A correction is ready for someone to accept.
