# Goal→Project→Task DAG — design review

*2026-08-12, branch `claude/grounding-deploy-spec-review-qdndo1`. OPEN_ITEMS
#26, requested by Jason 2026-07-19. Method mirrors GROUNDING_AUDIT: enumerate
the graph's states and edges as actually built, test each against the
pathologies the job logs have already produced (627421, 631401/the #8 report,
618486, the §55 churn), rank findings, recommend. Findings are numbered
D1–D8 (D-prefix so they never collide with the grounding audit's F-numbers).
Review only — no code on this branch; every recommendation is queue-gated.*

*Companion docs: GROUNDING_SPEC (kinds, done-gate), KIND_RECLASSIFICATION_SPEC
(the kind writer), GROUNDING_AUDIT (actuator gates), OPEN_ITEMS #19 (the
activate_project design this review folds in and bounds).*

---

## 1. The graph as built

Two coupled structures, three lanes that walk them.

**The goal DAG** (`goals` + `goal_edges`): nodes carry `status`
(active/paused/done), `kind` (destination/direction/NULL-legacy),
`done_condition`, `decomposition_status` (NULL/needed/in_progress/
satisfied/failed + claim fields), drift bookkeeping, `done_refusal_count`.
Edges are directed `contributes_to`/`requires`, PRIMARY KEY (from_goal,
to_goal), self-loops and cycles refused at the actuator (`add_goal_edge`
walks reachability before insert — this is already right).

**The task tree** (`tasks.parent_id`): roots are "projects"; leaves are the
executable unit. Eight statuses (pending/active/done/failed/stuck/
awaiting_human/failed_resolved/paused). Coupled to the goal DAG only by
`tasks.goal_id` — there is no structural edge between a goal's DAG position
and its tasks' tree position.

**The lanes:**
- **Project lane** — the main loop's P2–P4, driven exclusively by
  `get_active_root_task()`: one active root at a time (status ladder
  active > pending > awaiting_human, then goal priority), with the
  done-root reactivation sweep (cooldown 300s, cap `MAX_REACTIVATIONS`=5)
  as its second pass.
- **Structural lane** — drift-flag / `decomposition_status='needed'`
  driven, budgeted (`_structural_budget_allows`), claim-CAS'd, terminal
  modes routed by `_route_structural_terminal` (mark_goal_done and
  needs_human actuated; everything else refused loudly — the 627421 fix).
- **Deliberation lane** — paced (900s), gets slots only when the ladder
  has nothing better: no-project idle, awaiting_human, damped
  re-strategize, healthy-idle P5.

What the lanes can and cannot do to the graph is the subject of most of
the findings below.

## 2. Findings, ranked

### D1 (P0, design gap) — The goal DAG has no execution verb; only the task tree dispatches

`get_active_root_task()` is the sole gateway to execution, and it reads
ONLY the task tree. A goal — however grounded, decomposed, and
deliberation-endorsed — is invisible to dispatch until something creates a
root *task* for it, and the verbs that do that (`new_project`,
`worker_prompt`) live in project-lane decide modes that the structural/idle
lane cannot actuate (`[STRUCTURAL_DROP]` by design since 2026-07-16).

This is the deep structure under job 627421: the idle lane designed three
plausible project trees as *goals*, could not staff any of them, paused
everything, and asked twice for a Jason who never came — 62/62 decisions
from structural cycles, every staffing terminal dropped. The 2026-07-16
mitigation made the drops loud; the gap itself is this finding.

**Recommendation — build `activate_project(goal_id)` to the OPEN_ITEMS #19
bounds** (that design is endorsed here as reviewed; restated so this doc is
self-contained):
- (a) **single-active invariant**: refuse when any root task is active —
  activation fills an idle slot, never fans out;
- (b) **grounded target only**: parseable `done_condition`
  (creation-gate parity via `db.parse_done_condition`) + a non-thin
  decomposition (the F4 grader) — the verb rides ON the enforce rails;
- (c) **paced**: one activation per window (reuse the damper pattern, not
  a new mechanism);
- (d) **deliberation-gated**: the target must be named by a *concluded*
  self-direction deliberation (source recorded, KIND_RECLASSIFICATION
  precedent: `source='deliberation:<id>'`).

