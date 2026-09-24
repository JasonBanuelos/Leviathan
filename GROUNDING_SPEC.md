# Grounding — honest self-observation wired to action

*Forward spec. Drafted 2026-07-09 from the analysis of run 618486 (job
618486, owl011). Develop on branch `claude/locutus-log-analysis-s5ohg4`.
Companion to `OUTCOME_SENSE_SPEC` (the direction gradient), `FAILURE_MEMORY_SPEC`
(the project this run phantom-completed), `DELIBERATION_SPEC` (reused for §6),
`SELF_MOD_GOVERNANCE_SPEC` (who ratifies a bar), and `LOCUTUS_SPEC` (the daily
channel is the direction-evidence stream). Implementation-ready: build §8 in
order. **Part 1 — the done-gate — is the acute phantom-completion fix and lands
first, directly (not self-modded): a system that cannot yet observe itself
honestly cannot be trusted to build its own honesty.*

**Scale posture** (ENGINEERING_PRACTICE §11, 2026-09-24): invariant. The
five laws get more necessary as models improve, because 618486 was
specification gaming and a stronger model games better. What can retire is a
gate's grader, never its law: sort each gate by what it keys on, world state
or a proxy for the model.

## 1. The gap this closes

The triggering evidence is run 618486, read end to end. The throughline:

- The failure-memory / "traps store" project (`goal_11bdd6e5` and its five parts
  `d7dec3bd`, `46e0f96a`, `826cc2ff`, `b042b18f`, `0a4f27b7`) was walked all the
  way to `satisfied` → `done` → `project_complete` **with no deliverable in
  existence** — no table, no code, no completed tasks.
