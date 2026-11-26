# Guide: running it (one page)

**Every day.** Export the sources (contracts, mail, CRM, minutes) into `sources/`. Run `factkeeper check {workspace}`. Nothing is sent anywhere.

**Every Monday.** `factkeeper report {workspace}`. Keep the last line, the log hash.

**Every month.** `factkeeper log {workspace} --expect HASH` with last month's hash. `factkeeper handover {workspace} --out pack` rebuilds this pack and runs its tests.

**Rights.** Access levels: public, internal, confidential, set by folder in `factkeeper.toml` or on the page. The tool has no user accounts of its own: put the console behind your sign-in and pass the person's name and clearance.

**The model is optional.** Without a key everything works by rules, which miss more and ask more. With a key, `factkeeper read {workspace} --estimate` says what it would cost, and `factkeeper read {workspace} --max-usd 0.50` has the pages read next to their sources: never anything confidential, and no answer is believed whose quotes are not in the sources. Run it again after new sources; only what changed is asked again.

**Backup.** Copy the whole workspace, including `.factkeeper/state.sqlite` (decisions, changes, log).
