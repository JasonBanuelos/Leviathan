# Cost Sense — Giving Leviathan a Felt API Budget

*Forward spec. Prepared with Jason, 2026-05-31, in the "what else, like time, is
obvious in hindsight?" brainstorm. Sibling to `MESSAGE_TIMING_SPEC.md` — same
move (surface data the system already tracks into the reasoning layer), applied
to API budget instead of the clock. Develop on branch
`claude/leviathan-essentials-brainstorm-09ab9`. Ship the numbered parts in §5
order across separate sessions — each part is independently landable.*

**Scale posture** (ENGINEERING_PRACTICE §11, 2026-09-24): invariant while
inference is metered: a model cannot plan against a budget it is not shown.
The numbers (hourly limit, 67:1 asymmetry) are ARC's and move with the lease
(#18), not with the model.

## 1. Why this exists

The rate ceiling and the 67:1 input/output token asymmetry are the factual
backbone of the entire Stage 1 design (briefing §3, §9). Yet the brainstormer —
the agent that decides whether to `spawn_scouts` or dispatch parallel workers —
**cannot see the budget at all.** The only "budget" it perceives is the
context-token budget and the step budget.

- `rate_limiter.py` already tracks everything: `snapshot()` (`rate_limiter.py:157`)
  returns `last_min`, `last_hour`, `hourly_limit` (1000), `burst_limit`,
  `effective_burst`, `total_calls`, `total_wait_s`.
- It is consumed purely **system-side**: `run_cognitive.py:585` reads it,
  `fanout_allowance` (`rate_limiter.py:142`) caps concurrency, `acquire()`
  blocks. None of it reaches the model's context or tools.

So the agent makes the one decision the scheduler *cannot* make — the
**composition and timing of the ask** — completely blind to cost. This is the
time-blindness shape exactly: the data exists, the reasoning layer is blind to
it, and the agent acts wrong in a way that is obvious in hindsight.

### The wrinkle — "the scheduler already enforces the limit, so what changes?"

The mechanical gate controls *execution*; it cannot control *what gets asked* or
*when*. Three things only the brain can do:

1. **Reshape the ask.** The gate can serialize 5 scouts; it cannot decide that 5
   fuzzy questions should have been 1 sharp one, or that an exploration is not
   worth running now. Composition is the brain's job, made blind.
2. **Avoid self-inflicted latency.** When the scheduler serializes a fan-out the
   agent thought was parallel, the *cycle runs longer* — draining the same
   walltime `MESSAGE_TIMING_SPEC` Part B surfaces. The agent caused it and cannot
   see it. Cost-sense and work-timing are coupled.
3. **Defer and bank.** "Budget is tight and this exploration is low-value — do
   the cheap thing now, revisit next cycle." Or "I will need a big fan-out when
   worker results land in ~20 min; stay lean now." Pure planning; a reactive gate
   can only say *wait*.

### The inversion that makes this non-obvious

The briefing measures **34% utilization — 66% of the rate budget unused**
(briefing §3). The failure mode here is **under**-spending, not over. A naive
"give the agent a budget → be frugal" framing would be *actively harmful*: it
would push a system that is already too timid into doing even less.

So cost-sense must be **asymmetric**: default posture is *spend into the
headroom* — prefer fanning out scouts over serial bash reads, explore wider —
with a brake **only** in the top of the hourly budget near the ceiling. This is
the load-bearing behavioral decision and it inverts the usual budgeting instinct.

## 2. Scope

**In scope.** Surfacing the raw `rate_limiter` numbers into the brainstormer's
context (Part A) and onto the `get_current_time` tool (Part B), plus the
asymmetric spend-into-headroom prompt wiring (Part C).

**Out of scope (deliberately).**
- **Changing the scheduler's enforcement.** `fanout_allowance`/`acquire` stay
  exactly as they are. This spec is about giving the *brain* a view, not changing
  the *gate*. The two are complementary: gate = execution ceiling, brain =
  composition and timing.
- **Notification/ping cadence.** Out, same as in `MESSAGE_TIMING_SPEC §2`.
- **Token-cost accounting (the 67:1 ratio) as a separate live meter.** The
  request-rate budget is the v1 signal. A per-cycle token meter is a plausible v2
  but is a different number with a different source; not in this spec.

## 3. Settled design decisions

- **Render raw numbers, not a pre-chewed verdict.** Decided with Jason: show the
  agent `last_min` / `last_hour` / `hourly_limit` as figures and let the prompt
  teach interpretation, rather than injecting a "wide open / tight" posture line.
  More faithful; keeps the magnitude available so the agent can reason about
  banking for a known upcoming fan-out. The *interpretation* lives in the prompt
  (Part C), not the render.
- **The asymmetric posture lives in the prompt, not the numbers.** Because the
  render is raw, Part C is load-bearing: without it the agent sees `340/1000` and
  stays timid. The prompt must say explicitly that headroom is *for spending*.
- **Fold into the existing Work-timing surface, do not invent a new section.**
  Budget is part of the agent's operational footprint, same family as
  walltime-remaining. It belongs in `_format_work_timing` and on
  `get_current_time`, the two homes Part 4 of the timing work already built.
- **Best-effort, never fatal.** A `snapshot()` failure renders the work-timing
  section without the budget line; it never crashes the build or the tool —
  same contract as every other time/work render.

## 4. Architecture

### Part A — Budget in the Work-timing section (`context.py`)

`_format_work_timing` (`context.py:545`) already renders last-reply age, task
age, and walltime-remaining. Add a budget line from `rate_limiter.snapshot()`:

```
API budget: 340 used this hour / 1000 limit · 6 in the last minute
```

Raw figures (per §3). Pass the snapshot in the same way `walltime_remaining_s` is
threaded into `build()` (the runner already holds the limiter via
`get_rate_limiter()`), so `context.py` stays free of scheduler imports.

### Part B — Budget on `get_current_time` (`run_cognitive.py`)

The static work-timing numbers are stamped at cycle start and drift over a
60–90 min cycle (the same staleness `get_current_time` already fixes for the
clock). Add the live budget to that tool's payload
(`_make_get_current_time_tool`): `last_min`, `last_hour`, `hourly_limit`,
`effective_burst`. So before a fan-out decision mid-cycle, the agent can pull a
fresh read of exactly how much room it has *right now*.

### Part C — Asymmetric spend-into-headroom wiring (`prompts/brainstormer.yaml`)

A block (near the EXPLORE/scout guidance) that turns the raw numbers into the
inverted posture:
- **You are chronically under-utilizing the budget — default to spending it.**
  When `last_hour` is well under `hourly_limit` (the common case), prefer fanning
  out scouts over serial bash reads, and explore wider rather than narrower. The
  unused budget is *for using*.
- **Brake only near the ceiling.** When `last_hour` approaches `hourly_limit`
  (top ~20%, tunable) or `last_min` is near the burst limit, then — and only then
  — shrink fan-outs, ask fewer sharper scout questions, or defer low-value
  exploration to the next cycle.
- **Bank for a known upcoming need.** If a big fan-out is coming soon (worker
  results about to land, a planned wide exploration), it is reasonable to stay
  lean now so the room is there then.
- **Throttling is silent latency.** Over-asking against a tight budget does not
  fail — it serializes, and your cycle runs longer (it drains the walltime in the
  Work-timing section). Shaping the ask to the budget is how you keep cycles
  fast.

These are judgment calls; the thresholds are starting points to tune against live
runs.

## 5. Shipping order (one part per session)

1. **Part A — budget line in Work timing.** Thread `rate_limiter.snapshot()`
   into `build()`/`_format_work_timing` and render the raw figures. Read-only,
   no behavior change. **Smoke test:** the Work-timing section shows
   `API budget: N used this hour / 1000 limit · M in the last minute` against a
   limiter with known counts; a failing snapshot omits the line without crashing.
2. **Part B — budget on `get_current_time`.** Add the live budget fields to the
   tool payload. **Smoke test:** the tool returns current `last_min`/`last_hour`/
   `hourly_limit`/`effective_burst`; values move after simulated calls.
3. **Part C — asymmetric prompt wiring.** Add the spend-into-headroom block.
   Pure prompt; calibration-heavy by design. **Smoke test:** YAML loads, the
   block appears in the assembled system prompt, prompt-loader reload tests pass.
   Behavioral tuning (the ~20% brake threshold) deferred to live runs with Jason
   watching.

## 6. Key file/line references

- `rate_limiter.py:157` — `snapshot()` (the numbers to surface).
- `rate_limiter.py:142` — `fanout_allowance` (the gate we are NOT changing).
- `run_cognitive.py:585` — existing system-side snapshot consumption.
- `run_cognitive.py` `_make_get_current_time_tool` — Part B payload extension.
- `context.py:545` — `_format_work_timing`; Part A budget line lands here.
- `context.py` `build(... walltime_remaining_s=...)` — the threading pattern Part
  A mirrors for the snapshot.
- `prompts/brainstormer.yaml` — EXPLORE/scout guidance; Part C lands near here.
- Briefing §3, §9 — the 34% utilization, 1000/hr ceiling, 30/min burst, 67:1
  ratio, 2.9x speedup-ceiling that justify the asymmetric posture.

## 7. Progress log

*(empty — parts shipped here as they land, in the MESSAGE_TIMING_SPEC §7 style:
what landed, files touched, design notes / accepted tradeoffs, verification.)*