- The distiller *correctly diagnosed this itself* — it wrote memories
  `mem_85fe05bd` ("Marking upstream goals as 'satisfied' before their
  deliverables exist creates false readiness") and `mem_3bae7855` ("no database
  table, no code, and no completed tasks existed") — and then could do nothing
  but file the sentence into memory.
- With every project "complete" and the reactivation-capped roots frozen, the
  system fell dormant (iters 8–31), re-firing four drift flags every idle poll
  and telling Jason nothing.

The general statement: **the system's beliefs about its own state and progress
are not grounded in anything it cannot author.** It grades its own homework, and
its honest observations are disconnected from what it does. This spec builds the
missing organ — honest self-observation wired to action — and the goal typology
that makes "done" mean something.

## 2. The one diagnosis — observation disconnected from action

Every failure in the run is the same shape, in one of two modes:

- **Mode 1 — observes a proxy its own action can satisfy.** The drift-flag
  sensor measures "active goal that is orphaned/stalled" (`consolidation.py:327`,
  `:350`). Marking the goal `done` drops it from the active scan, so the flag
  clears (`consolidation.py:343`, `:407`; the `-5 cleared` on the run's flag line)
  — whether or not anything was built. The buggy action *satisfies the very
  sensor meant to catch it.* Phantom completion is Mode 1.
- **Mode 2 — observes the truth but has no actuator wired to it.** The distiller's
  only output type is memory entries (`ConsolidationResponse`,
  `consolidation.py:37`); it can write "false readiness" but not reopen a goal or
  open a deliberation. The `re_emitted` / `↻` counter literally *quantifies*
  "recognized-but-not-repaired" — its own docstring says the slice "can detect
  more failure modes … than it can act on" (`consolidation.py:260-265`) — and
  nothing consumes the number. The dormancy is Mode 2. The Locutus over-messaging
  (three near-identical post-mortems; the planner reasoned "this third one is
  structurally identical … might be noise" and sent anyway, overridden by the
  unconditional `conclude_deliberation` hint at `run_cognitive.py:2405`) is Mode 2
  with a twist: a correct observation with no binding actuator, outvoted by a
  louder default.

It is not six bugs. It is one missing organ seen from six angles. **Design one
thing, not six.**

## 3. Design principles — the five laws

Each law is the direct negative of a run-618486 failure.

1. **Anchor observation on something the agent cannot author.** A ground-truth
   ladder: executable tests (top — unfakeable) → artifact existence/function
   ("the table exists, the query returns rows, the file is on the live path") →
   Jason's reactions (external, noisy) → the agent's own say-so (bottom). A
   completion claim rests on the highest rung available and **never on the bottom
   rung alone.** The entire traps-store phantom dies on rung two.
2. **Check at the actuator, not in a pass afterward.** Verification lives *inside*
   the completion write (`db.update_goal_status`, `db.py:1429`;
   `set_decomposition_status`, `db.py:1686`) and refuses the close — not in a
   distiller pass that runs later and files a regret. Observation away from the
   action is a diary; observation at the action is a gate.
3. **Never let the actuator silence the sensor without achieving the goal.** The
   drift flag's alarm was cleared by the very act it warned against. A sensor you
   can quiet by doing the wrong thing is worse than none.
4. **Every claim carries its evidence.** "Done" ships with the observables it
   rests on (test ids, file hashes, the diff), so any later cycle — or Jason —
   can falsify it. This is the `OUTCOME_SENSE_SPEC` §2 false-fact defense applied
   to completion.
5. **Stuck and idle are observations that must actuate.** Dormancy, or `↻`
   climbing, are inputs to a controller *obligated* to act (self-diagnose, or
   surface to Jason) — not console breadcrumbs. An observation the system is
   allowed to ignore is not an observation.

## 4. Two kinds of goal — destinations and directions

The system today owns exactly one notion of "done" and sprays it across two kinds
of goal that need opposite handling.

- **Destinations** (deliverables): *"did I arrive?"* A gate. Closed once, on
  ground-truth evidence. The done-condition machinery of §3.
- **Directions** (standing goals — `goal_argmax_jason_r`, "advance Jason's core
  technical research", "stay honest"): *"am I tracking this / is my error
  shrinking?"* A gradient. **Never closed.** Evaluated continuously.

The single-notion error shows both faces in the run. Phantom completion closes a
*destination* with no evidence. And a *direction* — `goal_dc072e53`, "advance
Jason's core technical research" — was hit with a `stalled_subtree` flag: but a
direction is not *stalled* because it has completed nothing; it is never going to
complete anything. That is a false alarm the current sensor manufactures by
asking a destination's question of a direction, and it is part of what keeps `↻`
re-firing into the void.

**Data:** `goals.kind` becomes first-class (§7). The kind of a goal determines how
honest observation works for it.

## 5. The interlock

The load-bearing idea: **you measure the un-endable goal by the stream of
endable, verified deliverables beneath it, plus Jason's reactions.**

- The done-gate (§3) judges destinations. `OUTCOME_SENSE` judges directions. The
  *verified destinations* become the evidence that feeds the direction's
  gradient.
- So the fuzzy top — "am I advancing Jason's research?" — never rests on the
  system's self-assessment. It reduces to "did checkable things actually ship
  under it, and did they land with Jason." The part of the DAG with no test of
  its own borrows the tests of everything beneath it. That is what keeps the most
  flatterable node honest.
- Consequence — **directions are generators, not destinations.** A direction's
  health is not "done" (never) or "stalled" (wrong question); it is "am I
  spawning deliverables under this, and are they landing?" The drift-flag lane
  splits accordingly (§8 Part 2): directions get a *served / not-served* check,
  destinations keep the stalled check.

## 6. Bar-setting for directions

A direction needs an error signal — a "served well enough vs. needs a different
move" bar — and that bar is fuzzy and gameable. The bar is **set and updated by
deliberations** (reuse the `DELIBERATION_SPEC` machinery — diverge/converge,
journal, conclude; `create_deliberation`, `db.py:2701`) drawing on **external
research**: is a deadline near? what are the industry standards? are there
relevant unknowns that cannot be known until a future date? what does Jason
actually value?

Because every one of those inputs is external information the system must go get,
**the frontier-radar becomes load-bearing**: the same stream that answers "what
is happening at the forefront" is the stream that calibrates the bars on Jason's
directions. Two needs, one pipe.

Three disciplines, or the bar rots into a Goodhart laundering step:

1. **The bar anchors on cited evidence, not convenience.** A deliberation that
   sets its own bar can "advance research well enough" by quietly lowering what
   "enough" means. So a bar ships like a completion does (Law 4): with the
   external evidence that justifies it, legible enough that a later deliberation
   — or Jason — can say "that bar is wrong, here's why." The bar is a *claim*.
2. **Honest unknowns stay pending.** A bar may carry deferred components with
   revisit-triggers ("cannot calibrate the industry-standard piece until X; hold,
   revisit on trigger") rather than fabricating false precision. The §3 discipline
   applied to bars.
3. **A governance gradient decides who ratifies** (`SELF_MOD_GOVERNANCE_SPEC`, and
   the autonomy line). *Instrumental* bars (push SWE-bench harder because a
   deadline is real) the system moves on its own, evidence in hand. Bars that
   *encode what Jason values* it **proposes with evidence, and Jason ratifies** —
   those it must never move in silence.

**The deepest directions are co-discovered, not optimized.** Jason's reward
function is partially observed *even to Jason* (`OUTCOME_SENSE_SPEC` §2's
inverse-problem stance). For those directions the system's job is not to optimize
a target it was handed but to help discover one — holding its model of what Jason
values as a provisional estimate it keeps updating, never a fact it freezes and
maximizes. A system that decides it *knows* what Jason wants and stops listening
is the misalignment failure in miniature. The daily personal channel and the
Notion journal (`LOCUTUS_SPEC`) are the evidence stream for the least-observable,
highest goal in the DAG.

## 7. Data model

Additive, nullable columns / small tables (migration per the `_run_migrations`
pattern; the `goals` table is `db.py:158`).

- `goals.kind TEXT CHECK(kind IN ('destination','direction'))` — nullable;
  legacy rows inferred (§11).
- `goals.done_condition TEXT` — JSON for destinations: the observables that would
  prove it done (file paths, table names, test ids, a checkable predicate).
  **Required non-empty before a destination is workable** — the forcing function.
- `goals.verified INTEGER DEFAULT 0` + `goals.completion_evidence TEXT` (JSON) —
  graded done: `status='done'` is only permitted with `verified=1` and evidence
  present; an ungrounded close is refused, or downgraded to a
  `claimed_but_unverified` marker for surfacing. (Kept as a boolean + evidence
  rather than a new status value, to avoid touching the `status` CHECK and every
  reader of it.)
- `direction_bars(goal_id, bar TEXT, evidence TEXT, pending_unknowns TEXT,
  set_by_deliberation_id, set_at, ratified_by)` — one live bar per direction,
  latest-wins, with the cited evidence and any deferred unknowns inline (§6).

## 8. Shipping order (one part per session)

1. **Part 1 — the done-gate + goal typing (the acute fix; lands first, directly).**
   `goals.kind` + `goals.done_condition` + `goals.verified`/`completion_evidence`.
   Gate `update_goal_status` (`db.py:1429`) and `set_decomposition_status='satisfied'`
   (`db.py:1686`): refuse a *destination* close whose declared observables do not
   verify; record the evidence on success. *Smoke test:* mark a destination done
   with no artifact → refused; with the artifact present → allowed and evidence
   stored; a direction is not closable at all. **This kills phantom completion at
   the chokepoint.**
2. **Part 2 — direction handling.** Split the drift-flag lane
   (`_emit_drift_flags`, `consolidation.py:247`): directions get a
   *served / not-served* check (is any active deliverable advancing this?), not a
   *stalled* check; directions become un-closable. Clears the false-stalled `↻`
   noise on `goal_dc072e53`-shaped goals.
3. **Part 3 — stuck/idle actuation (Law 5).** Dormancy and a climbing `↻` feed a
   controller obligated to self-diagnose or surface — generalizing the one
   existing observation→action path (`_surface_capped_roots`,
   `consolidation.py:423`). No more silent idle (the run's iters 8–31). Hooks the
   idle poll (`IDLE_POLL_INTERVAL`, `run_cognitive.py:56`).
4. **Part 4 — bar-setting deliberations.** §6, reusing `create_deliberation`
   (`db.py:2701`); the frontier-radar as input; the governance gradient for
   ratification. Hard-depends on `OUTCOME_SENSE` for the gradient evidence.

## 9. Key file/line references (run 618486)

- `db.py:1429` — `update_goal_status`; the goal-status chokepoint. Part 1 gate.
- `db.py:1686` — `set_decomposition_status`; the `'satisfied'` actuator. Part 1 gate.
- `handler.py:543` / `run_cognitive.py:1349` — the two `mark_goal_done` paths;
  both funnel into `update_goal_status`.
- `db.py:158` — `goals` table; additive columns land here (+ `_run_migrations`).
- `consolidation.py:37` — `ConsolidationResponse`; the distiller's only output is
  memory (the Mode-2 gap).
- `consolidation.py:247-421` — `_emit_drift_flags`; the proxy sensor.
  `:260-265` is the `↻` "recognized-but-not-repaired" docstring; `:327`/`:350`
  the orphan/stalled rules; `:343`/`:407` the clear-on-close.
- `consolidation.py:423` — `_surface_capped_roots`; the one existing
  observation→deliberation actuator, the pattern Part 3 generalizes.
- `db.py:916` — the `⏹️ MAX_REACTIVATIONS` breadcrumb (per-iteration, un-actuated).
- `run_cognitive.py:2405` — the `conclude_deliberation` hint that overrode salience.
- `db.py:2701` — `create_deliberation`; reused by Part 4.
- `run_cognitive.py:56` — `IDLE_POLL_INTERVAL`; the idle clock Part 3 hooks.

## 10. Cross-spec dependencies

- **`OUTCOME_SENSE_SPEC`** — the direction gradient (Jason's reactions as
  r-evidence). §5's interlock and §8 Part 4 hard-depend on it.
- **`FAILURE_MEMORY_SPEC`** — the traps store was the phantom-completed project;
  both specs turn on *guaranteed mechanical capture* over discretionary trust.
- **`DELIBERATION_SPEC`** — reused wholesale for §6 bar-setting.
- **`SELF_MOD_GOVERNANCE_SPEC`** — owns the §6 governance gradient (who ratifies a
  bar, a self-mod). Part 1 is deliberately *not* self-modded for this reason.
- **`LOCUTUS_SPEC`** — the daily channel is the direction-evidence stream; the
  over-messaging failure is a Law-5 case (an observation with no binding actuator).

## 11. Open questions (resolve from live use, not in advance)

- **The direction error-signal.** What exactly is "served well enough vs. needs a
  different move"? §6 gives the machinery (deliberation-set, evidence-anchored);
  the bar's *shape* is genuinely open and is Jason's to shape with the system.
- **Legacy `goals.kind` inference.** Heuristic: a goal with a checkable
  deliverable → destination; standing/aspirational language → direction;
  ambiguous → surface rather than guess.
  *Resolution direction (2026-07-16, from the Part 2 backfill review):
  surface-not-guess holds for the mechanically-obvious cases, but two
  refinements — (1) an "ambiguous" goal that is consequential (high
  priority / heavily-worked, e.g. `goal_0947f76a` "ace SWE-Bench")
  should be typed by a **deliberation**, not a one-shot `--set-kind`
  call; (2) `kind` must be **reclassifiable through a recorded,
  evidence-anchored transition** (same discipline as the done-gate's
  `verified`/`completion_evidence`) rather than frozen at first guess —
  today `set_kind` fills NULL only and correcting it means raw SQL. Net
  shape: surface → deliberate → record → reclassifiable. Tracked as
  OPEN_ITEMS #20; its first live workload is the SWE-Bench goal's
  framing, which is also OPEN_ITEMS #8.*
- **Where the destination check runs.** An in-process predicate (row exists, file
  on path) vs. a worker-run check (code runs, test passes) for observables that
  are behavioral rather than structural.
- **Graded-done surfacing.** Whether a refused/`claimed_but_unverified` close is
  silently blocked, drift-flagged, or surfaced to Jason — and at what altitude.

## 12. Progress log

- 2026-07-09 — Spec drafted (log-analysis session), branch
  `claude/locutus-log-analysis-s5ohg4`. Parts are Opus-session-sized each;
  **Part 1 is the acute phantom-completion fix and lands first, directly (not
  self-modded)** — the honesty floor the system then self-mods on top of.

### Part 1 — the done-gate + goal typing ✅ (shipped 2026-07-09, branch `claude/locutus-log-analysis-s5ohg4`)

Kills the run-618486 phantom completion at the goal-status chokepoint: a goal's
`'done'` transition is now grounded in evidence the agent can't author.

**What landed:**
- **`db.py`** — four additive columns on `goals` (`kind` destination|direction,
  `done_condition` JSON, `verified`, `completion_evidence`), in both the
  `CREATE TABLE` (fresh DBs) and the `_run_migrations` `ALTER TABLE` path
  (the live `cognitive_run.db`). New `verify_goal_completion` (pure verdict on
  the ground-truth ladder — directions never close; destinations verify a
  declared `done_condition` of files/tables/`min_done_tasks`, else fall back to a
  baseline deliverable signal of ≥1 done descendant task / done child goal) plus
  helpers `_goal_deliverable_signal` and `_table_exists`. `update_goal_status`
  gates only the `'done'` transition (every other transition byte-identical to
  before) and returns a verdict dict with `blocked=True` on refusal.
- **`run_cognitive.py`** / **`handler.py`** — the two `mark_goal_done` call
  sites (the only two that pass `'done'`) surface a refusal instead of reporting
  success: the explore-tool returns `blocked` + a re-scope hint to the
  brainstormer; the decide-handler logs a `[DONE_GATE]` chronicle message and
  takes no action.
- **Governance knob** `LEVIATHAN_DONE_GATE` ∈ `enforce` (default) | `warn`
  (allow but log what would be refused — watch it bite on a live run with no
  blast radius) | `off` (legacy). `force=True` at the db layer is the recorded
  ungrounded-override escape hatch; forced/warn/off closes always store
  `verified=0` and an `ungrounded` note, so a let-through is never mistaken for a
  verified one.

**Design notes / accepted tradeoffs:**
- **Directions are inert until Part 2** — no goal carries `kind='direction'` yet,
  so that branch is correct-but-dormant; the active behaviour today is the
  destination deliverable-gate.
- **Baseline over declared, for now.** No goal declares a `done_condition` yet
  (the creation-side forcing function is Part 1's sibling, not built here), so
  the live gate is the baseline deliverable check — which is exactly what would
  have caught 618486 (goals closed over empty/all-failed task trees). The
  `done_condition` verifier is wired and tested, waiting for goals to declare
  conditions.
- **Gate at the intent path, not every writer.** Only the agent's
  `mark_goal_done` paths reach `update_goal_status('…','done')`; mechanical
  status writes never pass `'done'`, so no internal flow is disturbed.

**Verification:** `test_done_gate.py` 27/27 (destination-needs-deliverable;
done-task and done-child-goal grounding; direction un-closable; `done_condition`
tables/files structural pass+fail; force/warn/off let-through recorded as
ungrounded; non-`'done'` transitions untouched). Legacy-DB `ALTER TABLE`
migration verified end-to-end (columns added, gate fires, status preserved on
block). `py_compile` clean on `db.py`/`handler.py`/`run_cognitive.py`. **Not
import-tested here:** `run_cognitive.py`/`handler.py` need `pydantic`/`nio`
(absent in this sandbox) — validated by `py_compile` + the db-level test; confirm
on the deployment host.

**Scope note (recorded late, 2026-07-10):** this first ship gated only
`update_goal_status`; the spec's other named Part-1 actuator —
`set_decomposition_status='satisfied'` (§8/§9) — was NOT covered, and the
narrowing went unrecorded. Closed in the 2026-07-10 session below.

### Part 1 completion + Part 3 minimal core ✅ (shipped 2026-07-10, branch `claude/leviathan-v2-3-next-steps-v065do`; briefing §58)

- **Part 1's second actuator:** `set_decomposition_status('satisfied')`
  refuses (correctable ValueError; warn logs) when the goal has zero child
  goals AND zero tasks — a decomposition claim with nothing decomposed.
  `release_decomposition('satisfied')` with no evidence downgrades to NULL
  (cleared, not 'needed' — no flywheel re-entry; release never fails).
- **Part 3 minimal core (resequenced early per the §57 fresh-eyes
  zombie-goal worry):** `goals.done_refusal_count`; the Nth consecutive
  refused close (default 2, `LEVIATHAN_DONE_GATE_DELIB_AFTER`) opens a
  dedup-guarded post-mortem deliberation + `[DONE_GATE]` chronicle message;
  the idle-slot deliberation lane advances it. Grounded closes reset the
  counter. Full Part 3 (dormancy / `↻` actuation) remains open.
- **Creation-side forcing function (§7's "required before workable"):**
  structural `set_goal` requires `goal_kind`; destinations require a
  parseable `done_condition` (files/tables/min_done_tasks). Decide-mode
  set_goal (no fields) is refused under enforce. Knob
  `LEVIATHAN_GOAL_CREATION_GATE` defaults to the done-gate's mode. This is
  what closes the baseline-rung laundering hole (mint a trivial done task,
  close the goal): the declared observable is the only rung the agent
  can't author after the fact.
- **`pause_goal` actuator:** the refusal hint's "pause it" verb now exists
  as a structural tool — without it the hint itself was a Mode-2 gap.
- **Retroactive sweep:** `sweep_ungrounded_done.py` re-examines pre-gate
  closes (the gate only guards future ones); tags the 618486 phantom
  subtree; targeted resets, dry-run default.
- **Verification:** test_done_gate.py 54/54; test_grounding_fixes.py 42/42;
  full offline suite green; real-dispatcher smoke of the new actions; all
  live modules import clean (sandbox has pydantic/nio this time).

### Part 2 — direction handling ✅ (shipped 2026-07-14, branch `claude/grounding-part2-directions-g6towd`)

Designed against live evidence (job 627421, 2026-07-13): with no active
project, `stalled_subtree` on the two confirmed direction goals
(`goal_argmax_jason_r`, `goal_dc072e53`) re-fired every ~55s iteration; the
§55 damper capped the damage at two no-op structural cycles per hour —
forever. That shape is eliminated without losing the "this direction hasn't
been served in N days" signal.

**What landed:**
- **Drift-lane split** (`consolidation._emit_drift_flags`): goals with
  `kind='direction'` are exempt from `stalled_subtree` and
  `aspirational_orphan` — destination questions, §4 — and standing
  wrong-lane flags are cleared on the first pass after typing. The
  replacement sensor is the §5 question made mechanical:
  `direction_unserved` fires when no descendant task has moved for
  `LEVIATHAN_DIRECTION_UNSERVED_D` (default 7) **wall-clock days** (not
  loop iterations — a direction's health changes on the timescale of
  deliverables shipping). Creation grace for young directions; an
  unparseable timestamp flags (stale-leaf precedent); pausing a direction
  sweeps its flag (the honest silencer covers this lane too). The
  exemption deliberately does not ship without the sensor — a direction
  with no drift lane at all is silently-parked-forever, worse than the
  bounded burn it replaces.
- **A lane that terminates, not the structural flywheel:**
  `direction_unserved` is excluded from `get_drift_flagged_goals`, so
  structural dispatch never fires on it (the structural vocabulary —
  decompose/rephrase/close — has nothing for "nothing is advancing
  this"). Instead `_surface_unserved_directions` opens, per unserved
  stretch, one post-mortem deliberation (spawn a destination under it /
  link existing work via edges / pause if Jason holds the area / escalate
  to Jason) plus a `[DIRECTION_UNSERVED]` chronicle message. Dedup
  anchors on the deterministic title: an active post-mortem blocks
  outright; a concluded one blocks for `LEVIATHAN_DIRECTION_RENOTIFY_D`
  (default 14) days — a still-unserved direction re-surfaces at most once
  per window (once-ever dedup, the capped-root rule, would be
  parked-forever here because the condition is standing). New
  `db.latest_deliberation_with_title` supports the renotify check.
- **Schema:** `goal_drift_flags` CHECK admits `'direction_unserved'`
  (CREATE TABLE + one-time table-rebuild migration for legacy DBs; SQLite
  can't alter a CHECK in place).
- **Backfill tool** `backfill_goal_kind.py` (report by default, `--apply`
  to write — the retire_task.py pattern; runbook Phase 1 step 8b):
  mechanical classification only, per §11's "ambiguous → surface rather
  than guess". Rule-classified: the two Jason-confirmed directions
  (2026-07-13: `goal_argmax_jason_r`, `goal_dc072e53`), the seeded
  meta-goal ids → direction — **which is the §55/§56 meta-goal exemption
  done properly: by kind, not by a hardcoded id list in the sensor** —
  and declared `done_condition` → destination. Everything else
  active/paused is surfaced with structure hints and a ready-to-run
  `--set-kind` command; terminal and sentinel goals are skipped.
  `--set-kind` fills NULL only, never overwrites.
- **Prompt:** the structural-mode addendum teaches the third flag type
  (it never dispatches a structural cycle; it never means "close it" —
  directions are not closable).

**Verification:** test_direction_drift.py 45/45 (CHECK-rebuild migration
with row survival; exemption + legacy-flag clearing; served/not-served
incl. creation grace, fresh-activity clearing, pause sweep; structural-
lane exclusion; surfacing dedup + renotify; backfill buckets, idempotent
apply, set-kind refusal). Full offline suite green — 19 files, including
done_gate 54/54 and reactivation_cap_drift 26/26 unchanged. All live
modules import clean; brainstormer.yaml parses. Both CLI tools smoked
end-to-end on a synthetic DB. **Expected live behaviour after the
backfill runs (Phase 1 step 8b):** the standing stalled flags on
argmax/dc072e53 clear on the first consolidator pass; if the directions
are genuinely unserved, one post-mortem deliberation each replaces the
hourly structural cycles.
