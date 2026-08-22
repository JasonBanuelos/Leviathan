# Root cause — plan-children close on cycle completion, not work success

> ## ⚠️ FOURTH REVISION, 14:10 — the impact claim was wrong; the system caught it
>
> The revision below says of the 17:22:08 phantom closure: *"Nothing was
> built and nothing recorded that."* **That is false, and commit `ce43c32`
> repeats it.** The work WAS built. Verified in `.staged/` by reading the
> files:
>
> | Claim | Verified |
> |---|---|
> | `db.py:3736` `append_failure_to_scratchpad()` | ✅ cap-aware, never raises |
> | `handler.py` 191 / 1092 / 1127 / 1165 | ✅ four capture sites, one per failure path (`review_absent`, `worker_exception`, `worker_no_finish`, `reviewer_rejected`) |
> | `run_cognitive.py:468` reviewer-rejected capture | ✅ wired |
>
> That is Part 1 of the failure-memory build, implemented and coherent.
>
> **How I got it wrong:** I read task-graph state and inferred "no work
> happened" from statuses and empty `result_summary` fields. I never opened
> the files. The system did, and reached the correct conclusion from the
> better evidence.
>
> **What still stands:** the phantom closure is real. `task_6c353c7a` was
> marked `done` in the same second its shadow was marked `failed`, with an
> empty `result_summary`. Status meaning "a cycle ran" is still wrong and
> `ce43c32` is still the right fix.
>
> **What does not stand:** the claim that phantom closures cause silent
> LOSS of work. In these cases sibling tasks did the work on a path the
> task-graph view did not show. The defect is a bookkeeping lie, not a
> productivity black hole — materially smaller than this document argued.
> The four-month "156 done children while the capability kept needing
> rebuilding" story is therefore ALSO unproven: some of that may be real
> work in `.staged/` that was never promoted, not work that never happened.
> Do not cite it as established without checking the artifacts.
>
> **And the "it cannot self-diagnose" argument was wrong.** I claimed the
> system provably could not detect this, because from the inside the work
> completed. It detected it — by leaving the task graph and checking the
> filesystem — then resolved both dead shadows via `resolved_task_ids`
> with the reason "superseded duplicate dispatches… the identical work
> verifiably landed via done twins," and separately flagged the stale
> `.staged/run_cognitive.py` as missing the CREATED_WORK fix, having read
> that commit through git_ingest. Its causal story was inverted (it read
> the shadow as a duplicate rather than a child of the cycle), but its
> conclusion and its action were right.
>
> Keep the fix. Discount the impact claims. Read artifacts before asserting
> that work did not happen.

> ## ⚠️ THIRD REVISION, 13:25 — observed live, and the earlier diagnosis was wrong
>
> This document twice said plan-children are **never closed**. They are.
> Watched end-to-end on job 725405 after the root was uncapped:
>
> 1. The scheduler dispatched a cycle: `decompose pending task task_6c353c7a`
>    — the plan-child itself is the target, not the root.
> 2. The brainstormer chose `worker_prompt` mode and wrote a good 5,511-char
>    prompt with 696 chars of success criteria.
> 3. `execute_and_review` created shadow task `task_92b6d468` as a **sibling**
>    under the root (not a child of the plan).
> 4. The worker hit a double-empty and **failed**.
> 5. **Both rows updated at the same instant, 17:22:08:**
>    `task_92b6d468` → `failed`, `task_6c353c7a` → **`done`**, with an empty
>    `result_summary`.
>
> **The plan was marked complete at the moment the work fulfilling it failed.**
>
> ### The line
>
> `run_cognitive.py:1029`:
>
> ```python
> # Mark decomposition task as done after processing
> if result is not None:
>     db.update_task_status(task["id"], "done")
> ```
>
> `if result is not None` means "a cycle ran", not "the work succeeded".
> `handler.py:1077-1079` returns `HandlerResult.NO_ACTION` after a worker
> exception — not `None` — so a failed worker satisfies the condition and
> the plan-child is closed.
>
> ### Why this is worse than orphaning
>
> Orphans are visible: they sit `pending` and can be counted. This marks
> work complete that never happened and leaves no trace saying so.
>
> **It explains the four-month mystery.** 156 tasks `done` under
> `task_bb06f3da` while the failure-memory capability kept needing to be
> rebuilt from scratch. The system's own consolidator put it exactly right
> before going idle: *"has been inert with an empty store that looks
> healthy."* That is this line. Work is marked done, the capability does not
> exist, the next cycle rediscovers the gap and rebuilds it.
>
> ### The two halves
>
> The 356 unclosed plan-children and this are one problem seen twice: the
> scheduler processes **one** plan-child per cycle, so most never get a turn
> (→ orphans), and the ones that do are closed regardless of outcome
> (→ phantom completions).
>
> ### Fix (not implemented)
>
> Gate the update on the actual result rather than its non-nullness.
> `CREATED_WORK`, or a review that passed, means done; `NO_ACTION` following
> a worker failure should leave the plan `pending` or mark it `failed`. Same
> "make the two views agree by construction" shape as the July
> `retire_task.py` fix — do not let status mean "something ran".
>
> Everything below predates this and is kept for the reasoning trail; treat
> its conclusions as superseded where they conflict.

