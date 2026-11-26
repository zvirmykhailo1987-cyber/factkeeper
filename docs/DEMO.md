# Five-minute tour

```
FACTKEEPER_DEMO=1 FACTKEEPER_COOKIE_SECURE=0 python -m factkeeper.web
```

Open http://127.0.0.1:8161. The company is invented. You look at a shared copy; the first thing you change gives you a
private one that only your browser opens.

**Minute 1: what is wrong today.** The Overview says "17 statements are wrong today, 39 findings in all". Every amount,
date, owner and status on 35 pages was compared with 88 sources, by rules: the demo has not been read by a model. "How fast the facts age" counts, month by month, the facts
that a newer contract, e-mail, CRM row or minutes changed.

**Minute 2: one finding.** Open the first of "Look at these first". Left: the page, with the wrong value marked. Right: the
source that says otherwise, with its line. Below: the exact change, as a diff in the page's own style. Press *Accept and
write*. The page is written in your copy. *See the change, or take it back* shows what was replaced and undoes it.

**Minute 3: stale, and only an offer.** In Findings choose the class *Stale*. The chart shows what the sources said over
time: hollow points are earlier values, dashed ones are offers that never became facts. Choose *Two pages disagree*: no
source settles it, so both corrections are offered and neither is recommended. Reject one; a reason is required. In *Questions* the
groups are in the order in which a person should look: what quotes a source, what costs money or a deadline.

**Minute 4: make a page stale yourself.** *Add a file*, source, name `2026-10-29-call.md`, text:

> Call with Ostrava Hoops, 29 October 2026. Agreed: the notice period for Ostrava Hoops Matchday Live is now 45 days.

The check runs again at once. Look at the page `pages/deals/ostrava-hoops-matchday-live.md`: its notice period is now
compared with 45 days.

**Minute 5: who sees what.** At the left bottom switch the role. A *Viewer* reads and cannot decide. An *Owner* also sees
the confidential pages; look at the Weekly report as Owner: they are still not in it. *Log* shows every decision, each row
carrying the hash of the row before. *Quality* starts with the two blind tests. *Access and limits* lists what
was never tested against a live service.

The same from a terminal:

```
python -m factkeeper check data/demo --class stale
python -m factkeeper fact data/demo --entity "Ostrava Hoops Matchday Live" --attr notice
python -m factkeeper report data/demo --audience public
python -m factkeeper handover data/demo --out pack
python -m factkeeper read data/demo --estimate        # what a model reading would cost; asks nothing
```