**Actuation site**: a routed structural *terminal mode* in
`_route_structural_terminal`, symmetric with `mark_goal_done` — activation
should END the structural cycle (the lane's job is done; the project lane
picks up the new root next iteration), and that routing point already
exists, is tested, and is loud on refusal. Mechanically: create-or-unpause
the root task for the goal (create if none; unpause if a paused root
exists — one verb, both cases), stamp a `[ACTIVATE]` chronicle line, let
P2 dispatch the first leaf naturally. Do NOT also dispatch the leaf inside
the verb — P2 already owns dispatch and its stale-leaf gate must not be
bypassed.

Watch the live evidence first (DEPLOY_NEXT §11's manual unpause IS this
verb human-operated); spec the pacing/gate strictness from how often the
idle lane reaches a confident grounded choice vs. a genuine Jason-question.

### D2 (P0, **SHIPPED 2026-08-13**) — Terminal obligations wait for idle slots that a busy system never grants

**Fix shipped as specified below.** `conclude_deliberation` now hands the
head of the report to `locutus.deliver()` in the same call
(`_deliver_conclusion` / `_conclusion_lead` in run_cognitive.py; knob
`LEVIATHAN_CONCLUDE_DELIVERY`, lead cap `LEVIATHAN_CONCLUDE_LEAD_CHARS`).
Routed through the salience gate rather than bypassing it — machinery
opens post-mortem deliberations too, and those concluding is exactly the
housekeeping the §57 contract keeps away from Jason; the gate makes that
call mechanically instead of asking the model to. A refusal is not silent
loss: the matched markers come back in the tool result with the
re-express path. Delivery is best-effort by contract — no fault may undo
the conclude. brainstormer.yaml and the #22 horizon seed were updated to
stop demanding a manual send (which would now duplicate) and to demand
front-loading instead, since the head of the report IS the message.
test_conclude_delivery.py (46); suite green (40 files).

The #8 delivery loss, generalized. A concluded deliberation carries an
obligation (deliver the report through Locutus), but delivery depended on
a later idle-lane slot — and the ladder gives the deliberation lane slots
only when the project lane is quiet. Job 631401 concluded at brainstormer
step 40/40, went straight to busy, and Jason got the report by reading the
DB two days later. The single-active-project design plus
strict-priority scheduling means **any obligation parked on "the idle lane
will get to it" can starve unboundedly.**

The general principle (GROUNDING Law 5 extended): **a terminal state's
obligations must actuate AT the terminal, not be left as a later cycle's
discretion.** The seed_horizon_deliberation script already encodes
"same-cycle delivery on conclude" as *prompt* discipline; that is the
618486 lesson-shape again — perception without governance.

**Recommendation**: make delivery a property of the conclude *actuator*:
`conclude_deliberation` (the tool/handler, not the prompt) hands the
report's summary to `locutus.deliver()` in the same call, before the cycle
ends. `deliver()` already handles door/quiet-hours/dedup correctly, and a
held draft delivers at door-open with no further model cycle — so the
obligation leaves the starvable lane entirely. Cheap (one call site),
testable offline, and it retires the failure class rather than the one
instance. The report-class door semantics question (§55) is unchanged by
this — routing through `deliver()` inherits whatever that answer becomes.

### D3 (P1) — Capped reactivation creates a permanent zombie class with no exit lane

When a 'done' root with incomplete children hits `MAX_REACTIVATIONS`, the
state freezes: root stays 'done', children stay open, the incompleteness
scan re-detects it every iteration forever, and the only outputs are a
throttled ⏹️ breadcrumb and manual `retire_task --include-children`
(which itself needed two rounds of fixes to actually work — the walk/
sensor parity lesson). The graph holds a durable self-contradiction ("done"
over live work) that only Jason's hand can resolve.

Compare the done-gate's refusal ladder: N refused closes → post-mortem
deliberation → an exit lane *the system owns*. The reactivation cap — the
same "this project cannot settle" signal from the other direction — has no
equivalent.

**Recommendation**: on cap-hit (once, not per-sighting), open a
dedup-guarded post-mortem deliberation mirroring the done-gate's, whose
conclusion must end in one of the honest exits: retire the open subtree
with reason (`failed_resolved`, Law 4), or reactivate-with-plan (an
explicit cap reset recorded with evidence — a deliberate second wind, not
a silent counter bump). The existing conclude machinery + D2's
actuate-at-terminal rule carry the rest. A `reactivation.capped_roots`
counter belongs in VITALS Part 1.

### D4 (P1) — `decomposition_status='satisfied'` is a write-once claim, never re-sensed

