# Livelock — decomposition produced undispatchable children (2026-08-21)

**This is the reason the system did no work tonight.** It is not a crash,
nothing is in an error state, and no gate fired. The pipeline is healthy,
busy, and permanently stuck.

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
