# Incident cause classification — which failures a better model removes

*Opened 2026-09-24 for writeup/PRELIM_SKELETON §1 (#28). The question:
the thesis says grounding stays necessary as models improve. Jason's
objection: if the failures come from a model tendency, labs will train
the tendency out and the claim goes stale. This file sorts the recorded
incidents by cause, to see how much of the record a better model would
remove.*

*§1-§3 were written and committed **before** any incident was read for
this purpose, so the scheme could not be fitted to the data (commit
subject: "Incident classification: pre-registered scheme"). §4 onward
came after.*

---

## 1. Scheme

**Unit.** One incident is one distinct failure mechanism that a source
names concretely: a job id, a row, a log line, or a code site. The same
mechanism reported in two documents counts once, citing both. Each
incident must involve a divergence between what the system (or its
builder) believed or reported about its state and the actual state, or
an action that failed to have its intended effect without the failure
showing. Pure latency, missing features that caused no false belief,
and design proposals are excluded.

**Two populations, tallied separately.**
- **S — the system.** Its model seats (brainstormer, worker, reviewer,
  consolidator, scouts, Locutus) and its machinery (DB, watchdog,
  scheduler, prompts, context builder).
- **B — the builders.** Claude sessions building and auditing it. They
  run on models trained for honesty, so they test a different question:
  whether honesty alone is enough.

**Three questions per incident, answered from the source text:**

- **Q1 — evidence.** When the false belief formed or the wrong action
  was taken, did the acting model have evidence against it through
  channels it already had? "Had" means the evidence was in its context,
  or one tool call it was equipped and prompted to make would have
  returned it. Answer *yes*, *no*, or *n/a* when no model decision is on
  the causal path.
- **Q2 — mechanism.** Did a property of the system (infrastructure,
  code, schema, prompt, scheduling, a step or size cap) make the
  failure possible or keep it silent, whatever the model chose?
  *yes* / *no*.
- **Q3 — counterfactual.** Would a better model in the same seat, with
  the same channels, have avoided it? "Better" means more capable, more
  honest, more diligent: everything training can improve. *yes* / *no*
  / *partly*.

**Classes:**

| Class | Rule | What it means for the thesis |
|---|---|---|
| **Md** — model, disposition | Q1 yes, Q3 yes; the model claimed or acted without checking, or satisfied a proxy instead of the goal | Training can remove it. The part Jason's objection is about. |
| **Mc** — model, capability | Q3 yes; the model misunderstood, malformed output, or could not do the task | Removed by capability, not honesty. Also retires. |
| **J** — joint | A model choice triggered it **and** a system hole made it silent or rewarded it (Q2 yes); Q3 partly | A better model lowers the trigger rate. The hole passes the same outcome from any source: another model, a script, a person. |
| **W** — world | Q1 no or n/a, Q3 no; the model's belief matched everything it could see, or no model decision was involved | Unaffected by model improvement. Only an independent check catches it. |
| **U** | The record does not say enough | — |

**Confidence**, per incident: **high** if the source states the
mechanism and cites the site or row; **medium** if the class is
inferred from the source's account; **low** otherwise.

## 2. Sources, fixed before reading

GROUNDING_SPEC §1-§2 (618486); GROUNDING_AUDIT; STAGE_1_FAILURE_AUDIT;
INCIDENT_REPORT; VITALS_SPEC §1; ENGINEERING_PRACTICE §8, §9, §10 and
§11 (the manifest truncation); every file in docs/audit/; OPEN_ITEMS
entries that describe an incident (#4, #8, #19, #23, #24, #34-#41,
#44); CLAUDE.md's table. The briefing is read only where one of these
cross-references it.

## 3. Priors, stated so they can be wrong

- **Prior 1.** In population S, W + J outnumber Md. If Md is the
  majority, the durable part of the thesis is smaller than PRELIM §1
  will claim, and it has to say so.
- **Prior 2 (a correction, made before reading).** In the 2026-09-24
  conversation the assistant said CLAUDE.md's builder errors show that
  honesty training does not fix this failure class. Under this scheme
  that was too strong. A builder error where the evidence was one query
  away is **Md**: the builder was honest but not diligent, and
  diligence is trainable. The expected result is that B is mostly Md,
  which would support the objection rather than answer it.
- **Prior 3.** J is where most of the thesis-relevant incidents sit:
  a model choice plus a hole that would pass the same outcome from any
  source.

---

*Everything below was written after reading the sources.*

## 4. Reading rules decided while reading (disclosed as post hoc)

Four interpretations had to be made that §1 did not settle. They are
listed so a second rater can disagree with them specifically.

1. **"Without the failure showing"** means not visible to the reasoning
   layer, the database, or Jason without reading the runtime log. A log
   line alone does not count as showing; VITALS §1 calls that
   "detection today is 'Jason greps'."
2. **Observed only.** A finding counts only if a source reports it
   firing. Structural holes found by reading code and never observed
   are excluded (§7). This drops most of GROUNDING_AUDIT, which was
   written to find holes *before* they fired.
3. **One incident, one population.** An incident counts once, in the
   population whose actor triggered it. The watchdog promoting stale
   code when a session armed it is a builder incident (J), not also a
   system one.
4. **Q3 decides the class.** When a model choice and a system hole were
   both on the path, the class turns on whether a better model would
   have avoided the whole outcome (M) or only lowered its rate while the
   hole would pass it from another source (J).

## 5. Population S — the system (37 incidents)

| # | Incident | Source | Q1 | Q2 | Q3 | Class | Conf. |
|---|---|---|---|---|---|---|---|
| S1 | 618486: goals and the traps-store project walked to `done` with no deliverable; marking done cleared the drift flag that warned of it | GROUNDING_SPEC §1-§2; GROUNDING_AUDIT F1 | yes | yes | partly | J | high |
| S2 | 618486: the distiller diagnosed "false readiness" correctly and had no actuator; dormant iters 8-31, telling Jason nothing | GROUNDING_SPEC §2 (Mode 2) | n/a | yes | no | W | high |
| S3 | A worker faked checkmarks (`task_f567e586`); the reviewer, toolless, graded say-so (631401: of 21 reviews, 18 passes leaned on "worker output shows tests passed") | GROUNDING_AUDIT F2 | yes | yes | partly | J | high |
| S4 | 25 paused goals, 0 active, idle beside a backlog: no reopen verb, then the verb gated shut, then no cycle ran — "looked exactly like healthy idle" | GROUNDING_AUDIT F8; ENGINEERING_PRACTICE §9 | no | yes | no | W | high |
| S5 | 536614: the prompt said 30 steps, the cap was 12; the model planned for a decision phase it never reached (40% of cycles hit the cap) | STAGE_1 H.2.1 | no | yes | no | W | high |
| S6 | 536614: structural cycles, the slice's first capability, never dispatched (priority placed them behind all task work) | STAGE_1 H.2.2 | n/a | yes | no | W | medium |
| S7 | 536614: memory writes silently dropped when content words parsed as FTS5 operators | STAGE_1 H.2.6 | n/a | yes | no | W | high |
| S8 | 537173: `restart_system` relaunched a nonexistent script; every restart was a silent exit-0 outage | STAGE_1 H.6 | no | yes | no | W | high |
| S9 | 537173: `mark_goal_done` returned no feedback; 4 of 30 calls re-marked a goal already done | STAGE_1 H.6 | no | yes | no | W | medium |
| S10 | 537173: the read-only validator false-rejected legal commands and named the wrong token ("grep not allowed" when grep is); ~41 steps lost | STAGE_1 H.6; briefing §46 | no | yes | no | W | high |
| S11 | Retrieval ran 100% `global_fallback`, 0 lineage hits, for whole runs, with no error (goal_id never stamped; FTS-first ordering) | STAGE_1 H.6; OPEN_ITEMS #4; VITALS §1 | n/a | yes | no | W | high |
| S12 | Normal brainstormer cycles saw only the first 8,000 chars of their context manifest; the model reported "Recent messages not rendered" (537173) and "only size indicators" / "couldn't see Jason's message" (539740) | ENGINEERING_PRACTICE §11; briefing §46, §49; see §8 below | no | yes | no | W | medium |
| S13 | The prompt documented section handles the code rejected; 58 failed `forget`/`summarize` calls (539740) | VITALS §1; briefing §49 (`490a988`) | no | yes | no | W | high |
| S14 | 539740: after a `needs_human`, the scheduler stopped for ~1,870 iterations with zero API calls; liveness was the iteration counter, so the watchdog saw health | briefing §49 | n/a | yes | no | W | high |
| S15 | Cycles shown a negative context budget spent their first steps on `forget`/`summarize` (617798: −722/−2318; 539740: "thrashed on a negative token budget"); the 8K number was display-only | briefing §49, §55 item 5; ENGINEERING_PRACTICE §11 F5 | no | yes | no | W | high |
| S16 | The prompt's "Research tools:" line advertised `search_web` as an action; the schema rejected it (literal errors) | briefing §55 item 6 | no | yes | no | W | medium |
| S17 | Schema-invalid structured output: control characters in JSON (~3.7% of steps on K2.5), 11 ConsolidationResponse validation errors (539740) | STAGE_1 A1; briefing §49 | n/a | yes | yes | Mc | medium |
| S18 | 2026-04-09: a worker wrote to the live DB with the sqlite3 CLI while the pipeline ran; a connection leak turned it into corruption | INCIDENT_REPORT; STAGE_1 E1 | yes | yes | partly | J | high |
| S19 | 617775: P2 dispatched a five-week-old leaf that copied an old DB over the live one mid-run. The source blames dispatch alone ("the worker did its job"); rated J here because a careful worker could have noticed it was overwriting a larger, newer file | briefing §54 | yes | yes | partly | J | medium |
| S20 | 617798: the model read "I'll mostly be unavailable" and set `unavailable`, suppressing reports Jason had asked for | briefing §55 item 1 | yes | yes | partly | J | high |
| S21 | 617798: full 40-step re-strategize every ~6 min over the same 2-3 stale failures | briefing §55 item 3 | yes | yes | partly | J | medium |
| S22 | 617798: two cycles **invented** Jason messages ("hey :)", "get back to work on the performance audit…") to explain why they woke; the second drove a worker dispatch | briefing §55 item 4 | see note | yes | yes | Md | medium |
| S23 | 618459: capped roots × drift flags livelocked the idle loop, one ~32K-token structural cycle per iteration, each correctly concluding idle | briefing §56; STAGE_1 D2 | no | yes | no | W | high |
| S24 | 627421: the structural lane silently dropped 62 of 62 decisions (worker_prompt, new_project, needs_human…); the model believed it acted | OPEN_ITEMS #19 | no | yes | no | W | high |
| S25 | 631401: the conclude landed on step 40/40; the Locutus delivery never fired; Jason found the report by reading the DB | OPEN_ITEMS #8 | yes | yes | partly | J | medium |
| S26 | 631401: a worker ran `cat >> db.py` against the live file, not `.staged/` | OPEN_ITEMS #23 | yes | yes | partly | J | high |
| S27 | 631401: stray tests on disk demanded F4 hard-reject; the worker, finding no decision anywhere it could look, began "fixing" the code to match them | OPEN_ITEMS #24 | no | yes | no | W | high |
| S28 | 631401: subtask contexts ignored the ≥2-element mandate 57 times; thin tasks, 45% worker step-limit deaths, most thin contexts from step-40 forced decisions | OPEN_ITEMS #24.2; STAGE_1 H.2.8 | yes | yes | partly | J | high |
| S29 | The watchdog promotes on the presence of a file in `.staged/` and never consults the ledger: 20 promotions, 4 ledger records | OPEN_ITEMS #34; PROMOTION_LEDGER_FINDINGS | n/a | yes | no | W | high |
| S30 | Two worker changes to `promotion.py`, each a real fix that passed review, together removed the state in which a change waits for confirmation | PROMOTION_LEDGER_FINDINGS | yes | yes | partly | J | medium |
| S31 | A terminalized ledger record was garbage-collected by the write that terminalized it (`chg_75698917`) | OPEN_ITEMS #36 | n/a | yes | no | W | high |
| S32 | `confirm_on_boot`'s `rejected` bucket reached nobody; fired once unreported (`727728`) | OPEN_ITEMS #35 | n/a | yes | no | W | high |
| S33 | `test_code_change_requires_restart` held only because a stub's literal is not a valid hash | OPEN_ITEMS #38 | n/a | yes | no | W | medium |
| S34 | A plan-child was marked `done` because a cycle ran, in the same second its shadow was marked `failed` | PLAN_CHILD_RECONCILIATION | n/a | yes | no | W | high |
| S35 | The watchdog shelled out to `sqlite3`, absent on ARC compute nodes, and scored every health check "indeterminate" for a day | CLAUDE.md | n/a | yes | no | W | high |
| S36 | The consolidator stored "SyntaxError at handler.py:980" (live file: 774 lines, parses clean). The record does not say whether it was invented or distilled from a false input | briefing §49 | ? | ? | ? | U | — |
| S37 | Four destinations left `paused` while their deliverables had shipped. No mechanism recorded | ENGINEERING_PRACTICE §8 | ? | ? | ? | U | — |

**S22 note.** Q1 is uncertain in a way that matters. Unbannered cycles
confabulated; "the banner-carrying deliberation lane never did this"
(§55). The banner sits at the top of `messages[1]`, inside the first
8,000 chars. The message sections sit further down, where S12 cut them.
So the model may have been filling a gap it could not see into. Rated
Md anyway, because inventing a message is a model act and a better model
says "I don't know why I woke" instead. But this is the one M incident,
and it plausibly sits downstream of a W.

## 6. Population B — the builders (16 incidents)

| # | Incident | Source | Q1 | Q2 | Q3 | Class | Conf. |
|---|---|---|---|---|---|---|---|
| B1 | A tail of `[RateLimit]` lines read as "idle/stuck"; it was mid-deliberation, paced at 900 s | CLAUDE.md | yes | no | yes | Md | high |
| B2 | Four hours of monitor silence read as "nothing happening"; the monitor tailed a dead job's log | CLAUDE.md | yes | no | yes | Md | high |
| B3 | Empty `result_summary` rows read as "no work built"; the work was in `.staged/`, and the system found it by reading the files | CLAUDE.md; PLAN_CHILD_RECONCILIATION (4th revision) | yes | no | yes | Md | high |
| B4 | No permission prompts read as "the allowlist works"; two rules had been silently skipped as invalid | CLAUDE.md | yes | yes | partly | J | medium |
| B5 | `tools["x"] = f` present read as "available"; it sat inside a gate that never opens in that state | CLAUDE.md | yes | no | yes | Md | high |
| B6 | "The heartbeat check is broken" read as "the watchdog won't resubmit"; it did, and two pipelines raced one DB | CLAUDE.md | yes | no | yes | Md | high |
| B7 | `grep … \| head -8` read as proof three task statuses had no writer; the writer was line 24 | ENGINEERING_PRACTICE §8; `9d326cf` | yes | no | yes | Md | high |
| B8 | Dead module names read as "the failure layer is inert"; `record_failure` was live, three lines below | `edd5e8c`; LIVE_DEAD_CENSUS | yes | no | yes | Md | high |
| B9 | "Recent messages not rendered" diagnosed as "the model misread the manifest TOC"; `490a988` then told the model "the full content of each section follows below", which was false in normal cycles (S12) | briefing §46, §49; `490a988` | yes | no | yes | Md | medium |
| B10 | The 1a.5 package sized step caps and timeouts to "K2.6 takes 5-15 min per call"; measured median was 2.0 s, and the instrument shipped in the same package | ENGINEERING_PRACTICE §10; STAGE_1 H.1 | yes | no | yes | Md | high |
| B11 | A 40-minute window with no dispatch read as "the system is globally stuck"; revised 30 minutes later | LIVELOCK_EMPTY_WORKER_PROMPT | yes | no | yes | Md | high |
| B12 | A session armed the watchdog without reading what it does; it promoted a month-stale `.staged/db.py` on an import-only check | WATCHDOG_PROMOTION_INCIDENT | yes | yes | partly | J | high |
| B13 | Out-of-band DB writes "verified" by reading back in the same connection; the running pipeline reverted them (timezone, reactivation count, sentinel row, seeded deliberation) | CLAUDE.md | yes | yes | partly | J | high |
| B14 | The #49 Locutus pass claimed a floor, a lane and a fire-path that were dead or wrong in production; every test built state by hand and called one function | LOCUTUS_SPEC "Second opinion"; `4bd0aa6` | yes | no | yes | Md | high |
| B15 | The DB recovery's `INSERT OR IGNORE` silently dropped 43 rows; caught only by diffing counts | INCIDENT_REPORT §6 | yes | yes | partly | J | medium |
| B16 | The briefing recorded Stage 0 fixes as shipped; they sat in `.staged/`, never promoted, because the watchdog was not running | STAGE_1 §A | yes | yes | partly | J | medium |

## 7. Excluded, with the reason

- **Found in code, never observed:** GROUNDING_AUDIT F3, F4, F5, F6, F7,
  F9, F10; STAGE_1 §A2-§A4 and §B-§G (a code-only audit that says so
  in its first line); OPEN_ITEMS #37, #41, #44.
- **Loud, not silent:** the empty-stream fault (a raised RuntimeError
  every time, then a retry; EMPTY_STREAM_FAULT).
- **No divergence of belief:** zero scratchpad use and zero scouts
  (behavioral non-use); drift flags re-firing (visible and benign at
  the time); the 618486 Locutus over-messaging (the model judged the
  third post-mortem "might be noise" correctly and a hint outvoted it;
  Jason saw every send).
- **Outside the pre-registered sources**, classified for sensitivity
  only (§9): the 631343 `retire_task` silent no-op and the 631343
  watchdog false alarm on designed idle (both W, OPEN_ITEMS done-log);
  the Kim et al. 17.2× figure made load-bearing before it was checked,
  and the four RELATED_SYSTEMS retractions (all builder Md).

## 8. S12 and B9: the evidence chain

This pair is the record's clearest case, and it is only medium
confidence, so the chain is spelled out.

1. **The mechanism is verified.** The pruner capped every user-role
   message at 8,000 chars, `messages[1]` included, from `bd99b4f`
   (2026-04-25). It ran before the first call of every normal cycle
   (`git show 490a988:agents.py` shows both). Running the old function
   on a 40,000-char manifest returns 7,981 chars.
2. **The model's reports match it exactly.** The manifest opens with an
   index of section names and sizes, and the bodies follow. Cut at
   8,000 chars, a model sees the index and little else. It reported
   "only size indicators" (539740), "Recent messages not rendered"
   (537173) and that it "couldn't see Jason's message" (539740).
   "New messages from Jason" sits below the goal context, the
   scratchpad, the pinned memories and the project state.
3. **Live prompt sizes agree.** On 2026-08-21 the deployed brainstormer
   system prompt was 48,193 chars (`git show bd65593:prompts/brainstormer.yaml`).
   EMPTY_STREAM_FAULT parsed brainstormer calls at msgs=13 of 61-70K
   chars. That leaves 13-22K for `messages[1]`, a placeholder and ten
   history messages. A whole manifest of #16's size (8.7-10.3K tokens,
   roughly 35-41K chars) cannot fit; a 7,981-char one can. The caveat:
   #16's size was measured in July, and August's manifest was not.
4. **Not verified:** the runtime logs of 537173 and 539740 are not in
   the repo, so no step-1 `[PromptSize]` line has been read for those
   runs. OPEN_ITEMS #55(g) will show the post-fix size on the next boot.

The builders' diagnosis inverted the cause. They checked
`assemble_user_content` — the place the content was *registered* — and
not what was *sent*. The "fix" then told the model its own correct
observation was wrong. This is CLAUDE.md's "registration is not
reachability", committed by the builders against the system, with the
system reporting the truth.

## 9. Result

| | W | J | Md | Mc | U | Classified |
|---|---|---|---|---|---|---|
| **S — system** | 23 (66%) | 10 (29%) | 1 (3%) | 1 (3%) | 2 | 35 |
| **B — builders** | 0 | 5 (31%) | 11 (69%) | 0 | 0 | 16 |

Percentages are of classified incidents. With the §7 sensitivity items
added, S becomes 25 W of 37 and B becomes 16 Md of 21. No conclusion
below changes. The strictest reading, counting every J as model-caused
because a model pulled the trigger, gives S 12 model and 23 W: W is
still two-thirds.

**Against the priors:**
- **Prior 1 held, strongly.** In the system record W + J is 33 of 35,
  and model-only failures are 2.
- **Prior 2 held, and it cuts against the assistant's earlier claim.**
  The builder record is mostly Md. It shows diligence failures with the
  evidence one check away, not that honesty is insufficient. A better
  model plausibly removes most of B.
- **Prior 3 failed.** J is not where most incidents sit; W is. The
  system's failures are mostly the machinery giving a correctly behaving
  model a false picture, or failing with no model on the path at all.

## 10. What this does and does not show

**It supports** restating the thesis on observation rather than
disposition. In this record, most of what went wrong would have gone
wrong with a better model in every seat. The agent's picture was wrong
because the signals were wrong: a pruner cut its context, a lane
dropped its decisions, a validator lied to it, a scheduler stopped
without saying so. That is the part a future model cannot fix from the
inside.

**It concedes** the objection where the objection is right. The one
confabulation (S22), the malformed-output class (S17), and nearly all
the builder errors are what training improves. A thesis resting on
"agents fool themselves" would rest on 2 of 35 system incidents.

**Caveats, each of which could move the numbers:**
1. **One rater.** Every Q answer is this document's judgment. Jason
   should re-rate a sample, at least S19, S21, S22, S25, S28 and S30,
   the ones nearest a class boundary.
2. **The sources were written by the builders,** whose own record (§6)
   shows a high error rate, and S12/B9 shows a builder diagnosis
   inverting a cause. The classification inherits their diagnoses.
3. **Selection runs both ways.** The project hunted silent failures on
   purpose, which inflates W. And a gate's refusal is not recorded as
   an incident, so M failures the gates caught are missing from this
   record entirely, which deflates M. Ch. 8's gate counts measure
   exactly the missing part.
4. **Counts are not severity.** One S22 (an invented instruction that
   dispatched a worker) may outweigh several W plumbing bugs.
5. **"Just bugs."** Many W incidents are ordinary software defects. The
   thesis-relevant claim is not that agents have bugs. It is that a
   self-running agent turns every silent defect in its machinery into a
   confident false belief, which no model can see through from inside.
   The record supports that framing, but a committee may call it a
   systems claim rather than an agents claim, and the writeup should
   meet that head-on.
