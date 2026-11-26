---
name: answer-from-sources
description: Answer a question about a client, deal, person or decision with the current value, its source and what it was before. Use for "what do they pay?", "when does it end?", "who owns this account?", "since when?".
---

# Answer from sources

1. Run `factkeeper fact {workspace} --entity NAME --attr ATTR`. Attributes: {attributes}.
2. Answer with the value, the date it holds from, and the quote with file and line. Add the earlier value if there is one.
3. If `disputed` is true, say that the sources disagree and show both. Do not choose.
4. If `facts` is empty, the answer is "no source gives this". Do not look for it on the pages: a page is what we check, not what we trust.

## Never

- Give a number without its quote.
- Answer from memory or from a page.
- Use an offer, a question or a wish as a fact.
