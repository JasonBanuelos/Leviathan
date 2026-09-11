<!-- Leviathan-Origin: audit-session goal=live-dead-census 2026-09-10 -->

# Findings — what actually runs, and what only looks like it does

*Run 2026-09-10 against the repository checkout on
`claude/code-review-timeline-bodsvm`, read-only apart from the annotations
this document prescribes. Third in the series with
`docs/audit/PROMOTION_LEDGER_FINDINGS.md` and
`docs/audit/STATE_TRANSITION_AUDIT.md`; the rule they share is
`ENGINEERING_PRACTICE.md` §9. Reproducible: `python3 live_dead_census.py`.*

**One-line answer.** Six modules are unreachable from any entry point or
test, and two more are reachable only from their own tests. The modules
that are dead are all failure infrastructure — but they are dead because a
*later* design won, not because failure sensing was never wired.
Task-level automatic capture is live and healthy. The real gap is one
level up: nothing derives goal-level failure state from it.

> ### ⚠️ Correction, 2026-09-10 (same day, before any of this was acted on)
>
> The first version of this document claimed that "with a single
> exception, every mechanism that would record a failure without the model
> choosing to is dead." **That was wrong**, and it was the headline. It
> missed `db.record_failure` (`db.py:1140`), which writes the `failures`
> table (`db.py:500`) automatically from five production sites with five
> distinct `failure_kind` values — `worker_exception`, `worker_no_finish`
> (`run_cognitive.py:387`, `:407`), `reviewer_rejected` (`:459`),
> `stuck_restrategize` (`:1203`), and `review_absent`
> (`handler.py:177`) — and is readable through the `query_failures` tool
> (`db.py:1178`, registered at `run_cognitive.py:1798`).
>
> The error came from reasoning about the dead modules' *names* instead of
> searching for what actually writes failure records. Having found
> `task_manager.py` and `goals.py` dead, the pattern was extrapolated
> rather than tested — the same move as reading a status marker for the
> state of the code (#43), committed a second time in the same session,
> in the document that reports it. It was caught minutes later while
> opening `run_cognitive.py:385` to *act* on the finding: the correct
> call was already three lines below.
>
> §3 below is rewritten. The census counts themselves were never in doubt
> — they come from the script and were hand-verified. What was wrong was
> the story told about them.

---

## 1. Method

`live_dead_census.py` builds the local import graph, seeds it with the real
entry points — the module names appearing in `watchdog.sh`,
`run_cognitive.sh`, `ctos_setup.sh`, the CI workflow and
`RELAUNCH_RUNBOOK.md` — and takes two separate closures: one from those
roots, one from the test suite. Keeping them apart matters. A module the
suite imports is not dead, but it is not running in production either, and
collapsing the two is how a module gets read as load-bearing because
*something* imports it.

The script reports; it does not delete. Some of these files are dead on
purpose.

## 2. The census

| kind | count | meaning |
|---|---|---|
| `ENTRY` | 13 | named by an ops script, CI, or the runbook |
| `LIVE` | 17 | imported, transitively, from an entry point |
| `TEST-ONLY` | 2 | imported only by the suite — never runs in production |
| `SCRIPT` | 10 | standalone `__main__`, operator-invoked |
| `PROBE` | 4 | `probes/` |
| `TEST` | 47 | |
| **`DEAD`** | **6** | imported by nothing, no `__main__` |

**DEAD:** `task_manager.py`, `goals.py`\*, `handler_patch.py`,
`patch_promotion.py`, `matrix_file_test_complete.py`, `staged_agents.py`,
`staged_consolidation.py`.
(\* `goals.py` classifies as `TEST-ONLY`, not `DEAD` — it has a test.)

One classification caveat: `staged_run_cognitive.py` lands in `SCRIPT`
because it has a `__main__`, not because anyone runs it. It is a fork, like
its two siblings.

## 3. The finding: three generations, and the seam between two of them

Sorting the dead modules by what they *do* rather than by their file names
shows that they are not a layer that failed to get wired. They are the
losing side of a design change that was never marked as one.

| mechanism | level | records… | status |
|---|---|---|---|
| `db.record_failure` → `failures` table | task | automatically, 5 sites, 5 `failure_kind`s | **live** — `db.py:1140`, `:500`; read via `query_failures` (`db.py:1178`) |
| traps store, `trap_write` / `trap_query` | global | when the brainstormer decides to | **live** — `run_cognitive.py:1775`, `agents.py:1778`, `db.py:745` |
| `task_manager.py` + `_capture_failure` → goal scratchpad, `task_events` | task | automatically | **dead, and superseded** — this is FAILURE_MEMORY_SPEC Part 1's *original* shape ("no new store yet", append to the pad). The `failures` table is a different, later design that does the same job better. Nothing imports it; its `task_events` table was never added |
| `goals.py` + `db.increment_goal_failure_count` / `get_goal_failure_stats` + the four migrated columns (`db.py:862-865`) | **goal** | automatically, by scanning | **built, tested, unwired** — zero production callers |
| `tasks.status` `stuck` | task | automatically | **had no writer** until 2026-09-10; one added (`worker_action_outcome`) |
| `tasks.status` `awaiting_human` | task | automatically | **live** — `handler.py:433`, `:446`; an earlier claim that it had no writer is retracted, see §3b |

Read that way the picture is much better than the first draft claimed, and
the remaining gap is specific:

**Task-level failures are captured well. Nothing turns them into
goal-level state.** Five `failure_kind`s land in the `failures` table on
every worker exception, non-finish, reviewer rejection, stuck-restrategize
and absent review. `goals.py` exists precisely to read that kind of signal
and set `failure_state` on the goal — and it is never called, so
`failure_state`, `recovery_attempt_count` and `last_recovery_at` are NULL
for every goal in the live database. The sensor at the bottom works; the
one above it was built and left unplugged.

Two documentation consequences follow, both instances of §5's pattern:

- `FAILURE_MEMORY_SPEC.md`'s progress log (§7) is **empty**, though Parts 2
  and 3 have plainly shipped and Part 1 shipped in a different shape than
  specified. A reader takes the spec as the plan of record and concludes
  nothing has been built.
- `docs/audit/failure_logging_infrastructure_audit.md` rates
  **"Automated failure capture — Missing — Critical."** That row is now
  false; `record_failure` is exactly that. See §5.

### Why this ranks above the rest of the queue

`OPEN_ITEMS #29` makes the first governed self-modification the semester's
north star. The mechanisms that would let anyone reconstruct what the
system did to itself are: the promotion ledger (bypassed by the watchdog —
`PROMOTION_LEDGER_FINDINGS` #34; terminal records collected by the write
that creates them — #36), the task failure log (dead, above), the goal
failure state (unreferenced, above), and — as originally written — the
`stuck` / `awaiting_human` statuses. That last item is **retracted**:
`awaiting_human` has live writers and only `stuck` lacked one. The
remaining three stand, and each was found separately, which is how a
systemic gap stays invisible.

This is not an argument against the milestone. It is an argument about
ordering.

## 3b. Measured against the live database, 2026-09-11

`probe_goal_failure_readonly.py` run read-only against
`data/cognitive_run.db` (86.9 MB, 103 goals, 837 tasks, 1316 memories). It
ran from an extracted copy of this branch rather than the live checkout,
which is still on `deploy/qdndo1-20260821` and whose `goals.py` has neither
`scan_failure_state` nor `_rule_hits` — so these numbers describe the code
about to ship, not the code running. The database was byte-identical
afterwards (MD5 on the main file and the WAL).

| claim made from code | live result |
|---|---|
| `failure_state` NULL for every goal | ✅ 103 / 103 NULL |
| no `task_events` table | ✅ absent |
| `stuck` unwritable | ✅ 0 rows, and re-verified untruncated |
| `awaiting_human` unwritable | ❌ **live writers at `handler.py:433`, `:446`** — 0 rows because `run_cognitive.py:910` clears it |
| `paused` unwritable | ❌ **live writer at `handler.py:718`** — 4 rows, all roots |
| `record_failure` is live and healthy | ⚠️ **9 rows, 2 of 5 kinds, none since 2026-08-23** |

**The `paused` result is the fifth wrong claim this series has produced
from code reading.** The pattern is consistent enough to name: absence in
the code is being reported as absence in the world, and the two are
different claims requiring different evidence.

**RESOLVED 2026-09-11 (second probe run): the failures table is thin
because the pipeline has been idle, not because capture is broken.** The
database's newest activity of any kind is 2026-08-26; the newest `failures`
row is 2026-08-23. Every one of the 10 `failed` tasks was last updated
**2026-05-29 or earlier** — roughly three months *before* the failures
window, and before the worker-path call sites existed at all (they landed
`e669e32` / `a703951`, both 2026-08-22). So during the only window in which
the worker-path capture existed and the pipeline ran, **no task entered
`failed`**, and the three unobserved kinds had no opportunity to fire. The
two kinds that did fire — `stuck_restrategize`, `review_absent` — are not
worker-path.

The honest status is therefore *unfalsified and unproven*: nothing suggests
worker-path capture is broken, and nothing demonstrates it works. Only a
live worker failure will settle it, and the database cannot say more. The
original, more alarming reading is recorded below because the reasoning that
produced it is the reusable part.

**The `record_failure` result needed a discriminator, not an inference.**
§3 of this document corrected an earlier error by asserting task-level
capture "works". The live table holds 9 rows spanning 31 hours on
2026-08-22/23, only `stuck_restrategize` (7) and `review_absent` (2), and
**zero** rows for the three worker-path kinds cited as the evidence —
`worker_exception`, `worker_no_finish`, `reviewer_rejected`. Two
explanations fit equally: the pipeline has been essentially idle since
2026-08-23 (consistent with 1 active goal, 23 paused, an empty WAL, and the
2026-08-22 `resume_goal` deadlock), or worker-path capture fails silently
inside its `try/except`. Probe Q10 separates them by asking whether any of
the 10 `failed` tasks was updated *after* the newest `failures` row. Until
that runs, §3's "works" is downgraded to "fires for two kinds; the other
three are unobserved".

**Why the #46 scan measures zero on this database.** Q5 reports 0 to mark
and 0 to clear — not because nothing is failing, but because
`detect_goal_failures` filters `status = 'active'` and **only 1 of 103
goals is active** (79 done, 23 paused). That goal is `goal_dc072e53`, a
**direction** at priority 95 ("Advance Jason's core technical research…"),
not the `goal_migration_default` sentinel a seeded reproduction had
suggested it might be. Both roots sitting at `stuck_iterations = 3` belong
to non-active goals (one paused, one done), so rule (b) cannot fire either,
and every `done_refusal_count` is 0. The wiring is therefore safe to
deploy and close to inert. Two consequences worth carrying forward:

- The oscillation check (Q9) returned zero over an empty input set. It
  confirmed nothing. The property still rests on `_rule_hits` being shared
  and on `test_does_not_oscillate`.
- Detection's blindness to paused goals is `GROUNDING_AUDIT` **F8** — the
  still-open paused-dwell finding — arriving from a second direction. But
  the first draft of this bullet overstated it, and Q12 says so:
  **0 of the 23 paused goals would qualify under rule (a)** even if
  detection looked at them. One root at `stuck_iterations = 3`
  (`task_bb06f3da`, goal `goal_d7dec3bd`, paused) is one increment from
  rule (b). So widening detection to paused goals is a real gap in
  *coverage* and not a backlog of missed failures — F8's dwell concern
  stands on its own merits, not on this.

## 4. Disposition of each dead module

Recorded so the next reader does not have to re-derive it. Annotations to
this effect belong in the files themselves (§5 of ENGINEERING_PRACTICE) and
are added in the same commit as this document.

| module | disposition |
|---|---|
| `task_manager.py` | **Superseded.** Its `_capture_failure` is FAILURE_MEMORY Part 1's original scratchpad shape; `db.record_failure` → `failures` is the later design that won and is live. Delete rather than wire, once its two stragglers are re-homed: `mark_task_stuck` (the only writer of `stuck`, see #45) and `resolve_tasks` (live counterpart: `handler._resolve_tasks`). Revises #44, which was written assuming it was merely unwired. |
| `goals.py` | **WIRED 2026-09-10** — `ConsolidationEngine._scan_goal_failures`, knob `LEVIATHAN_GOAL_FAILURE_SCAN` (on/detect/off), tests in `test_goal_failure_scan.py`. The census now classifies it `LIVE`, which is the check that it actually landed. #46 closed. The first wiring (`3981e5a`) marked without clearing and so introduced a §9 ratchet of its own, closed in `b51ce23` — `scan_failure_state` now returns `(to_mark, to_clear)` from one snapshot and the pass acts on both. |
| `staged_agents.py`, `staged_consolidation.py`, `staged_run_cognitive.py` | **Dead on purpose.** The re-porting reference for the Section A regressions (`STAGE_1_FAILURE_AUDIT`). Keep; annotate. |
| `handler_patch.py` | **Superseded.** A two-line patch fragment; the only writer of task `paused`. Delete once #45 decides that status's fate. |
| `patch_promotion.py` | **Spent.** A one-off patch script against `promotion.py`. |
| `matrix_file_test_complete.py` | **Manual harness.** Not part of the offline suite; needs a live Matrix connection. |

The right response to "dead on purpose" is a header saying so, not
deletion. `db.py:4667-4673` already does this correctly for a deliberate
omission — *"The four `*_failure_event*` helpers that arrived in the same
promotion are NOT carried over — nothing referenced them; recover from
`badb00c` if wanted."* That comment is the model for the rest.

## 5. A second stale audit document

`docs/audit/failure_logging_infrastructure_audit.md` rates four components
**Missing / Critical** that have since shipped: `DBConnection.trap_write`,
the `trap_write` tool, its runtime registration, and its prompt
documentation. All four are live (`db.py:4693`, `:4713`, `db.py:3753`,
`run_cognitive.py:1767-1775`, `agents.py:371`, `:1778`). Its
**Automated failure capture — Missing — Critical** row is also false:
`db.record_failure` is automated failure capture, live at five sites. Only
its **Failure-memory sense** row still holds, and only at the goal level
(§3).

With `GROUNDING_AUDIT`'s four stale markers found the same day (F4, F5, F7,
F10 — all fixed, none marked), that is two audit documents out of date in
the same direction: **stale toward pessimism, reporting fixed work as
open.** The failure mode is benign per-item and corrosive in aggregate,
because it is invisible from inside the document and the document is what
gets read.

## 6. Proposed OPEN_ITEMS entries

*Continuing the numbering `STATE_TRANSITION_AUDIT` proposed through #45.
**Placed in `OPEN_ITEMS.md` on 2026-09-11** — #44/#47/#48 in Now, #46 in the
done log.*

**#46 · `goals.py` is complete, tested, and never called.** *(SHIPPED
2026-09-10. Wired into the consolidation pass as `_scan_goal_failures`,
behind `LEVIATHAN_GOAL_FAILURE_SCAN` (on/detect/off); `test_goal_failure_scan.py`
covers all three modes plus idempotency. `tasks.status 'stuck'` gained its
first writer in the same change — `run_cognitive.worker_action_outcome` —
and rule (a)'s terminal set was widened to match, so the new status could
not shrink detection. That half closes #45's first branch;
`awaiting_human` and `paused` still have no writer.)* Gen-2 goal
failure detection — `detect_goal_failures`, `mark_goal_failed`,
`record_recovery_attempt` — imported only by
`test_goal_failure_detection.py`. Its database half is unreferenced too:
`increment_goal_failure_count` (`db.py:2094`), `get_goal_failure_stats`,
and four migrated columns whose migration comment says the value vocabulary
"will be defined by the recovery code that writes it" — code that does not
exist. Wire `detect_goal_failures` into the consolidation pass or the idle
ladder, or mark the module explicitly deferred with the condition that
would reopen it. A tested module nobody calls is the most expensive
possible state: it costs maintenance and returns nothing.

