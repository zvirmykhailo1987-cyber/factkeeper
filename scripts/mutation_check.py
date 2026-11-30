# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Break the code on purpose and check that the tests notice. Writes docs/mutation-results.json.

Coverage says a line ran. This says a test fails when the line is wrong. Each mutation removes one guarantee from a
temporary copy of the project and the test suite (without the slow hostile-file tests) runs against that copy. A
mutation nothing catches is reported as "survived", not hidden: the fix is a missing test, never deleting the mutation.

    python scripts/mutation_check.py                # all of them, three copies at a time
    python scripts/mutation_check.py --only WORDS   # those whose name contains WORDS, nothing written
    python scripts/mutation_check.py --shard 2/4    # every fourth one, nothing written (CI runs four shards side by side)
    python scripts/mutation_check.py --again        # only those that survived the last full run; the file is updated
    python scripts/mutation_check.py --check        # only verify that every mutation still applies to the code
"""

from __future__ import annotations

import datetime as dt
import json
import os
import queue
import re
import shutil
import subprocess  # nosec B404 - runs this repo's own test suite only
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COPIES = int(os.environ.get("MUTATION_COPIES", "3"))
SKIP = {".venv", ".git", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".hypothesis", ".coverage", "htmlcov"}
S = "src/factkeeper/"

MUTATIONS = [
    # what counts as the same value
    ("Two currencies count as equal", S + "values.py", "    if a.currency and b.currency and a.currency != b.currency:\n        return False\n", ""),
    ("A monthly price is compared with a yearly one as if equal in period", S + "values.py", "            return abs(ya - yb) <= wide\n", "            return abs(a.amount - b.amount) <= wide\n"),
    ("Net and gross amounts are compared", S + "values.py", "    if a.taxed and b.taxed and a.taxed != b.taxed:\n        return None\n", ""),
    ("Dates that only touch are different", S + "values.py", "    if a.lo <= b.hi and b.lo <= a.hi:\n        return True\n", "    if a.lo == b.lo and a.hi == b.hi:\n        return True\n"),
    ("Durations must match to the day", S + "values.py", 'max(a.days, b.days) * Decimal("0.03")', 'max(a.days, b.days) * Decimal("0.00")'),
    # which source wins
    ("The oldest source wins", S + "check.py", "dated = sorted((c for c in said if c.when and not c.undated), key=lambda c: (c.when or EPOCH, c.authority, c.score))", "dated = sorted((c for c in said if c.when and not c.undated), key=lambda c: (-(c.when or EPOCH).toordinal(), c.authority, c.score))"),
    ("A casual mail outranks a contract", S + "check.py", "    if new.authority >= 3 or new.authority >= old.authority:\n        return True\n", "    if True:\n        return True\n"),
    ("An undated row can change a fact", S + "check.py", "dated = sorted((c for c in said if c.when and not c.undated), key", "dated = sorted((c for c in said if c.when), key"),
    ("A draft contract counts as signed", S + "check.py", '            if re.search(r"\\bdraft\\b|not executed", d.title + d.meta.get("status", "") + d.raw[:200], re.I):\n                continue\n', ""),
    ("A source-of-truth page has no standing", S + "check.py", "                    c.authority = 4\n", "                    c.authority = 0\n"),
    ("Sources that contradict each other are settled silently", S + "check.py", "            later = [d for d in fact.disputed if same(self.reg, c.value, d.value, term)]\n", "            later = []\n"),
    # verdicts
    ("A superseded value is called contradicted", S + "check.py", "            if older:\n                return Verdict(\n", "            if not older and False:\n                return Verdict(\n"),
    ("An offer settles a fact", S + "check.py", "        said = [c for c in claims if c.mode == ASSERTED]\n", "        said = [c for c in claims if c.mode in (ASSERTED, PROPOSED)]\n"),
    ("A page that marks itself as a plan is checked as a fact", S + "check.py", '        if c.mode != ASSERTED:\n            return Verdict(c, "not_checked", f"written as {c.mode}", [])\n', ""),
    ("A statement about nobody is blamed on somebody", S + "check.py", '        if not c.scope:\n            return Verdict(c, "not_checked", "the text does not say what it is about", [])\n', '        if not c.scope:\n            return Verdict(c, "unsupported", "x", [])\n'),
    ("An unclear text is accused instead of asked about", S + "check.py", "        c, cur = vd.claim, vd.correct\n        unclear =", "        c, cur = vd.claim, vd.correct\n        return vd\n        unclear ="),
    ("Two pages that disagree are two unsupported statements", S + "check.py", "        for f, ids in self._disagreements(verdicts):\n", "        for f, ids in []:\n"),
    ("The same mistake twice on a page is two findings", S + "check.py", "            if k in out:\n                first = out[k]\n", "            if False:\n                first = out[k]\n"),
    # reading
    ("A negated statement is read as a fact", S + "extract.py", "        if lx.REJECT.search(rest):\n            return NEGATED, change, agreed\n", ""),
    ("A question is read as a fact", S + "extract.py", "        if soft or lx.QUESTION.search(text) or (lx.HEDGE.search(rest) and not strong):\n            return PROPOSED, change, agreed\n", ""),
    ("'Agreed' above a quoted offer is ignored", S + "extract.py", "    if not own or not quoted or not affirms(\" \".join(s.text for s in own)):\n        return\n", "    return\n"),
    ("Any reply accepts a quoted offer", S + "extract.py", "    if not own or not quoted or not affirms(\" \".join(s.text for s in own)):\n        return\n", "    if not own or not quoted:\n        return\n"),
    ("An accepted offer keeps the date it was made", S + "extract.py", "c.mode, c.when, c.authority, c.agreed, c.change = ASSERTED, reply.when or c.when, 3, True, True", "c.mode, c.when, c.authority, c.agreed, c.change = ASSERTED, c.when, 3, True, True"),
    ("'I will be your account manager' is written on the page as it stands", S + "extract.py", '        c.shown = who.name  # the text says "I"; a page is given the name\n', ""),
    # access levels
    ("The level of a finding ignores its sources", S + "check.py", "        return max(levels, key=RANK.__getitem__, default=\"internal\")\n", "        return levels[0] if levels else \"internal\"\n"),
    ("Everybody may read everything", S + "service.py", "        return RANK[level] <= RANK[self.clearance]\n", "        return True\n"),
    # reading with a model
    ("A quote is not looked up", S + "verify.py", "        hit = next((t for t in shown if want in plain(t)), None)", "        hit = next((t for t in shown), str(raw.get('text')))"),
    ("A quote may stand on any line of the source", S + "verify.py", "for n, t in p.lines if n == line]", "for n, t in p.lines]"),
    ("A quote may come from a file that was not shown", S + "verify.py", "        shown = [t for p in batch.passages if p.doc == doc", "        shown = [t for p in self.lib.passages if p.doc.startswith('sources')"),
    ("The words need not be on the page", S + "verify.py", "        if span is None:\n            return Dropped(batch.page, unit.id,", "        span = span or (0, 1)\n        if span is None:\n            return Dropped(batch.page, unit.id,"),
    ("An equal value is a contradiction", S + "verify.py", "        opposing = [q for q in good if self._differs(r, q.value) is True]", "        opposing = list(good)"),
    ("A newer source that agrees is ignored", S + "verify.py", "w > cur.when and a >= min(3, cur.authority) for w, a in older):", "False for w, a in older):"),
    ("A remark in passing outranks a contract", S + "verify.py", "            if cur.authority < 3 and cur.authority < top and not moving:\n", "            if False:\n"),
    ("Dates are not needed for stale", S + "verify.py", "            if cur.when is None or undated or any(w is not None and w >= cur.when for w, _ in older):\n", "            if False:\n"),
    ("'No source' needs no complete reading", S + "verify.py", "        if not batch.covered.get(r.unit.id):\n", "        if False:\n"),
    ("'No source' is believed against the rules", S + "verify.py", 'if any(x.verdict in ("supported", "weak", "contradicted", "stale", "unsure") for x in mine):', "if False:"),
    ("'No source' is not searched for by code", S + "verify.py", "            if self._occurs(r,", "            if False and self._occurs(r,"),
    ("A plan on the page is accused", S + "verify.py", "                return None  # the page itself calls it an offer, a plan or the past\n", "                pass\n"),
    ("A hidden source does not spoil completeness", S + "passages.py", " and not (u.subjects & lib.hidden) for u in us}", " for u in us}"),
    ("What did not fit does not spoil completeness", S + "passages.py", "bool(u.subjects) and lib.about(u.subjects) <= got and", "bool(u.subjects) and"),
    ("File names reach the model", S + "reading.py", '            names[f"S{len(names) + 1}"] = p.doc', "            names[p.doc] = p.doc"),
    ("Duplicates need no quotes", S + "reading.py", '                return None, "a quote is not on the page it names"', "                pass"),
    ("Two named things that differ in a word are merged", S + "reading.py", '            return False, "the names differ in a word that tells two things apart"', "            pass"),
    ("Pages disagree about equal values", S + "reading.py", "        if differ is False:\n            return None\n", ""),
    ("An unnamed difference between pages is a finding", S + "reading.py", 'if differ is None or va is None or vb is None or kind == "other":', "if False:"),
    ("Kept answers are believed without the files", S + "reading.py", "            got = self.check.judge(b, names, x | {\"id\": u.id} if isinstance(x, dict) else x)\n            if isinstance(got, verify.Dropped):\n                self.out.dropped.append(got)", "            got = self.check.judge(b, names, x | {\"id\": u.id, \"quotes\": []} if isinstance(x, dict) else x)\n            if isinstance(got, verify.Dropped):\n                self.out.dropped.append(got)"),
    ("The model silences a finding without a quote", S + "verify.py", '        r.why = r.why or "the quotes do not contain the page\'s value"\n', '        r.verdict = "supported"\n'),
    ("Rules accuse where they find no source", S + "check.py", '            if vd.verdict in ("contradicted", "stale"):\n                findings.append(self._finding(vd))', '            if vd.verdict in ("contradicted", "stale", "unsupported"):\n                findings.append(self._finding(vd))'),
    # what a model may cost
    ("A recorded answer is not reused", S + "llm.py", "        if (kept := self.cached(purpose, version, system, text, schema)) is not None:\n", "        if (kept := None) is not None:\n"),
    ("A run above the estimate starts anyway", S + "cli.py", '    if not a.replay_only and est["usd_total"] > cap and not a.partial:\n', "    if False:\n"),
    ("The key of the file wins over the process", S + "llm.py", "if sep and value and name in KEYS and name not in os.environ:", "if sep and value and name in KEYS:"),
    # writing
    ("A page that changed since is overwritten", S + "store.py", "            if sha(before) != expected_sha:\n", "            if False:\n"),
    ("The log does not link to the row before", S + "store.py", "            if seq != n or p != prev or h != _digest(prev, seq, at, actor, action, subject, data):\n", "            if seq != n:\n"),
    ("A log cut short passes", S + "store.py", "        prev, n, seen = GENESIS, 0, not expect_head\n", "        prev, n, seen = GENESIS, 0, True\n"),
    ("An interrupted write is forgotten", S + "store.py", '            if now == after:\n                self._finish(jid, "confirmed after an interrupted write")\n', '            if False:\n                self._finish(jid, "confirmed after an interrupted write")\n'),
    ("A rejection needs no reason", S + "store.py", "        if not reason.strip():\n            raise StoreError(", "        if False:\n            raise StoreError("),
    ("A formula can be written into a sheet", S + "propose.py", '        if re.match(r"[=+\\-@\\t]", text) and not re.fullmatch(r"-?\\d[\\d.,]*", text):\n', "        if False:\n"),
    ("HTML pages are written without escaping", S + "propose.py", "        return html.escape(text, quote=False)\n", "        return text\n"),
    # the console
    ("Changes are not limited in number", S + "web.py", "        if not posts.allow(ip):\n", "        if False:\n"),
    ("Scripts are allowed", S + "web.py", "script-src 'none'", "script-src 'self'"),
    ("Old private copies are kept forever", S + "sessions.py", "        for sid in [s for s, (_, _, t) in self.open.items() if now - t > self.ttl_s]:\n", "        for sid in []:\n"),
    ("The answer key is copied into the demo", S + "sessions.py", 'shutil.ignore_patterns(".factkeeper", "truth.json")', 'shutil.ignore_patterns(".factkeeper")'),
    # scoring
    ("The evaluation counts one finding for two faults", S + "evals.py", "            if j not in used and matches(h, f, raws):\n", "            if matches(h, f, raws):\n"),
    ("The evaluation forgives the wrong class", S + "evals.py", '    if h.cls != fault["class"]:\n        return False\n', ""),
    ("A wrong correction counts as right", S + "evals.py", "            ok = h.finding.correct is not None and same_plain(h.finding.correct, h.finding.correct_shown, f[\"correct\"])\n", "            ok = True\n"),
    # added after the audit: money
    ("A reservation is not checked against the cap", S + "ledger.py", "            if w > left:\n", "            if False:\n"),
    ("What other runs spent is not counted", S + "ledger.py", "            left = min(self.cap - self._sum(con), ", "            left = min(self.cap - self._sum(con, self.run), "),
    ("A call in the air is not counted", S + "ledger.py", "CASE state WHEN 'reserved' THEN worst ELSE billed END", "CASE state WHEN 'reserved' THEN 0 ELSE billed END"),
    ("An answer of unknown cost is free", S + "ledger.py", '(worst, "unknown") if usd is None', '(0, "unknown") if usd is None'),
    ("A run forgets its own spending when the record is taken away", S + "ledger.py", "max(self._sum(con, self.run), sum(self._mine.values()))", "self._sum(con, self.run)"),
    ("Two processes may reserve at once", S + "ledger.py", '                con.execute("BEGIN IMMEDIATE")\n', '                con.execute("BEGIN")\n'),
    ("A provider that overbills is asked again", S + "ledger.py", "            if over:\n", "            if False:\n"),
    ("nan is a cap", S + "ledger.py", "    if not math.isfinite(n) or n < least or n > MOST:\n", "    if n < least or n > MOST:\n"),
    ("The schema is not in the worst case", S + "llm.py", "return sent + 2 * len(json.dumps(schema).encode()) + OVERHEAD", "return sent + OVERHEAD"),
    ("The worst case is an eighth", S + "llm.py", "        return self.cost(self.prompt(system, text, schema), max_tokens)\n", "        return self.cost(self.prompt(system, text, schema) // 8, max_tokens // 8)\n"),
    ("A failed answer is not billed", S + "llm.py", "            self._settle(rid, *self.floor(system, text, schema, tin, tout, out) if exc.usage else (None, None))\n", "            self.ledger.release(rid)\n"),
    ("A failure of the library is not billed", S + "llm.py", "            self._settle(rid, None, None)\n", "            self.ledger.release(rid)\n"),
    ("A price of nothing is a price", S + "llm.py", "        self.provider.price = price(*self.provider.price)\n", ""),
    ("Thinking is not billed", S + "llm.py", '"candidatesTokenCount", "thoughtsTokenCount"', '"candidatesTokenCount"'),
    ("The SDK retries behind the record", S + "llm.py", "max_retries=0", "max_retries=2"),
    ("Errors repeat what the server said", S + "llm.py", "            raise LLMUnavailable(f\"{type(exc).__name__} {getattr(exc, 'status_code', '')}\".strip()) from None\n", '            raise LLMUnavailable(f"{type(exc).__name__}: {exc}") from None\n'),
    ("A long request is sent", S + "llm.py", "        if (size := self.prompt(system, text, schema)) > MAX_PROMPT:\n", "        if (size := 0) > MAX_PROMPT:\n"),
    ("A long prompt is billed at the short price", S + "llm.py", "        if tokens_in > MAX_PROMPT:\n            pin, pout", "        if False:\n            pin, pout"),
    ("A reading sends requests that are too long", S + "reading.py", "    if _fits(r) or len(items) == 1:\n", "    if True:\n"),
    ("Two models have two records", S + "model_evals.py", "    return first, llm.Client(llm.provider_from_env(llm.STRONG_MODEL), cassette, ledger=ledger)", "    return first, llm.Client(llm.provider_from_env(llm.STRONG_MODEL), cassette)"),
    ("The workspace has no record of its own", S + "cli.py", 'Ledger(root / ".factkeeper" / "spend.sqlite", cfg.max_usd, a.max_usd)', "Ledger(None, cfg.max_usd, a.max_usd)"),
    ("Cut answers multiply without end", S + "reading.py", "self.splits + 2 <= SPLITS and not stop", "not stop"),
    ("A cut answer is given up", S + "reading.py", "            if len(units) > 1 and self.splits + 2 <= SPLITS and not stop:", "            if False:"),
    ("Failures in a row do not stop a run", S + "reading.py", "            if self.down >= IN_A_ROW:\n", "            if False:\n"),
    ("Many failures do not stop a run", S + "reading.py", "            elif self.bad >= IN_ALL:\n", "            elif False:\n"),
    ("Answers that hold nothing do not stop a run", S + "reading.py", "        if self.empty >= NOTHING:\n", "        if False:\n"),
    # confidentiality
    ("A marking nobody understands is ignored", S + "documents.py", '        doc.access, doc.unsure = "confidential", m.unsure\n', "        doc.unsure = m.unsure\n"),
    ("A marking can open a closed folder", S + "documents.py", "(not explicit or marking.RANK[m.level] > marking.RANK[doc.access])", "(True)"),
    ("Letters of other alphabets hide a marking", S + "marking.py", "    out = [t, t.translate(_TWINS)]\n", "    out = [t, t]\n"),
    ("Hidden characters hide a marking", S + "marking.py", '    t = _HIDDEN.sub("", unicodedata.normalize("NFKC", text.translate(_LUNATE)))\n', '    t = unicodedata.normalize("NFKC", text.translate(_LUNATE))\n'),
    ("The name of a folder is no marking", S + "documents.py", "    marking.path(m, doc.path)\n", ""),
    ("A folder is kept back only as it is spelled", S + "workspace.py", '    p = "/" + path.replace("\\\\", "/").casefold().strip("/")\n', '    p = "/" + path.strip("/")\n'),
    ("A typo in the config is ignored", S + "workspace.py", "    if bad := set(raw) - set(_SECTIONS):\n", "    if bad := set():\n"),
    ("A reply to a confidential mail is open", S + "workspace.py", "            if answers or said & _sayings(d):\n", "            if False:\n"),
    ("An open reply that repeats a confidential mail is open", S + "workspace.py", "            if answers or said & _sayings(d):\n", "            if answers:\n"),
    ("What was let go stays open when it changes", S + "workspace.py", "cfg.released.get(path) == hashlib.sha256(data).hexdigest()", "path in cfg.released"),
    ("Views hold every file", S + "workspace.py", "    docs = {p: d for p, d in a.docs.items() if check.RANK[d.access] <= top}\n", "    docs = dict(a.docs)\n"),
    ("Everybody is shown the analysis of all files", S + "service.py", "        return self.at(user.clearance)\n", "        return self.analysis\n"),
    ("A hidden file that knows better is not asked", S + "service.py", "        if not any(_place(x) == _place(f) and x.correct_shown == f.correct_shown for x in full.findings):\n", "        if False:\n"),
    ("A confidential value is copied into an open page", S + "propose.py", "    if any(RANK[a.docs[x].access] > level for x in p.told if x in a.docs):\n", "    if False:\n"),
    ("A missing field is filled from a confidential source", S + "propose.py", "        return [replace(_add_field(doc, f.attr, text, quotes), told=told)]\n", "        return [_add_field(doc, f.attr, text, quotes)]\n"),
    ("The path of a confidential page is written into an open one", S + "propose.py", "        return [replace(p, told=set(f.related))]\n", "        return [p]\n"),
    ("A value of a confidential page is written into an open one", S + "propose.py", "                    {right.doc},\n", "                    set(),\n"),
    ("A log shows what one may not read", S + "service.py", "        return [r for r in self.store.audit(limit) if self.may_see(user, r.data, r.subject)]\n", "        return list(self.store.audit(limit))\n"),
    ("A change is shown to anybody", S + "service.py", "        if not self.may_see(user, {**data.get(\"finding\", data), \"access\": access}, entry[\"path\"]):\n", "        if False:\n"),
    ("A record keeps the level it was made with", S + "service.py", "        return all(user.may_read(self.level_of(p)) for p in known)\n", "        return True\n"),
    ("The log numbers show the gaps", S + "cli.py", "        no = r.seq if all_ else len(rows) - n\n", "        no = r.seq\n"),
    ("Stored answers outlive the opening of a file", S + "service.py", "    if secret and (home / \"answers\").is_dir():\n", "    if False:\n"),
    ("Stored readings outlive the opening of a file", S + "service.py", "        elif store.purge(secret):\n", "        elif False:\n"),
    ("Answers that do not say what they held are kept", S + "llm.py", "        except (OSError, ValueError, KeyError, TypeError):\n            keep = False\n", "        except (OSError, ValueError, KeyError, TypeError):\n            keep = True\n"),
    ("Names of files reach the model in the text", S + "passages.py", '        return self.rx.sub("(file)", text) if self.rx else text\n', "        return text\n"),
    ("Where links go reaches the model", S + "passages.py", '        text = re.sub(r"\\]\\([^()\\s]{0,400}\\)", "]", text)\n', ""),
    ("A line that leads to a hidden file is sent", S + "passages.py", "            if self.names.leads_away(d, n, raw):\n                continue\n", ""),
    ("The date in a file name reaches the model", S + "reading.py", "    return d.when.isoformat() if d.when and not d.named_when else None\n", "    return d.when.isoformat() if d.when else None\n"),
    ("A model is shown the workspace with its confidential files", S + "cli.py", '    docs = workspace.visible(full, "internal")', "    docs = full"),
    # verification
    ("Part of a number is the number", S + "verify.py", "    return (m.start(), m.end()) if m else None\n", "    return (max(0, t.lower().find(want.lower())), t.lower().find(want.lower()) + len(want)) if want.lower() in t.lower() else None\n"),
    ("The words on the page may be part of a number", S + "verify.py", "        if whole(unit.text, words) is None:\n", "        if False:\n"),
    ("The line may be about somebody else", S + "verify.py", "        if why := self.about(r, q, line):\n            return why\n", ""),
    ("A line that names only others counts", S + "verify.py", "        if names and not any(fits(n) for n in names):\n            return other\n", ""),
    ("The nearest name does not matter", S + "verify.py", '            if before and not fits(before[-1]) and p.kind != "crm":\n                return other\n', ""),
    ("A name nobody knows heads the line", S + "verify.py", "            and not self._generic(label.group(1))\n", "            and False\n"),
    ("What a line denies is a fact for a model", S + "verify.py", '        if why:\n            return f"in the quoted line the value is {why}"\n', ""),
    ("What a line denies is a fact for the rules", S + "extract.py", "            if why or (self.doc.kind in", "            if False or (self.doc.kind in"),
    ("A denial is not seen", S + "modality.py", '        return "denied"\n    if _WRONG_AFTER', '        pass\n    if _WRONG_AFTER'),
    ("A condition is not seen", S + "modality.py", '        return "conditional"\n', "        pass\n"),
    ("A limit is an amount", S + "modality.py", '        return "only a limit"\n', "        pass\n"),
    ("Quoted words are said", S + "modality.py", '            return "only quoted"\n', "            pass\n"),
    ("A file that calls itself a draft counts", S + "verify.py", "        if self._voided(d):\n            return", "        if False:\n            return"),
    ("A name is the contact", S + "verify.py", "            if why := self.settle(r, q, said) or self._wrong_kind(r, q, said) or self._role(r, q):\n", "            if why := self.settle(r, q, said) or self._wrong_kind(r, q, said):\n"),
    ("One kind of fact is taken for another", S + "verify.py", "            if why := self.settle(r, q, said) or self._wrong_kind(r, q, said) or self._role(r, q):\n", "            if why := self.settle(r, q, said) or self._role(r, q):\n"),
    ("'other' switches the kind checks off", S + "verify.py", "        return told if kind == \"other\" and told in kinds() else kind\n", "        return kind\n"),
    ("A short quote need not be a whole cell", S + "verify.py", "(len(want) < 8 and want != plain(hit) and not _cell(hit, want))", "False"),
    ("Supported takes a finding away", S + "reading.py", "    for r, x in mine:\n        same_place = [", "    findings = [f for f in findings if not any(r.verdict == 'supported' and _over(f, r) for r in res.readings)]\n    for r, x in mine:\n        same_place = ["),
    ("Another reading takes a finding away", S + "reading.py", "                questions.append(_ask(f, f\"a model reads another value in the sources: {x.correct_shown or x.shown}\", x.evidence))\n", "                findings.remove(f)\n                questions.append(_ask(f, f\"a model reads another value in the sources: {x.correct_shown or x.shown}\", x.evidence))\n"),
    ("A reading older than its sources is believed", S + "reading.py", "        if not fresh:\n            return", "        if False:\n            return"),
    ("A reading survives a change elsewhere in its source", S + "reading.py", "for p in lib.passages if p.doc in about\n", "for p in lib.passages if p.n in lib.about(u.subjects)\n"),
    ("A shared host makes two clients one", S + "reading.py", "        return {x for x in out if not _SHARED.search(x) and uses[x] <= 2}\n", "        return out\n"),
    ("A shared contact makes two clients one", S + "reading.py", "            return False, f\"the two share only a contact, ", "            return True, f\"the two share only a contact, "),
    ("Instructions inside a source reach the model", S + "passages.py", "            if i in bad:\n                self.withheld", "            if False:\n                self.withheld"),
    ("Instructions on a page reach the model", S + "passages.py", "        if i not in bad:\n            u.sent", "        if True:\n            u.sent"),
    ("Instructions in a heading reach the model", S + "passages.py", '            u.over = "" if orders(u.under) else lib.names.shown(u.under)\n', "            u.over = lib.names.shown(u.under)\n"),
    ("Instructions reach the model in requests about pairs", S + "reading.py", "for i, (n, t) in enumerate(rows) if i not in bad][:25]", "for i, (n, t) in enumerate(rows)][:25]"),
    ("Instructions over two lines reach the model", S + "passages.py", "        for k in (2, 3):\n", "        for k in ():\n"),
    # writing
    ("A correction is not read back", S + "propose.py", "            reads_back(a, f, p)\n", ""),
    ("What is written need not be what was shown", S + "service.py", "            if shown and shown != p.digest(target.raw):\n", "            if False:\n"),
    ("The page may stay wrong after a correction", S + "service.py", '        if worse:\n', "        if False:\n"),
    ("Dates are always written day first", S + "propose.py", "(d.day, d.month) if a > 12 or (b <= 12 and day_first) else (d.month, d.day)", "(d.day, d.month)"),
    ("A value split by formatting is overwritten", S + "propose.py", '    if " ".join(raw.split()) == " ".join(shown.split()):\n        return Edit', "    if True:\n        return Edit"),
    ("A value that stands there twice is half corrected", S + "propose.py", "        if _said_again(old.raw, e.start, e.end, was):\n", "        if False:\n"),
    ("A mistake that comes back stays hidden", S + "service.py", 'state = "open" if d is None or d["status"] == "accepted" else d["status"]', 'state = "open" if d is None else d["status"]'),
    ("Undo overwrites later edits", S + "store.py", 'target = before if now == after else _unpatch(now, before, after) if kind == "accept" else None\n', "target = before\n"),
    ("Undo takes the first of several places", S + "store.py", "len(hits) != 1 or len(twins) != 1", "len(hits) < 1 or len(twins) < 1"),
    ("Undo ignores the heading", S + "store.py", " or _headings(cur, hits[0] + j1 - a) != _headings(new, j1)", ""),
    ("Undo ignores the neighbours", S + "store.py", "        a = max(0, j1 - 2)\n", "        a = j1\n"),
    ("Undo writes from a record that was changed", S + "store.py", "            if not self._logged(jid, path, before, after) or not self.verify()[\"ok\"]:\n", "            if False:\n"),
    ("Two processes write at once", S + "store.py", '                    con.execute("BEGIN EXCLUSIVE")\n', "                    pass\n"),
    ("A finding is accepted twice", S + "store.py", "            if had is not None and not (again and had[\"status\"] == \"accepted\"):\n", "            if False:\n"),
    ("A correction may write outside pages/", S + "store.py", "        if not any(p.is_relative_to(x.resolve()) for x in inside):\n", "        if False:\n"),
    ("A row of the log can be replaced", S + "store.py", "CREATE TRIGGER IF NOT EXISTS audit_in_order BEFORE INSERT ON audit", "CREATE TRIGGER IF NOT EXISTS audit_in_order AFTER DELETE ON minutes"),
    ("The log does not vouch for decisions", S + "store.py", '            return "the decisions are not those of the log"\n', "            pass\n"),
    ("The log does not vouch for writes", S + "store.py", '                return f"change {jid} is not the one of the log"\n', "                pass\n"),
    ("The log does not vouch for minutes", S + "store.py", '            return "the minutes are not those of the log"\n', "            pass\n"),
    ("Nobody can decide", S + "service.py", "        if not user.name.strip():\n", "        if False:\n"),
    ("A reader can decide", S + "service.py", "        if not user.can_decide:\n            raise NotAllowed(\"read only\")\n        if not user.name", "        if not user.name"),
    ("An import is not logged as a change", S + "gworkspace.py", "    try:\n        jid = store.bring(rel, data, actor, doc.access)\n", "    try:\n        jid = 0\n        p.parent.mkdir(parents=True, exist_ok=True)\n        p.write_bytes(data)\n"),
    ("Two names become one file", S + "gworkspace.py", "            if taken.get(rel.casefold(), origin) != origin:\n", "            if False:\n"),
    ("One broken file takes the others along", S + "workspace.py", "        except Exception as exc:  # one broken file must not take the others with it\n", "        except ZeroDivisionError as exc:\n"),
    ("Folders that lead out are followed", S + "workspace.py", " and not (here / d).is_junction()", " and not (here / d).is_mount()"),
    ("Pages crowd the sources out", S + "workspace.py", "        out += mine[:MAX_FILES]\n", "        out = (out + mine)[:MAX_FILES]\n"),
    ("A class that does not exist passes", S + "cli.py", "    if not got or (bad := [x for x in got if x not in check.CLASSES]):\n", "    if not got or (bad := []):\n"),
    # the console
    ("A form works without its token", S + "web.py", "        if request.state.new or not ss.csrf_ok(request.state.sid, token):\n", "        if False:\n"),
    ("Reading is not limited in number", S + "web.py", '        elif limited and not gets.allow(request.client.host if request.client else "?"):\n', "        elif False:\n"),
    ("The console answers to any name", S + "web.py", '        if "*" not in hosts and host not in hosts:', "        if False:"),
    ("A large body is read", S + "web.py", "        elif too_big:", "        elif False:"),
    ("A visitor may choose a session", S + "sessions.py", "        ok = bool(_SID.match(sid)) and hmac.compare_digest(", "        ok = bool(_SID.match(sid)) or hmac.compare_digest("),
    ("A newcomer takes the copy of somebody at work", S + "sessions.py", "            if now - self.open[oldest][2] < IDLE_S:\n", "            if False:\n"),
    ("A copy is closed under a request", S + "sessions.py", "if all_ or now - x[2] > GRACE_S]:", "if True]:"),
    ("Visitors share one copy", S + "sessions.py", '                root = Path(self.tmp.name) / f"s-{secrets.token_hex(12)}"\n', '                root = Path(self.tmp.name) / "base"\n                desk = self.base\n                self.open[sid] = (desk, root, time.time())\n                return desk\n'),
    # questions and scoring
    ("Questions are shown in the order of the pages", S + "triage.py", "    out.sort(key=lambda g: (-g.score, ", "    out.sort(key=lambda g: (0, "),
    ("A question is left out of its group", S + "triage.py", "[q for _, q in scored]", "[q for _, q in scored][:1]"),
    ("A correction that writes the wrong text counts as right", S + "evals.py", '                    well = says(text, f["correct"], bool(getattr(analysis.cfg, "day_first", True)))\n', "                    well = True\n"),
    # the second audit
    ("A part of the fee is the whole fee", S + "values.py", "    if a.part != b.part:\n        return None", "    if False:\n        return None"),
    ("A fee for a period is the same as the fee in all", S + "values.py", "    if abs(a.amount - b.amount) <= tol and (a.period in whole) != (b.period in whole):", "    if False:"),
    ("A monthly fee that makes the yearly figure is the same", S + "values.py", "                return None  # a monthly fee", "                return True  # a monthly fee"),
    ("Each is the same as no period", S + "values.py", 'or ("piece" in per_thing and len(per_thing) == len({a.period, b.period}))', 'or "piece" in {a.period, b.period}'),
    ("A first instalment is not seen", S + "values.py", "        part = bool(_PART_AFTER.match(after) or _PART_BEFORE.search(before))", "        part = False"),
    ("Business days are days", S + "values.py", '    if "business" in (a.basis, b.basis) and a.basis != b.basis:', "    if False:"),
    ("Working days are not seen", S + "values.py", '            if basis in ("business", "working", "banking")\n', '            if basis in ()\n'),
    ("A bracket in a folder pattern is a wildcard", S + "workspace.py", '    g = re.sub(r"[\\[\\]]", lambda m: f"[{m.group(0)}]", g)', "    pass"),
    ("A folder pattern that keeps nothing back is not reported", S + "workspace.py", "        if not any(matches(p, glob) for p, _ in found):", "        if False:"),
    ("A strike-through letter hides a marking", S + "marking.py", '    t = "".join(c for c in t if unicodedata.category(c) not in ("Mn", "Me", "Cf"))', "    pass"),
    ("A digit for a letter hides a marking", S + "marking.py", '    out.append(re.sub(r"(?<!', '    out.append(out[1] or re.sub(r"(?<!'),
    ("Letters with dots between them hide a marking", S + "marking.py", r'    return re.sub(r"\b(?:\w[ .\-_*·•|/+~]){5,40}\w\b"', r'    return re.sub(r"\b(?:\w[ ]){5,40}\w\b"'),
    ("A lunate sigma hides a marking", S + "marking.py", 'unicodedata.normalize("NFKC", text.translate(_LUNATE))', 'unicodedata.normalize("NFKC", text)'),
    ("Internal use is no limit", S + "marking.py", "            elif (_LIMIT.search(t) and not (contract and _CLAUSE.search(t))) or (", "            elif False or ("),
    ("Board members only is no limit", S + "marking.py", "and _ONLY.match(t)\n", "and False\n"),
    ("An unknown access in the middle of a text is no doubt", S + "marking.py", "                elif len(value.split()) <= 8:\n                    m.doubt", "                elif False:\n                    m.doubt"),
    ("CONFIDENZIALE is no marking", S + "marking.py", '    r"confidenzial[ei]|', '    r"'),
    ("Секретно is no marking", S + "marking.py", '    r"секретн|не для', '    r"не для'),
    ("A folder named Secret is no marking", S + "marking.py", r'    r"secret[oa]?s?|segret[oaie]|', r'    r"segret[oaie]|'),
    ("The HTML part of a mail is not looked at", S + "documents.py", "            marking.lines(mark, rows, False)", "            pass"),
    ("The text of an image is not looked at", S + "marking.py", "x not in had), *said], meta", "x not in had)], meta"),
    ("A header of another name is not looked at", S + "documents.py", "        marking.any_header(mark, pairs)\n", ""),
    ("A second subject is not looked at", S + "documents.py", '                marking.subject(mark, re.sub(r"\\s+", " ", value))', "                pass"),
    ("A name with one typing error is not found", S + "entities.py", "    return {w, *(w[:i] + w[i + 1 :] for i in range(len(w)))}", "    return {w}"),
    ("A deal is filed under a name that is merged away", S + "entities.py", "                    deals[self.rep(e.parent)].add(self.rep(e.id))", "                    deals[e.parent].add(e.id)"),
    ("A provider that reports one token is believed", S + "llm.py", "        return max(tokens_in, -(-sent // BYTES_PER_TOKEN)), max(tokens_out, out)", "        return tokens_in, tokens_out"),
    ("An answer cut at the limit is billed by what is reported", S + "llm.py", "            out = max_tokens if isinstance(exc, Truncated) else 0", "            out = 0"),
    ("A cache write costs what a read costs", S + "llm.py", "plain + 2 * (written or 0)", "plain + (written or 0)"),
    ("The old figure of a change needs its own period", S + "check.py", "    if r is None and isinstance(a, v.Money) and isinstance(b, v.Money) and None in (a.period, b.period) and a.part == b.part:", "    if False:"),
    ("The value a change replaced is quoted as the current one", S + "check.py", "                x is not c and (x.when or EPOCH) >= (c.when or EPOCH) and any(", "                False and (x.when or EPOCH) >= (c.when or EPOCH) and any("),
    ("An agent's name is resolved with all files", S + "service.py", "        v = self.view(user).registry", "        v = a.registry"),
    ("So far is no old value", S + "verify.py", "        if isinstance(r.value, v.Text):  # 'Head", "        if False:  # 'Head"),
]  # fmt: skip

# A junction exists only on Windows: elsewhere the symlink test before it already stops the folder, so nothing can fail
WINDOWS_ONLY = {"Folders that lead out are followed"}


def copy_project(target: Path) -> None:
    shutil.copytree(ROOT, target, ignore=lambda _d, names: [n for n in names if n in SKIP], dirs_exist_ok=True)


# tests that are run first for a file, so that a caught bug is caught quickly; a survivor has passed all of them
LIKELY = {
    "ledger.py": ["money"], "llm.py": ["round3", "money", "access", "model"], "marking.py": ["round3", "access"], "modality.py": ["liars"], "verify.py": ["liars", "model"], "passages.py": ["liars", "model"], "reading.py": ["liars", "model", "money"],
    "store.py": ["undo", "writing"], "propose.py": ["undo", "access", "checking"], "service.py": ["round3", "access", "undo", "writing"], "workspace.py": ["round3", "access", "undo"], "documents.py": ["round3", "access", "documents"], "gworkspace.py": ["undo", "documents"],
    "cli.py": ["access", "undo", "money", "around", "model"], "model_evals.py": ["money", "model"], "web.py": ["web"], "sessions.py": ["web"], "triage.py": ["hostile"], "evals.py": ["around"], "check.py": ["checking", "unseen_texts"],
    "extract.py": ["reading", "liars", "unseen_texts"], "values.py": ["values", "round3"], "report.py": ["writing", "access"], "entities.py": ["round3", "checking"],
}  # fmt: skip


def pytest(cwd: Path, files: list[str]) -> tuple[bool, str]:
    env = {
        **os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(cwd / "src"),
        "FACTKEEPER_HOME": str(cwd), "HYPOTHESIS_STORAGE_DIRECTORY": str(cwd / ".hypothesis"),
    }  # fmt: skip
    # fixed argv (this interpreter + pytest), no shell
    try:
        done = subprocess.run(  # nosec B603
            [sys.executable, "-m", "pytest", "-x", "-q", "--no-header", "-p", "no:cacheprovider", "-m", "not slow", *files],
            cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=5_400,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return False, "it did not end"
    found = re.findall(r"^FAILED (\S+)", done.stdout, re.M) or re.findall(r"^ERROR (\S+)", done.stdout, re.M)
    return done.returncode == 0, found[0] if found else ""


def run_tests(cwd: Path, relative: str = "") -> tuple[bool, str]:
    files = [f"tests/test_{x}.py" for x in LIKELY.get(Path(relative).name, [])]
    if files:
        ok, failing = pytest(cwd, files)
        if not ok:
            return ok, failing
    rest = [p.relative_to(cwd).as_posix() for p in sorted((cwd / "tests").glob("test_*.py"))]
    return pytest(cwd, [x for x in rest if x not in files])


def apply(text: str, old: str, new: str, name: str) -> str:
    if text.count(old) != 1:
        raise SystemExit(f"This mutation applies {text.count(old)} times instead of once, fix the script: {name}")
    return text.replace(old, new, 1)


def main() -> None:
    for name, relative, old, new in MUTATIONS:
        apply((ROOT / relative).read_text(encoding="utf-8"), old, new, name)
    if "--check" in sys.argv:
        print(len(MUTATIONS), "mutations apply")
        return
    only = sys.argv[sys.argv.index("--only") + 1].lower() if "--only" in sys.argv else ""
    todo = [m for m in MUTATIONS if only in m[0].lower()]
    if sys.platform != "win32":
        print("Not on Windows, so not run here:", ", ".join(m[0] for m in todo if m[0] in WINDOWS_ONLY))
        todo = [m for m in todo if m[0] not in WINDOWS_ONLY]
    out = ROOT / "docs" / "mutation-results.json"
    before: dict[str, dict[str, object]] = {}
    if "--again" in sys.argv:
        before = {str(r["bug"]): r for r in json.loads(out.read_text(encoding="utf-8"))["results"]}
        todo = [m for m in MUTATIONS if not before.get(m[0], {}).get("caught")]
    shard = re.fullmatch(r"(\d+)/(\d+)", sys.argv[sys.argv.index("--shard") + 1]) if "--shard" in sys.argv else None
    if shard:
        todo = todo[int(shard[1]) - 1 :: int(shard[2])]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        free: queue.Queue[Path] = queue.Queue()
        for i in range(min(COPIES, len(todo))):
            work = Path(tmp) / f"copy{i}"
            copy_project(work)
            free.put(work)
        first = free.get()
        passed, failing = run_tests(first)
        free.put(first)
        if not passed:
            raise SystemExit(f"The unmodified copy does not pass ({failing}), so nothing here could be trusted.")

        def one(m: tuple[str, str, str, str]) -> dict[str, object]:
            name, relative, old, new = m
            work = free.get()
            path = work / relative
            original = path.read_text(encoding="utf-8")
            try:
                path.write_text(apply(original, old, new, name), encoding="utf-8", newline="\n")
                ok, caught_by = run_tests(work, relative)
            finally:
                path.write_text(original, encoding="utf-8", newline="\n")
                free.put(work)
            print("SURVIVED" if ok else "caught  ", name, caught_by, flush=True)
            return {"bug": name, "file": relative, "caught": not ok, "caught_by": None if ok else caught_by}

        with ThreadPoolExecutor(COPIES) as ex:
            results = list(ex.map(one, todo))
    caught = sum(bool(r["caught"]) for r in results)
    print(f"{caught} of {len(results)} caught")
    if before:
        again = {str(r["bug"]): r for r in results}
        results = [again.get(m[0]) or before[m[0]] for m in MUTATIONS]
        caught = sum(bool(r["caught"]) for r in results)
        print(f"{caught} of {len(results)} caught, with the earlier full run")
    if not only and not shard:
        summary = {"measured": dt.date.today().isoformat(), "bugs_injected": len(results), "caught": caught, "results": results}
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8", newline="\n")
    if caught != len(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
