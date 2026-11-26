---
name: weekly-report
description: Write the one-page weekly report on the knowledge base (done, next, open conflicts, dates coming up). Use on Mondays, before the team meeting, or when someone asks "what changed this week in the knowledge base?".
---

# Weekly report

1. Run `factkeeper report {workspace} --audience internal`. Use `--audience public` for anything that leaves the company.
2. Send the output as it is. Do not add numbers, and do not add "time saved": the tool prints it only when people logged minutes.
3. Keep the last line (the log hash). Next week `factkeeper log {workspace} --expect HASH` proves that no entry was removed.

There is no confidential version. If someone asks for one, say that confidential findings are in the console for people who may read them.