The release-time gate (2026-07-10) downgrades an evidence-free 'satisfied'
— but only at write time, only under enforce, and only for the
zero-children case. Nothing ever re-examines a 'satisfied': rows written
before the gate keep it (the #8 report tripped over 'satisfied'-with-
zero-tasks on exactly such a row), and a goal whose decomposition was real
but whose subtasks were all later retired/failed keeps 'satisfied'
indefinitely. Every drift sensor in the system auto-clears when its
condition stops holding; this one status is asymmetric — it is a claim
with no sensor behind it.

**Recommendation**, two cheap halves:
- (a) a one-time retro sweep of legacy 'satisfied' rows against
  `_goal_deliverable_signal` (the `sweep_ungrounded_done.py` pattern;
  dry-run default, rides a deploy sheet);
- (b) a consolidator pass re-check: 'satisfied' with zero live descendants
  → downgrade to NULL with one chronicle line (symmetric with drift-flag
  auto-clear; NULL not 'needed', preserving the §56 anti-flywheel choice
  the release gate already made).

### D5 (P1) — Nothing forces edges at goal creation; the graph fragments by default

`set_goal` accepts edges but does not ask for them; most goals are created
edgeless, and the #4 diagnosis measured the result (an orphan-dominated
graph, directions that cannot see their descendants, lineage retrieval
degraded to global_fallback). The judgment half is queued (#4c rides the
#8 deliberation's `contributes_to` output; the #8 report already names its
chain) — but without a creation-side forcing function the corpus re-
fragments as fast as it is healed. The `done_condition` creation gate
proved the pattern: warn-ramp forcing at creation beats retroactive
backfill.

**Recommendation**: a creation-side edge gate, warn-first
(`LEVIATHAN_EDGE_GATE`, defaulting to the done-gate ramp like every other
gate): `set_goal` creating a goal with no outbound `contributes_to` — and
whose kind is not 'direction' (top-level directions legitimately serve
nothing above them) — gets refused/warned with the hint "name what this
contributes to; if it serves nothing, why does it exist?". Hold at warn
until the #4c backfill lands so the gate never blocks healing work behind
unhealed history.

### D6 (P2) — Cross-tier status divergence is checked in one direction only

`project_complete` is gated on task-tier incompleteness (F1), but the
reverse direction is open: `verify_goal_completion` checks evidence
(done_condition observables, deliverable signal) and never checks for
OPEN tasks — a destination can close 'done' with pending/active tasks
still attached to it. Those tasks remain live graph: a paused root under
a closed goal passes `switch_project`'s status validation
(active/paused/pending) and can be reactivated and executed — work
resurrected for a goal the system already declared finished, the
launch-day stale-intent shape at the goal tier.