**#47 · Three documents are stale toward pessimism.** `GROUNDING_AUDIT`
F4/F5/F7/F10 (fixed, unmarked — markers added 2026-09-10);
`failure_logging_infrastructure_audit.md`'s four `trap_write` rows plus its
"automated failure capture" row (all shipped, still rated Critical); and
`FAILURE_MEMORY_SPEC.md` §7, whose progress log is empty though Parts 2 and
3 shipped and Part 1 shipped in a different shape. All three were found by
accident while doing other work — and the third was found only because the
first draft of this census got the story wrong by trusting them.
Cheapest durable fix: when a finding's fix ships, the same commit marks the
finding — the discipline `ENGINEERING_PRACTICE` §7 already applies to commit
messages, extended to the documents those commits close. A periodic sweep is
the fallback, not the fix.

**#48 · Keep the census runnable.** `live_dead_census.py` answers "is this
file live?" in one command. Worth a line in `RELAUNCH_RUNBOOK` or the CI
workflow as a report (never a gate — dead-on-purpose files are legitimate).
The value is that the answer stops depending on whether someone thinks to
grep.

## 7. What this census did not establish

- **Function-level deadness.** The graph is module-level. A live module can
  hold dead functions; `task_manager.resolve_tasks` has a live counterpart
  in `handler._resolve_tasks`, and only the module-level answer is given
  here.
