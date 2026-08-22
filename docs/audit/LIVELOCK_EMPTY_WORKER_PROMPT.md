# Livelock — decomposition produced undispatchable children (2026-08-21)

> ## ⚠️ CORRECTION, 22:15 — this document overstated the problem
>
> I wrote the original version at 21:45 off a 40-minute window in which
> nothing had dispatched, and concluded the system was globally stuck. **It
> is not.** By 22:15, with more data:
>
> - **5 tasks reached `done`**, one of them a real worker execution
>   (`task_1d92a594`, worker_prompt 1890 chars, result 2615 chars).
> - **2 more dispatched and failed** (`task_362bed1a` wp=5910,
>   `task_0264c2d9` wp=4137) — dispatched, so not blocked by this bug.
> - **Pending leaves went 23 → 20.** The backlog is draining, not frozen.
> - Two self-modification promotions landed, one of them genuinely useful
>   (the Part 5 `trap_write` wiring).
>
> Most importantly: tonight's decompositions produced `task_1d92a594` and
> `task_0264c2d9` **with** worker prompts. So `worker_prompt` generation is
> **inconsistent, not universally broken**, and the "four-month systemic
> failure" framing below is wrong.
>
> **What survives:** the livelock on `task_bb06f3da` is real and specific —
> its two children genuinely lack prompts, it genuinely keeps reactivating,
> and the 20 undispatchable leaves are genuinely undispatchable. But they
> are mostly stale April/July residue, not a live blocker on everything.
> Read the rest of this document as being about *one stuck root and an old
> backlog*, not about a dead system.

**The root `task_bb06f3da` is stuck.** It is not a crash, nothing is in an
error state, and no gate fired. It is healthy, busy, and going nowhere —
while other work proceeds around it.

## The state

```
task_bb06f3da   active    reactivation_count=4   ← the root, re-picked every cycle
├─ task_7f92afe9  pending  worker_prompt=0ch  success_criteria=0ch  ctx_blob=4580ch
└─ task_b0ade34a  pending  worker_prompt=0ch  success_criteria=0ch  ctx_blob=2816ch
```

Both children were created **tonight at 21:01 EDT**, by job 719112's own
decomposition. Nothing else in the DB has been touched since the 21:11
boot of 719115.

## The mechanism

`db.get_executable_leaves` (db.py:1360) filters ready leaves like this:

```python
all_ready = self.get_pending_tasks_with_met_deps(root_id)
return [t for t in all_ready if t.get("worker_prompt") and t["worker_prompt"].strip()]
```

**A leaf with an empty `worker_prompt` is not executable.** Both children
have one. So:

1. No executable leaves exist under the root.
2. No work dispatches.
3. The root stays `active` and is reactivated next cycle.
4. The brainstormer is handed a "decompose pending task" cycle, discovers
   the task is *already* decomposed, has no applicable action, and falls
   through to `idle_ack`.
5. `reactivation_count` increments. Go to 1.

Five iterations, ~30 minutes, zero progress.

## The brainstormer diagnosed itself — and was wrong

From the 719115 trajectory, it reasoned at length toward
`confirm_task_dispatch`, then hit a wall:

> *"The confirm_task_dispatch action isn't available in this cycle type —
> it's only for stale-leaf confirmation cycles. This cycle is a 'decompose
> pending task' cycle, so my available route is the decide action with a
> decomposition mode... but the task is already decomposed."*

It read that as a cycle-type/action mismatch. **It isn't.** Even with the
action available, `confirm_task_dispatch` only stamps
`dispatch_confirmed_at`, which is consumed by
`partition_leaves_by_staleness` — and that runs *after* the
`worker_prompt` filter. The children would still not dispatch. The
brainstormer was blocked by something one layer below where it was looking.

It also noticed the real problem in passing and could not act on it:

> *"Success criteria are empty, which is a gap… I don't have a tool to
> update a task's success_criteria directly."*

There is likewise no tool to set a `worker_prompt` on an existing task.