**Recommendation**, instrument-first (the F8 discipline):
- (a) add cross-tier invariant checks to `goal_graph_audit.py` (read-only,
  already the DAG's instrument): 'done' goals with open tasks, active
  tasks under paused goals, roots whose goal_id no longer resolves;
- (b) on live evidence, the cheap guards: the done-gate's verdict gains an
  open-tasks arm (refuse or demand explicit subtree retirement — F1
  parity, one query), and P2/`switch_project` chronicle loudly when
  dispatching work whose goal is terminal.

### D7 (P2) — 'paused' has no dwell sensor at either tier (F8, extended)

`pause_goal` was built as the honest silencer, and F8 already noted paused
*goals* have no dwell sensor. The task tier is worse: a paused ROOT is
invisible to `get_active_root_task`, to every drift flag (those read
goals, not tasks), and to dispatch — reachable only by an explicit
`switch_project`. 627421's endgame was exactly this: pause everything,
ask for Jason, go dark. With D1's `activate_project` built, a long-paused
grounded project is precisely the input the idle lane should be weighing —
today nothing surfaces it.

**Recommendation**: one consolidator dwell check covering both tiers
(paused goal / paused root older than threshold days) → surfaces through
the deliberation lane like `direction_unserved` (dedup-guarded, renotify
window, never structural dispatch). Explicitly an input feed for D1's
activate/surface fork, not a new actuation path.

### D8 (P3, notes) — Scheduler and schema fine print worth writing down

- **Status-before-priority inversion**: `get_active_root_task` sorts
  status (active>pending>awaiting_human) before goal priority, so a
  low-priority active root outranks a high-priority pending one.
  Defensible ("finish what you started") but currently undocumented; with
  the single-active invariant it IS the whole scheduler. Document it as a
  deliberate invariant, and let D1's deliberation-gated activation be the
  single place priority reasoning happens.
- **Edge relation overwrite**: `goal_edges`' PK is (from_goal, to_goal)
  with `INSERT OR REPLACE` — re-adding an existing pair as 'requires'
  silently overwrites 'contributes_to'. At most one relation per pair is
  probably right; the silent overwrite is not. Cheap fix when touched
  next: refuse relation *changes* without an explicit flag, or log the
  transition (kind-transitions discipline, one line).
- **`requires` is plumbed but unused semantics**: lineage treats
  contributes_to and requires identically; nothing schedules on
  'requires' (no dependency-ordering consumer). Either give it a consumer
  (D1's activation could refuse a goal whose 'requires' targets are not
  done) or note it as reserved — today it is a word with no machine
  meaning.

## 3. What already holds (credit where due)

- Closes are gated at BOTH tiers with matching honesty (done-gate +
  evidence; F1's project_complete gate), and refusals have an exit lane
  (post-mortem deliberations) rather than a retry loop.
- The kind machinery is the model citizen: one sanctioned writer, an
  append-only transition record, invariants at the actuator, a
  deliberation-only route for the system. D3/D4's recommendations mostly
  amount to "make other states as honest as `kind` is."
- Structural terminal drops are loud on both channels; needs_human can no
  longer be eaten. `add_goal_edge` already refuses self-loops AND cycles
  at the actuator (this review went looking for the cycle hole and found
  it closed).
- The damper family (re-strategize, flag-structural, reactivation
  cooldown, deliberation pace) consistently bounds flywheels without
  silencing their sensors.
- `switch_project` validates before mutating (F7), and `retire_task`
  shares the sensor's walk with a post-apply parity check — the
  "one view by construction" pattern D6 asks to extend.

## 4. Interlocks with the queue

- **#19** is D1 — this review supplies the bounds + actuation-site
  decision; the live §11 unpause watch supplies the pacing evidence.
- **#4c** is D5's judgment half; the #8 report's named chain is its first
  input. D5's edge gate is the go-forward half.
- **#8/#22** — D2's actuate-at-terminal fix is what makes the horizon
  deliberation's "same-cycle delivery" demand mechanical instead of
  prompt-hopeful.
- **#20/KIND_RECLASSIFICATION** — D4's re-sense and D3's exit lane copy
  its patterns (single writer, recorded transitions, deliberation-gated
  state changes).
- **#25** (working-tree-as-memory) and D6 share the reconciliation-sense
  shape: a boot/periodic pass that compares two stores that can drift.
- **#9 VITALS** — counters named here: `reactivation.capped_roots`,
  `dag.orphan_goals` (exists in goal_graph_audit), `dag.done_with_open_tasks`,
  `delib.concluded_undelivered`.

## 5. Next-incident prediction (if nothing ships)

Ranked by expected frequency × cost, same method as GROUNDING_AUDIT:

1. **Another starved terminal obligation** (D2) — the horizon deliberation
   (#22) concludes into a busy post-flip system and its report delivery
   waits days; Jason reads the DB again. Likely within weeks of the
   enforce boot.
2. **The idle lane goes dead post-flip** (D1) — the enforce rails stop
   fake-completions (good), leaving the lane with MORE unactuatable
   confident choices, all dropping loudly but dropping. The §11 manual
   unpause covers exactly one goal.
3. **A legacy 'satisfied' misroutes a structural cycle** (D4) — already
   observed once via the #8 report's path.
4. **A capped root accumulates** (D3) — three already existed in job
   627421's wake; each new one is permanent until hand-retired.

## 6. Recommended shipping order

1. **D2** — conclude-actuator delivery (small, offline-testable, protects
   #22 which is imminent). Ship before or with the enforce flip's
   follow-on work.
2. **D1** — `activate_project` after the post-flip idle-lane evidence
   arrives (the #19 sequencing, unchanged).
3. **D4(a)** retro sweep on the next deploy sheet; **D4(b)** + **D3** as
   one "graph states get sensors and exit lanes" session.
4. **D5** edge gate at warn, alongside the #4c backfill session.
5. **D6(a)/D7** instrument additions ride any nearby session; their (b)
   halves wait on live evidence.
6. **D8** items as touched-next cleanups, not sessions.
