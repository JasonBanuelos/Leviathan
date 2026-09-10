<!-- Leviathan-Origin: audit-session goal=live-dead-census 2026-09-10 -->

# Findings — what actually runs, and what only looks like it does

*Run 2026-09-10 against the repository checkout on
`claude/code-review-timeline-bodsvm`, read-only apart from the annotations
this document prescribes. Third in the series with
`docs/audit/PROMOTION_LEDGER_FINDINGS.md` and
`docs/audit/STATE_TRANSITION_AUDIT.md`; the rule they share is
`ENGINEERING_PRACTICE.md` §9. Reproducible: `python3 live_dead_census.py`.*

**One-line answer.** Six modules are unreachable from any entry point or
test, and two more are reachable only from their own tests. That is the
small finding. The large one is *which* modules: with a single exception,
**every mechanism in this codebase that would record a failure without the
model choosing to is dead**, while every mechanism the model invokes
deliberately works.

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

## 3. The finding: automatic failure sensing is uniformly dead

Sorting the dead modules by what they *do* rather than by their file names
produces a pattern that no individual finding shows.

| mechanism | records a failure… | status |
|---|---|---|
| traps store, `trap_write` / `trap_query` | when the brainstormer decides to | **live** — `run_cognitive.py:1775`, `agents.py:1778`, `db.py:745` |
| `task_manager.py` — task failure events | automatically, on any status transition into a failure state | **dead** — imported by nothing; its `task_events` table is absent from the schema |
| `goals.py` — Gen-2 goal failure detection | automatically, by scanning active goals | **test-only** — zero production callers |
| `db.increment_goal_failure_count` / `get_goal_failure_stats`, and the four migrated `failure_state` / `recovery_attempt_count` / `last_recovery_at` / `last_failure_reason` columns (`db.py:862-865`) | automatically | **unreferenced outside `goals.py` and its test** |
| `_capture_failure` — FAILURE_MEMORY_SPEC Part 1 | automatically, appending to the goal's scratchpad | **dead** — lives inside `task_manager.py` |
| `tasks.status` `stuck` / `awaiting_human` | automatically | **no writer** (STATE_TRANSITION_AUDIT §5b) |

**The system can record a failure when it notices one. Nothing tells it
about the ones it did not notice.** That is the shape of the whole layer,
and it is why this is a census finding rather than six unrelated dead
files.

`docs/audit/failure_logging_infrastructure_audit.md` reached the same
conclusion for one table and rated it **Critical**: *"Automated failure
capture — Missing."* That row is still accurate today. Its other rows are
not — see §5.

### Why this ranks above the rest of the queue

`OPEN_ITEMS #29` makes the first governed self-modification the semester's
north star. The mechanisms that would let anyone reconstruct what the
system did to itself are: the promotion ledger (bypassed by the watchdog —
`PROMOTION_LEDGER_FINDINGS` #34; terminal records collected by the write
that creates them — #36), the task failure log (dead, above), the goal
failure state (unreferenced, above), and the `stuck` / `awaiting_human`
statuses (unwritable). Every one is compromised, and each was found
separately, which is exactly how a systemic gap stays invisible.

This is not an argument against the milestone. It is an argument about
ordering.

## 4. Disposition of each dead module

Recorded so the next reader does not have to re-derive it. Annotations to
this effect belong in the files themselves (§5 of ENGINEERING_PRACTICE) and
are added in the same commit as this document.

| module | disposition |
|---|---|
| `task_manager.py` | **Undecided — needs a call.** Claims to be "the canonical path for all task status updates"; nothing imports it. See #44. |
| `goals.py` | **Undecided — needs a call.** Complete, tested, unwired. See #46. |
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
**Automated failure capture** and **Failure-memory sense** rows remain
correct.

With `GROUNDING_AUDIT`'s four stale markers found the same day (F4, F5, F7,
F10 — all fixed, none marked), that is two audit documents out of date in
the same direction: **stale toward pessimism, reporting fixed work as
open.** The failure mode is benign per-item and corrosive in aggregate,
because it is invisible from inside the document and the document is what
gets read.

## 6. Proposed OPEN_ITEMS entries

*Continuing the numbering `STATE_TRANSITION_AUDIT` proposed through #45.*

**#46 · `goals.py` is complete, tested, and never called.** Gen-2 goal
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

**#47 · Two audit documents are stale toward pessimism.** `GROUNDING_AUDIT`
F4/F5/F7/F10 (fixed, unmarked — markers added 2026-09-10) and
`failure_logging_infrastructure_audit.md`'s four `trap_write` rows (shipped,
still rated Critical). Both were found by accident while doing other work.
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