## What happens next, unattended

`MAX_REACTIVATIONS = 5` (db.py:61) and the root is at **4**. One more cycle
caps it: the root is left `done` with open children and starts emitting
`⏹️ MAX_REACTIVATIONS` breadcrumbs every cycle — precisely the pathology
DEPLOY_NEXT §5 spent two corrections cleaning up in July. Expect to find
the root capped and two orphaned pending children in the morning.

That is a *self-inflicted repeat* of the condition §5 was written to fix,
arriving from a new direction: last time the roots were capped and their
subtrees were never retired; this time a fresh decomposition walks into the
cap because its output was never executable.

## It is not two tasks — it is the whole backlog

Checked after writing the above, and the finding is considerably larger
than one bad decomposition. Every pending task in the DB is a leaf (no
pending parents at all), and almost none of them can run:

```
pending leaves:                 23
  dispatchable (worker_prompt): 1
  undispatchable (wp empty):    22
```

By creation date, the 22:

| When | Count | What |
|---|---|---|
| 2026-04-07 | 3 | loop-trap registry / documentation tasks |
| 2026-07-06 | 1 | containerized benchmark execution |
| **2026-07-17** | **17** | **the failure-memory / trap_write build** |
| 2026-08-22 | 2 | tonight's two children |

**The entire failure-memory build backlog — 17 leaves created on 2026-07-17
— has never been dispatchable.** That is the project the system is
currently assigned to, has been re-decomposing, and keeps failing to
advance. It is not blocked on reasoning, model quality, or the gates. Every
leaf it would need to execute was written without a `worker_prompt`, and
`get_executable_leaves` filters all of them out.

This reframes tonight: the livelock is not a new fault introduced by one
decomposition. It is a four-month accumulation surfacing, and tonight's
decomposition added two more to the pile in exactly the same way. Whatever
writes children is not reliably writing their `worker_prompt`, and has not
been for months.

A caution on one number: 257 *done* tasks also lack a `worker_prompt`, which
initially looked like evidence the field is optional. Do not read it that
way without checking — those are plausibly historical intermediate nodes
that completed when their children did. The pending set is unambiguous
because it is all leaves.

## The actual gap

**Decomposition can emit children that no dispatcher will ever run, and
nothing detects it.** There is no post-decomposition validation that every
child has a `worker_prompt`, no repair path when one doesn't, and the
reactivation cap is the only thing that eventually stops the spin — by
declaring the root done rather than by fixing the children.

Note this is adjacent to, but distinct from, the #24.2 F4 gate. That gate
rejects *thin decomposition contexts*. Here the context is rich (4.5k and
2.8k chars of it) — it is the `worker_prompt` field specifically that is
empty. The F4 gate would have passed this decomposition.

## Suggested directions (nothing implemented)

1. **Validate at the decomposition seam.** Refuse/retry a decomposition
   whose children lack `worker_prompt`, the way #24.2 refuses thin
   contexts. Cheapest place to catch it, and it never reaches the DB.
2. **Make the livelock visible.** A root reactivating with zero executable
   leaves and zero dispatchable work is a distinct, detectable condition.
   It should raise something louder than a silent `idle_ack` — right now
   the only symptom is the absence of progress.
3. **Give the brainstormer a repair tool** — set `worker_prompt` /
   `success_criteria` on an existing pending leaf. It correctly identified
   both gaps tonight and had no way to act on either.
4. **Unblocking these two specific tasks** is a judgement call for you:
   retire them and re-decompose with prompts, or hand-write the two
   `worker_prompt`s from their (good, detailed) context blobs.

## Not to be confused with

- the empty-stream fault (`EMPTY_STREAM_FAULT.md`) — intermittent API
  faults, survivable, unrelated to this
- the watchdog promotion (`WATCHDOG_PROMOTION_INCIDENT.md`) — my error,
  also unrelated to this

This livelock predates both and would have happened on a clean deploy.
