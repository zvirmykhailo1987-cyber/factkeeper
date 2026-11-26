# Guide: writing pages the checker understands (one page)

1. One page per client, deal or person, in `{page_folders}`. Start with a block like this:

```
---
type: deal
client: Northgate Athletics
updated: 2026-10-01
access: internal
---
```

2. Required fields by type: {required}. A field in the block or a plain sentence both count.
3. Write values in full once: amount with currency and period ("€52,000 per year"), dates with the year.
4. Link every page from the index or from another page.
5. A page that is itself the rule (a policy) gets `source_of_truth: true`. Other pages are then checked against it.
6. Confidential? `access: confidential`. It is then checked only on your own machine, never shown to a model, never in a report.