---

# (superseded) Root cause — decomposition plan-children are never closed

**Supersedes the diagnosis in `LIVELOCK_EMPTY_WORKER_PROMPT.md`.** That
document blamed a missing `worker_prompt`. The missing prompt is real but
it is a *symptom of the design*, not the bug. The bug is that nothing
closes a plan-child when the work it describes actually gets done.

## The architecture (this part is by design)

The pipeline has two distinct task-creation paths:

| Path | Creates | `worker_prompt` | Runs? |
|---|---|---|---|
| `_handle_decomposition` (handler.py:571) | N children from `output.subtasks` | **never set** | no |
| `execute_and_review` (handler.py:1040) | ONE new task from `output.worker_prompt` | set | yes |

`SubStrategy` (agents.py:217) carries only `goal`, `context`, `domain` —
there is no `worker_prompt` field, so decomposition *cannot* emit an
executable leaf even in principle. That is intentional: decomposition
children are **plans**. Execution happens later, when the brainstormer
reads a plan and emits `worker_prompt` mode, and `execute_and_review`
creates a **separate task** to do the work.

So "subtask has no worker_prompt" is not a defect. Plan-children were
never meant to be dispatched.

## The bug

**The plan-child is never closed when its shadow execute-task finishes.**

Verified on today's six plan-children — each has a clearly corresponding
executed task under the same root:

```
PLAN task_5b9d0297  "Wire record_failure_event capture into run_cognitive"
 ->  task_7cdb89cf  [done]  "Wire failure-event capture into run_cognitive.py's
                             task paths"
     shared terms: capture, failure, into, paths, run_cognitive, staged, wire

PLAN task_6c353c7a  "Wire handler.py execute_and_review fail points to goal"
 ->  task_da3eed3b  [failed] "Stage Hook 1 of failure-capture: mechanical
                              goal-scoped ..."
```

The work was attempted or completed. The plan stayed `pending`.

## Why that is fatal rather than untidy

1. An open plan-child means the root has "incomplete descendants".
2. The root can never complete, so the scheduler reactivates it.
3. The brainstormer is handed a *decompose* cycle, finds the root already
   decomposed, has no applicable action, and falls through to `idle_ack`.
4. `reactivation_count` climbs to `MAX_REACTIVATIONS = 5`.
5. The root is capped, left `done` with open children, and starts emitting
   `⏹️ MAX_REACTIVATIONS` every 10 minutes. The system idles.

That is exactly the state job 725405 is in now with `task_bb06f3da`, whose
post-mortem reported **37 incomplete descendants**.

## Scale — this has been accumulating since April

```
child leaves (subtasks) total : 784
  with worker_prompt (executed): 428
  without (plan-children)      : 356
```

Of the 11 currently-pending leaves, 10 are unclosed plan-children — 3 from
April, 1 from July, 6 created today. **Every decomposition since April has
left orphans**, which is why the pending backlog only ever grows.

## The reconciliation lane exists and is NOT blocked

`resolved_task_ids` + `resolved_reason` (handler.py:903) is the intended
mechanism, and GROUNDING_AUDIT F4 made it honored on every mode. It works:
232 tasks are in `failed_resolved`, 16 of them today.

Crucially, **there were zero `[RESOLVE_REFUSED]` lines in either overnight
log.** The brainstormer is not being refused — it simply does not
reliably *attempt* reconciliation. Closing a plan-child depends on the
model volunteering `resolved_task_ids`, and it does so sometimes and
forgets the rest of the time. There is no mechanical backstop.

## Fix directions (nothing implemented)

**A — mechanical backstop (recommended).** When `execute_and_review`
finishes a task, look for open plan-children under the same root whose
goal closely matches, and resolve them with an automatic
`resolved_reason` naming the executing task. This is the same
"two views must agree by construction" argument that fixed
`retire_task.py` in July: do not rely on the model remembering what the
schema can enforce.

**B — prompt-level.** Make `resolved_task_ids` mandatory in
`worker_prompt` mode whenever open plan-children exist under the root.
Cheaper than A, but still trusts the model.

**C — structural.** Give `SubStrategy` a `worker_prompt` field so
decomposition emits executable leaves directly and the plan/execute split
disappears. Biggest change, removes the whole class of bug, and needs a
queue decision — it alters what decomposition means.

**Cleanup, independent of the fix:** the 356 existing plan-children need
disposition. The post-mortem for `task_bb06f3da` already proposed a
three-way split for its 37 (land 2, retire 4, treat 31 as a closed
graveyard) — that recommendation is sound and unexecuted.

## Corrections this supersedes

- `LIVELOCK_EMPTY_WORKER_PROMPT.md` called the missing `worker_prompt` the
  root cause. It is a design consequence.
- Its 22:15 correction then called prompt generation "inconsistent, not
  broken". Also wrong — generation is perfectly consistent; the two paths
  simply do different things.
- Neither version identified reconciliation as the actual gap.