- **Dynamic dispatch.** The graph reads `import` statements. Anything
  reached by `importlib`, a string lookup, or a subprocess invocation would
  be missed. No such call was found for the six dead modules, but absence of
  a found call is weaker evidence than a parsed import.
- **Whether the dead failure-sensing modules were ever wired.** The
  `staged_*` forks do not call them either. Whether they were built ahead of
  their integration or lost one is not established — no commit or spec found
  either way.
- **The shell layer.** `watchdog.sh` (1,065 lines) was read only for the
  module names it references.

## 8. Provenance of this document

Produced 2026-09-10 on branch `claude/code-review-timeline-bodsvm` by
running `live_dead_census.py` (committed alongside) and verifying each of
its six `DEAD` results by hand with `grep` for imports, dynamic references,
and ops-script mentions. The failure-sensing table in §3 was built by
reading each mechanism's definition and searching for its callers
individually; `trap_write` was checked specifically *because* the earlier
audit called it missing, and it is not. No database was opened, no runtime
state sampled, no live pipeline touched.

**The §3 correction is the honest headline of this document.** The first
version searched the dead modules and generalised from them; it did not
search for *live* failure writers, which would have taken one grep for
`record_failure` and would have inverted the conclusion. Three times in one
session the same error produced a confident wrong claim — F5's status
marker read as the state of the code, a stale local git ref read as the
state of the remote, and now a set of dead module names read as the state
of a subsystem. In every case the cheaper artifact was the one that lied,
and in every case the correct check was available and skipped because the
inference felt sufficient. That is `ENGINEERING_PRACTICE` §8, and the
frequency here suggests the rule needs a sharper trigger than "check the
artifact": **when a finding generalises from absence, go find the thing
that would falsify it before writing it down.**
