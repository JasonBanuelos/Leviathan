# resume_goal — closing the goal-lifecycle ratchet

**Shipped 2026-08-22.** First design change made directly on ARC rather than
in a cloud session.

## The defect

The goal lifecycle was a one-way ratchet. The brainstormer's sixteen tools
included four that could stop work —

| tool | effect |
|---|---|
| `pause_goal` | `status → paused` |
| `mark_goal_done` | `status → done` (gated) |
| `retire_task` | closes a leaf |
| `update_goal_priority` | can deprioritise to irrelevance |

— and **not one that could start it again**. The only
`update_goal_status(..., 'active')` call anywhere in the tree was inside
`test_done_gate.py`. `set_goal` does not count: it mints a *new* goal via
`make_id("goal")`, so routing around the gap meant abandoning the existing
node's edges, priority and history.

## What it cost

By 2026-08-22 the live DB held **25 paused goals and 0 active ones** — 23
destinations and both directions. The whole failure-memory family (Parts 1–5,
priorities 91–95) was parked, along with `argmax_jason_r` at priority 100.

The system had spent the day doing real work against a graph in which nothing
was authorised, finished the one live root task, and then idled: **zero API
calls in an hour** with a direction active and a backlog it was structurally
forbidden to reopen.

The failure was invisible from the inside. A missing tool does not raise; it
reads as "nothing to do". The system could not report the problem because
it could not perceive it — the same shape as the phantom-completion bug
(`PLAN_CHILD_RECONCILIATION.md`), where a false success signal left nothing
to detect.

## The change

`resume_goal(goal_id, reason)` — the mirror of `_pause_goal_tool`.

Wired in four places, all of which must agree or the tool is unreachable:

1. `run_cognitive.py` — `_resume_goal_tool`, registered as
   `brainstormer.tools["resume_goal"]` in the structural-tools block
2. `agents.py` — `"resume_goal"` added to the `BrainstormerAction` action
   literal, plus a `resume_reason` field (the codebase convention is a
   prefixed reason per action: cf. `retire_reason`, `promotion_reason`)
3. `agents.py` — a dispatcher branch that requires both `goal_id` and
   `resume_reason` before calling the tool
4. `prompts/brainstormer.yaml` — the mid-cycle tool list, the semantic
   guidance beside `pause_goal`, and the structural tool manifest

### Two deliberate constraints

**Destinations only.** Directions are Jason's to aim. `argmax_jason_r` is
paused on purpose at priority 100, and DEPLOY_NEXT treats unpausing a
direction as a human decision. The tool refuses any goal whose `kind` is not
`destination`, with an error telling the model to ask rather than re-point
the system itself.

**No cap.** The obvious guard is "at most N active destinations". Rejected,
on Jason's call: the brainstormer can already list the paused set with read
SQL and sees `goals_by_status` in its context manifest, so it *can* survey
the options and choose where the API budget goes. A cap would replace that
judgement with a constant. The prompt says so explicitly — "resuming
everything is the same abdication as resuming nothing."

### Refusals

- blank `reason` → refused (a resume should be as explicable as a pause;
  the reason is printed and chronicled to `messages`)
- non-destination → refused
- already `active` → `ok, changed=false` (idempotent, not an error)
- `done` → refused; reopening a closed goal is a different decision

## Verification

`test_resume_goal.py`, 18 checks: eleven behavioural (including that a
direction and a done goal are left untouched after a refusal) and six
integration checks asserting the real wiring in all four files, so a drift
between the test's mirror of the tool and the shipped one fails loudly.
Full offline suite 42/42.

One incidental finding: the first draft of the fixture tried to mark a goal
`done` normally and the done-gate refused it — *"no deliverable… the
phantom-completion signature"*. The gate works. The fixture now uses
`force=True`, since it needs the terminal status rather than a legitimate
close.

## What this does not fix

Resuming a goal does not create work under it. A destination with no
decomposition still needs a structural cycle to give it children, and the
plan-child machinery has its own defects (see
`PLAN_CHILD_RECONCILIATION.md`). This removes a hard block, not every block.

The 25 paused goals are still paused. That is intentional — the system now
has the means to choose which to reopen, and choosing is the point.
