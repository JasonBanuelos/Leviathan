# Failure Memory — Giving Leviathan a Concentrated Sense of What Didn't Work

*Forward spec. Prepared with Jason, 2026-05-31, in the "what else, like time, is
obvious in hindsight?" brainstorm. Captures the design session so a later Claude
Code session can implement piece by piece without re-deriving it. Develop on
branch `claude/leviathan-essentials-brainstorm-09ab9`. Ship the numbered parts
in §5 order across separate sessions — each part is independently landable.*

**Scale posture** (ENGINEERING_PRACTICE §11, 2026-09-24): invariant. What
failed is information, not capability; a stronger model should add traps
more slowly, not need them less.

## 1. Why this exists

Time-blindness (see `MESSAGE_TIMING_SPEC.md`) was a *plumbing* gap: the data
existed in the DB and was stripped before the reasoning layer saw it. Failure
memory is a *different* class of gap — **data that currently evaporates** and
needs to be created and concentrated, the way a human keeps a lab notebook or a
"known gotchas" file. The question that started this: would the consolidator and
memory system already record failed ideas well enough? Audit of the code says:
**mostly yes, with four specific leaks that all cluster on the loop/trap case.**

What already works (don't rebuild it):

- **The scratchpad** is explicitly instructed for failure — "what you decided,
  what you rejected", "rejected approaches and why"
  (`prompts/brainstormer.yaml:355,362,687`). Real and wired.
- **The consolidator** has an `episode` category defined as "what worked, **what
  failed**, and the outcome" (`prompts/consolidator.yaml:59`); its own worked
  examples are failure stories. Failed tasks feed in (it reads completed tasks
  *with status*, not successes-only).
- **The reviewer's verdict persists** — `reviewer_verdict` is a durable column
  on the task row *and* lives in the `tasks_fts` index (`db.py:261,426`), so it
  is searchable. The brainstormer prompt already reasons over it ("study the
  reviewer's verdict… if the same approach failed twice, do not suggest it
  again", `prompts/brainstormer.yaml:309-312`).

So failure knowledge is not evaporating wholesale. The leaks:

1. **Distillation is done-gated — the stuck-goal hole.** The durable cross-goal
   path (scratchpad → memory) only fires on `status='done'`
   (`get_scratchpads_to_distill`, `consolidation.py:180`+; "transitioned to
   status='done'"), and **clears the pad** afterward (`db.clear_scratchpad`).
   The loop/trap problem bites hardest on goals that *thrash without
   completing* — and those never distill. Their lessons stay trapped in a
   goal-scoped pad that gets cleared, or in task rows that age out of context.
   **The one case you most want durable failure memory is the one structurally
   excluded.** This is why `docs/loop_trap_registry.md` is not redundant with the
   memory system — it covers exactly this gap, but only a *human* reads it.

2. **Capture is discretionary, and discretionary mechanisms don't fire here.**
   Writing rejected approaches to the pad is opt-in judgment — the same class of
   mechanism as the pin/forget/summarize tools the Stage 1 audit found were
   called **zero times across 416 runs**. Nothing ties "task hit terminal
   `failed`" or "goal thrashed N cycles" to "a lesson gets written."

3. **Goal-scoping is wrong for environmental traps.** Scratchpads and distilled
   memories are goal-tagged. But the highest-value traps are environmental /
   tooling — "the read-only bash validator rejects quoted redirects",
   "step-limit exhaustion looks like a false failure" (that is literally
   `mem_55d5fba4`). Those apply to *every* goal. Goal-scoping, right for plan
   state, *hides* cross-cutting traps. There is no global lane.

4. **No segregated negative-result lane.** Memory categories are
   fact/pattern/episode/preference (`db.py:298`) — no first-class
   "anti-pattern/trap". Failure lessons get positive-framed as `pattern` or
   buried in `episode`, commingled with everything. A human's "things that don't
   work" file works *because it is segregated and scannable*; retrieval here
   cannot preferentially surface "avoid this" at the moment of acting.

## 2. Scope

**In scope.** A forcing function that captures failure knowledge mechanically on
existing failure transitions, a global (non-goal-scoped) traps store that is
always surfaced into context, the one discretionary promotion action, and the
not-done-gated distillation that closes the stuck-goal hole.

**Out of scope (deliberately).**
- **A new memory `category`** (`trap`/`antipattern`). That is a schema migration
  on the `CHECK(category IN ...)` constraint; the always-present traps section
  (§4 Layer 2) likely makes it unnecessary. Revisit only if the always-on
  section proves insufficient.
- **Reworking the consolidator's existing episode/pattern distillation.** It
  works; we add a lane, we do not refactor it.
- **Replacing `docs/loop_trap_registry.md` wholesale.** Its content seeds the
  global store (§5 Part 4); the doc can remain as human-facing narrative.

## 3. Settled design decisions

- **Two tiers: guaranteed mechanical capture + optional agent refinement.** The
  whole design fails if capture depends on the agent choosing to write (the
  zero-call pin tool). The pipeline captures unconditionally; the agent does only
  the one judgment a mechanism cannot. This is the load-bearing decision — every
  part below follows from it.
- **Capture concentrates existing knowledge; it does not generate new.** The
  `failed:` line comes from `reviewer_verdict`, which already exists and is
  FTS-indexed. We are moving knowledge that scatters and ages out into one
  scannable place, not asking an LLM to invent postmortems at capture time.
- **Default scope is goal-local; global is an explicit, rare promotion.**
  Mechanical capture lands on the goal's scratchpad. Promotion to the global
  store is a deliberate brainstormer action (like `pin`). If the agent never
  promotes, nothing is lost — you have goal-scoped notes instead of global ones.
  This keeps the global store curated and scannable, not a firehose.
- **The global traps store is always present in context, like Pinned memories.**
  "Avoid this" must be in front of the agent at decision time with zero recall
  needed. Recall-gated avoidance is the same failure mode as the zero-call tools.
- **The global store has a hard token cap with a forcing function to prune**,
  same philosophy as the scratchpad's 1,500–2,000 cap. Without it the store rots
  into an unreadable junk drawer over months (the obvious place this design
  decays). The cap *is* the curation mechanism. See §4 Layer 2.

## 4. Architecture

### Layer 0 — The capture record (shape)

A terse, structured postmortem. Scannable by design:

```
tried:   <task.goal / approach, 1 line>
failed:  <from reviewer_verdict — truncate, do not re-summarize>
scope:   goal            # default; "global" only via promotion
next:    <optional; empty at capture, agent may fill on a later cycle>
src:     task_id, goal_id, cycle_ts
```

### Layer 1 — The triggers (existing code points, not new instrumentation)

Three failing transitions already exist. Hook capture onto them:

1. **Task fail verdict** — `run_cognitive.py:341`, where
   `update_task(reviewer_verdict=...)` already fires. On a *fail* verdict,
   mechanically append a Layer-0 record to the task's goal scratchpad. The 2nd
   fail of the same approach (retry chain + `previous_verdict`,
   `run_cognitive.py:280-285`) is the high-value case the prompt already cares
   about.
2. **Goal thrash** — `db.increment_stuck_iterations(root_id)`
   (`run_cognitive.py:832,850`). The existing `stuck_before < 2` gate
   (`run_cognitive.py:816`) already defines "this is going wrong."
3. **Root give-up** — `MAX_REACTIVATIONS` at `db.py:833`, where a root is
   abandoned `'done'-forever`. **The single most important trigger**: it is a
   terminal failure that produces *no* `status='done'` distillation, so the
   done-gated path provably misses it. Right now the root dies silently. Force a
   "why did this goal die" postmortem into the **global** store here.

### Layer 2 — The two landing lanes

- **Goal-scoped failures → the goal's scratchpad.** Reuse `db.append_scratchpad`
  (`db.py:2286`) verbatim. Already surfaced (`context.py:332`), already distilled
  on done. The only change is *guaranteeing* the append on a fail transition
  instead of hoping the agent writes it.
- **Global/environmental traps → a new `traps` store.** Same table shape as
  `scratchpads` (`db.py:235`) with `goal_id` NULL = global. Surfaced by mirroring
  the Scratchpad section (`context.py:332`) **without** the `if goal_id:` gate —
  a `forgettable=False` "Known traps" section, **always present**, like Pinned
  memories. Not goal-scoped, so **never cleared on goal-done** — this is what
  closes leak #1. Hard token cap (start ~1,500, tune); exceeding it returns an
  error to the promoting agent, forcing a choose-what-to-keep edit. An LRU /
  last-hit-wins eviction is the fallback if the agent never prunes.

### Layer 3 — The one discretionary action

`promote_trap(text)` (or promote-by-reference to an existing scratchpad line):
the brainstormer's explicit, rare action to lift a goal-local lesson into the
global store, having judged it environmental rather than goal-specific. Modeled
on `pin` — deliberate, capped, curated. This is the *only* point where the agent
is in the capture loop, and losing it degrades gracefully (goal-scoped notes
remain).

### Layer 4 — Not-done-gated distillation

Add a distillation trigger that is not `status='done'`: at the
`MAX_REACTIVATIONS` give-up (`db.py:833`), run the postmortem distillation into
the global `traps` store before abandoning the root. Reuses the consolidator's
existing distillation call path (`consolidation.py`); only the trigger and the
target store differ.

### Behavioral wiring

Prompt policy (the "data isn't behavior" lesson again):
- Read the always-present "Known traps" section before proposing an approach;
  treat a matching trap as a near-veto, not a footnote.
- After a 2nd same-approach failure, look in traps + the goal scratchpad before
  proposing the next move — the answer to "what was NOT tried" is often already
  recorded.
- Promote to global **only** when a failure is plainly environmental/tooling and
  would recur under any goal. Goal-specific failures stay on the pad. Mirror the
  timezone rule: rare, deliberate, never reflexive.

## 5. Shipping order (one part per session)

1. **Mechanical goal-scoped capture (the forcing function).** On the task fail
   verdict (`run_cognitive.py:341`) and the stuck-increment points, guarantee a
   Layer-0 record is appended to the goal scratchpad via `db.append_scratchpad`.
   No new store yet, no agent involvement. Immediate, low-risk: it makes the
   *existing* scratchpad-distillation path actually receive failure data instead
   of depending on the agent to write it. **Smoke test:** a task that fails
   review leaves a `tried/failed` line on its goal's pad without the brainstormer
   doing anything.
2. **The global `traps` store + always-on context section.** New table (clone
   `scratchpads` shape, `goal_id` NULL), accessors (`get_traps`, `write/append`,
   cap enforcement), and the always-present "Known traps" section in
   `context.py` (mirror `context.py:332`, drop the `goal_id` gate). Read-only
   from the model's side at this stage. **Smoke test:** a seeded trap row renders
   in the section on every cycle regardless of active goal.
3. **`promote_trap` action + behavioral wiring.** Add the action to
   `BrainstormerAction`, dispatch in `agents.py`, prompt block (read-traps,
   promote-rarely). Cap-exceeded returns an error that forces a prune.
   **Smoke test:** brainstormer promotes a tooling trap; it appears in the
   always-on section next cycle; over-cap promotion is rejected with a useful
   message.
4. **Seed from `docs/loop_trap_registry.md`.** One-time migration of the
   registry's durable traps into the global store (a seed script in the
   `seed_*.py` family). Makes the hard-won human knowledge live in the pipeline.
   **Smoke test:** the known traps (validator quoting, step-limit false-failure)
   are present and render.
5. **Not-done-gated distillation at give-up.** Wire the `MAX_REACTIVATIONS`
   transition (`db.py:833`) to run a postmortem distillation into the global
   store before abandoning the root. **Smoke test:** a root driven to
   MAX_REACTIVATIONS deposits a "why this died" trap; a normal `done` goal still
   distills via the existing path unchanged.

## 6. Key file/line references

- `run_cognitive.py:341` — reviewer-verdict write; task-fail capture trigger.
- `run_cognitive.py:280-285` — retry chain + `previous_verdict`; 2nd-fail signal.
- `run_cognitive.py:832,850,816` — stuck-iteration increments + the `< 2` gate.
- `db.py:833` — `MAX_REACTIVATIONS` give-up; the silent terminal-failure trigger.
- `db.py:235` — `scratchpads` table; shape template for `traps`.
- `db.py:2286` — `append_scratchpad`; reused verbatim for goal-scoped capture.
- `db.py:298` — memory `category` CHECK constraint (the migration we are avoiding).
- `db.py:261,426` — `reviewer_verdict` column + FTS index; the `failed:` source.
- `context.py:332` — Scratchpad section render; mirror (sans `goal_id` gate) for
  the always-on "Known traps" section.
- `consolidation.py:180`+ — done-gated scratchpad distillation; Layer 4 reuses
  its call path with a different trigger and target.
- `prompts/brainstormer.yaml:309-312,355,362,687` — existing failure-reasoning
  and rejected-approach prompt hooks; behavioral wiring lands near here.
- `prompts/consolidator.yaml:59` — `episode` = "what worked, what failed".
- `docs/loop_trap_registry.md` — seed source for Part 4.

## 7. Progress log

*(empty — parts shipped here as they land, in the MESSAGE_TIMING_SPEC §7 style:
what landed, files touched, design notes / accepted tradeoffs, verification.)*
