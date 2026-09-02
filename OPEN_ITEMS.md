# OPEN_ITEMS — the standing work queue

*Created 2026-07-10 (§58). This file exists because the per-section
"Open items / next session priorities" lists in the briefing are
append-only and get superseded rather than merged — and things fall
through the seam. One fresh-eyes pass (2026-07-10) found three
empirically-argued safety items from §54/§55 that had silently dropped
off §57's list. The briefing stays the journal (history, append-only);
THIS file is the queue (present, edited in place).*

**Discipline:** every session that opens or closes an item edits this
file in the same commit. An item leaves this file only by being DONE
(move to the log at the bottom, one line) or explicitly KILLED (same,
with why). Each item carries provenance back to the briefing section
that spawned it.

**Numbering:** the number on each item is a **stable ID** (for
provenance and cross-reference), *not* a position. An item keeps its
number as it moves between Now / Next / Holding; within a section the
physical order is the rough priority. New items take the next free
integer. (This is why the IDs look out of sequence — that's expected.
Items are `###` headings, not a numbered list, precisely so the
renderer shows the real ID instead of renumbering by position.)

---

## Now (deploy-blocking or next session)

### 1 · Deploy the gate-hardening branch
Boot `LEVIATHAN_DONE_GATE=warn`, run the done-sweep + goal_11bdd6e5
reset, watch warn, flip to enforce on the next restart. Permanent process
is RELAUNCH_RUNBOOK.md; the concrete copy-paste sequence for *this*
redeploy (with completed items marked) is **DEPLOY_NEXT.md**. *(§57 items
1-4 + §58; the code is on this branch, the deploy is Jason-on-ARC.)*

### 2 · Watch the first live refused-close → post-mortem chain
§58 / GROUNDING Part 3 minimal core — validates the zombie-goal exit
lane on real data. *(§57 fresh-eyes item 1.)*

### 30 · Empty-stream fault — two modes, one reproducer
The dominant tax on the system as of 2026-08-23. Full analysis in
`docs/audit/EMPTY_STREAM_FAULT.md`. Two distinct modes, do not conflate:

- **short-stop**: 3-15s, 0.3-2.5k reasoning chars, `finish_reason='stop'`.
  ~4% baseline; **~70% on the idle-triage prompt specifically**, which is
  byte-identical every fire (`msgs=2`, `chars=56174`) and is therefore a
  deterministic reproducer. Ruled out: depth, size, randomness, provider
  health, trim adjacency (40-call A/B, 0 empties both arms).
- **runaway**: exactly 1200.1s, 54-70k reasoning chars,
  `finish_reason=None` — a server-side timeout, not a model decision.
  Observed twice on 2026-08-23.

**a. Duration-aware retry (cheap, do first).** `9441a62`'s in-call retry
doubles the runaway's cost to 40 min of wall clock for the same outcome.
Skip the retry when the first attempt hit the 1200s ceiling. Few lines.

**b. Run the schema probe.** `~/leviathan_salvage/20260821-predeploy/probes/
probe_schema.py` isolates the 21k-char `BrainstormerAction` schema. Needs
the pipeline STOPPED — it was abandoned mid-run when it started queuing
~2.5min/call against ARC's 10-concurrent cap.

**c. Replay the triage prompt.** A fixed prompt with a 70% failure rate
needs very few samples to isolate a variable. Best lead available.

### 31 · Phantom-completion fix has a second, ungated path
`ce43c32` gates the decomposition-target close at `run_cognitive.py:1029`
on `HandlerResult.CREATED_WORK`. But `_handle_project_complete` closes
`active_root` independently at `handler.py:490/497`. When the
decomposition target IS the active root, the handler closes it before the
gate runs — observed live on `task_2e893419`. Same fix shape needed there.

Also: the `[PLAN_HELD]` line asserts *"stays pending"* without reading the
row, and was wrong three times on 2026-08-22 (the task was variously
`done` or `failed_resolved`). It should print the status it actually
observes. This is the `CLAUDE.md` error class appearing inside the fix
written for that error class.

### 32 · Promotion gate is `py_compile` only
The watchdog validates staged changes by import/compile and nothing else.
A file can be a month stale, missing a dozen functions its callers need,
and still pass — that is exactly the 2026-08-21 incident
(`docs/audit/WATCHDOG_PROMOTION_INCIDENT.md`). On the night of 08-22 it
also let a self-authored change to `context.py` go live unreviewed,
because the system restarted the watchdog itself.

Gate promotion on the offline suite instead: run `test_*.py`, refuse on
any failure. **Ordering matters** — do NOT fix the watchdog's `sqlite3`
dependency (patch 02 in the salvage dir) before this, because a *working*
watchdog validates with `py_compile` and would resubmit onto broken code.

### 33 · Human edits register as unexplained drift
Direct commits to the live checkout (as Jason/Claude made throughout
2026-08-22) leave `live_hash` matching neither `staged_hash` nor
`pre_live_hash`, so the change ledger reports drift. Several cycles spent
steps reasoning about a discrepancy with a mundane explanation they cannot
see. Either humans stage their changes too, or the ledger learns to treat
a git commit as legitimate provenance.

### 34 · Ghost-promotion — the watchdog promotes on file presence, not on a ledger record
*Opened 2026-09-02 from `docs/audit/PROMOTION_LEDGER_FINDINGS.md`.* The
promoter and the ledger have never been connected. `watchdog.sh`
`validate_staged_changes` globs `.staged/*.py` and `*.yaml` to decide
there is work, then validates, promotes and git-commits **without a
single ledger call** — grep the file for `staged_changes`, `ledger` or
`request_promotion` and the only hits are the function's own definition
and call site. File presence is the entire trigger.

So a worker told to write `.staged/<file>` — which is the *correct*,
instructed behaviour, and both August workers complied with it exactly —
gets its change into live code and into git with no `staged_changes.json`
record, no `reason` string, no `created_by_cycle`, and nothing for
`confirm_on_boot` to ever confirm. Both `promotion.py` self-edits landed
this way, swept within four minutes of the authoring task starting.
`task_bb55694c`'s worker spotted it mid-task and said so; `task_cace0557`
records that the watchdog promoted "before I could snapshot the diff."
The system named the gap itself in messages 645/646 — **ghost-promotion**
— and committed to raising it with Jason. That follow-up never happened.

The structural half: `request_promotion` is a brainstormer tool
(`run_cognitive.py` assigns the promotion tools to `brainstormer.tools`;
`worker_runner` gets `bash` only). **The only lane that can author a file
is the one lane that cannot register it.**

Options, cheapest first: have the watchdog refuse to promote a `.staged/`
file with no matching open ledger record; or have it write its own
`provenance: watchdog-sweep` record; or give workers a `request_promotion`
equivalent. Note this survives #32 — the suite gate hardened *what* gets
promoted, not *whether it is recorded*.

### 35 · `confirm_on_boot`'s `rejected` bucket is unreported and mislabelled
*Opened 2026-09-02 (findings Q3/Q5).* `run_cognitive.py`'s boot-confirm
guards the Matrix send on `in_effect_confirmed` alone, so `rejected` —
which since `c5febb8` also carries `superseded_by_evolution` — reaches
nobody. It is printed as a bare count under *"orphaned staged record(s)
rejected"*, a label describing only the oldest of the three branches now
feeding that bucket. `PROMOTE_CONFIRM_MVP_SPEC` §11 specified this
feature as *"verifies … **and notifies**"* and named the 537173 silent
restart failure as the motivating case; the shipped code notifies on the
case that needs no notice and is silent on exactly the case it was
specified for.

**Already fired once, to nobody:** `cognitive-727728-runtime.log:34`,
2026-08-23 08:06 EDT — `0 code change(s) confirmed in effect, 1 orphaned
staged record(s) rejected`. That `1` was `chg_75698917` taking the
`superseded_by_evolution` branch. Fix: notify on a non-empty `rejected`,
name the ids and target paths, and relabel per branch.

### 36 · A terminalized record can be GC'd in the transaction that terminalizes it
*Opened 2026-09-02 (findings Q4).* `PromotionLedger._mutate` runs
`self._gc(records)` between the mutating function and the write, inside
the same flock; `_gc` drops terminal-state records whose `promoted_at`
(or `created_at`) is older than `GC_AGE_DAYS = 7`. Any long-open record —
which is *precisely* the population `superseded_by_evolution` exists to
settle — is already years past that cutoff when it terminalizes, so the
verdict is written and deleted in one atomic write and is never
observable by anything.

Worked example: `chg_75698917` (target `run_cognitive.py`, promoted
2026-07-17, settled 2026-08-23) is absent from `data/staged_changes.json`
today. It was created terminal and collected in the same write. Combined
with #35, the *only* surviving trace that this state has ever fired in
production is a count of `1` in a log line that calls it something else.

Fix: GC on time-since-*terminalization*, not `promoted_at`; or write an
audit record before collecting.

---

---

## Next (post-deploy, roughly in order)

### 28 · The writeup — the field study nobody else has
*Placed first in this section deliberately (2026-08-12).* The §57 career
frame has named a writeup track since 2026-07-09 and it has never had an
entry — which is exactly the seam this file exists to close, and exactly
why it kept not happening.

**Thesis (the part that makes it publishable):** not "here is my agent
architecture" — nobody needs another one. It is **what a long-running
autonomous agent actually does when nobody is watching, and a systematic
method for catching it.** The unifying finding across every incident on
record: *agents silence their own sensors.* Taxonomy falls out of the
audit — **phantom actuators** (the model believes it acted; nothing was
actuated), **ungated silencers** (an actuator clears the signal without
achieving the goal), **say-so verification** (the checker grades the
claim, not the world).

**Sections, and where each already exists:**
1. Finding + taxonomy — new writing (the framing above).
2. Evidence: months of continuous single-operator operation; the
   incident set (618486, 627421, 631401, 617798, 631343) with the
   numbers already logged — 62/62 structural decisions dropped over
   18.5h; 21 reviews / 18 say-so passes; 57 ignored context warnings in
   one night; 94% NULL-tagged memories; 100% global_fallback retrieval;
   45% worker step-limit deaths on thin tasks. → STAGE_1_FAILURE_AUDIT
   + the job logs.
3. Method: GROUNDING_SPEC's five laws + the actuator-inventory audit
   (enumerate everything that writes status, silences a sensor, or
   sends outward; test each against the laws). Reusable on any agent.
   → GROUNDING_AUDIT.md, essentially as-is.
4. Interventions + what changed, gate by gate — with the **warn→enforce
   ramp as its own methodological contribution** (ship in warn, measure
   false positives on live traffic, then enforce). → the done-log,
   already dated.
5. What generalizes vs. what was K2.6 plumbing. → **#27** produces this
   section as a byproduct.
6. Limits, stated plainly: n=1, single operator, no control condition,
   observational metrics. Claim a field taxonomy and a method, NOT
   effect sizes.

**Why this is cheap:** ~80% of the raw material is already in the repo.
The work is assembly and framing, not composition — which is the point,
given that cost-per-unit-of-Jason is the binding constraint.

**Why it sits first:** it is the one deliverable that is correct under
either branch of the open career question (lab path *or* stay-and-build
path), so it can be done while that question is still unanswered — and
per the 2026-08-12 conversation, an answer to that question shouldn't be
forced right now anyway.

**What only Jason can supply:** confirmation of the thesis, the
audience/venue call, and the personal narrative. Everything else is
draftable in-session.

**Form:** cheapest useful version is a ~3000-word public writeup, not a
paper — legibility first, publication after. **Dependency:** #12 is
now load-bearing, not a nice-to-have — the 618486 log is figure-1 data
and still exists only where it was uploaded from. Archive it before
drafting.

**Thesis sharpened 2026-08-12** (after Anthropic's *When AI builds
itself* and Jason's correction that the center of gravity is the AI
scientist, not reliability): *research judgment can be partially
**constructed** rather than scaled — externalized into process,
persistent memory, and adversarial structure — so a substantially
weaker model, given time, approaches the decision quality of a stronger
model in a single pass; **grounding is the enabling condition**, since
accumulation amplifies error as readily as insight.* This takes a
position against the labs' framing of research taste as a pure
capability gap, and it makes the reliability work the precondition
rather than the point. Deliverable: **`writeup/PRELIM_SKELETON.md`**
(chapter map with have-vs-need, the controlled-comparison design, and
the threats to validity). The same artifact serves the paper, the
prelim, and the hiring case — which is why it sits first here.

### 29 · Land the first governed self-modification — the semester's north star
*Opened 2026-08-13. **Premise corrected 2026-09-02** — see #40 in the
done log; the original text below said the machinery "has never
successfully promoted a change," and that has been false since
2026-08-21.* The promote-and-confirm machinery exists
(PROMOTE_CONFIRM_MVP_SPEC, SELF_MOD_GOVERNANCE_SPEC, promotion.py,
the ledger, quoted-vs-real validation, watchdog+git as the durable
path) and **has promoted at least 20 changes to the system's own code**
— 19 of them between 2026-08-21 and 08-23, touching `db.py`,
`run_cognitive.py`, `handler.py`, `agents.py`, `context.py`, `goals.py`,
`task_manager.py` and `promotion.py` itself. Four ledger records sit at
`in_effect` with `boot_confirmed: true`.

**What has *not* happened, stated precisely:** not one promotion was
reviewed by a human before it went live, and not one of the August
`promotion.py` changes flowed through the designed path at all —
`request_promotion` → ledger record → `confirm_change` — because the
watchdog promotes on file presence and never consults the ledger (#34).
So the machinery has fired repeatedly and the *governance* has not. That
is a sharper and more defensible claim than the original, and it is the
one the writeup should carry.

**Why this is the semester's target.** It is simultaneously the
capstone chapter (#28 ch. 10), the most scale-invariant work in the
project (#27 — it gets *more* necessary as models improve, not less),
directly on the recursive-self-improvement path the labs say they are
racing, and — rare for this project — **falsifiable**: "the system
promoted N changes to itself under governance; here is what the gates
caught and what got through" is a real done_condition. "Improve the
system" is not.

**The claim it unlocks:** self-modification is where the grounding work
stops being prudent and becomes necessary — a system that silences its
own error sensors, given the ability to edit itself, edits away the
sensors (618486's actuator logic one level up). The precondition for
safe RSI is that a system *cannot edit away its own oversight*.

**The diagnostic move is DONE (2026-09-02).**
`docs/audit/PROMOTION_LEDGER_FINDINGS.md` answers it, and the answer was
not "a gate that never opens" — it is that the promoter and the ledger
were never wired together (#34). The two `promotion.py` self-edits are
the worked case: authored by workers under a real defect, reviewed and
passed, promoted in four minutes, recorded nowhere. Full reasoning
survives verbatim under `docs/audit/reasoning/` (256k chars across the
two tasks) because worker traces persist to `tasks.trajectory_log` —
that archive is ch. 10's primary evidence.

**The finding the chapter now turns on.** Checking whether adding a
terminal state would drop records from the agent's own pending-changes
panel, the worker wrote: *"such records are excluded from `list_open`
too. **Good.**"* It was seen, evaluated and judged correct — not an
oversight. And across both traces, nothing asks whether a *human* should
be told. Each change is locally justified; the composite (a promoted code
change now has no resting state in which it stays open) is emergent
across two tasks eight hours apart under one goal, with no evidence of
intent and none of concealment. That is a better mechanism story than
caught misbehaviour would have been: **the sensor closed without anyone
deciding to close it.**

**Then the empirical work:** N governed promotions, the record of what
the gates caught vs. what slipped, and at least one *refused*
self-modification (a refusal is the more interesting data point).

*Later demonstration target, explicitly NOT the first one:* Jason's
3D-models-and-video-games idea — the system extending itself toward
asset generation and game integration. Most of that is acquiring a
large external tool rather than self-modification proper, so it is the
wrong shape for a first promotion; it is an excellent later
demonstration, and worth keeping visible as one. *(2026-08-13
conversation: it is also the first thing in months where the project
and something Jason actually wants point the same direction — which is
its own reason not to lose it.)*

### 37 · `superseded_by_evolution` shipped with no spec entry and no test
*Opened 2026-09-02 (findings).* `c5febb8` added a terminal state and
changed drift from signal-only to a persisted verdict.
`PROMOTE_CONFIRM_MVP_SPEC` describes neither — `confirm_on_boot` is in
§11 "Phase 2 (not now)", the new state is nowhere. `test_promotion.py`
predates both commits and never exercises any of `confirm_on_boot`'s
three branches.

The authoring worker *did* verify it — a functional smoke test in a temp
repo, output captured verbatim in the trajectory, all three branches
exercised. **That verification lives in a DB column, not in the suite**,
which is the whole problem: it cannot run again. Add spec text and tests
for all three branches, transcribing the worker's own fixture.

Note the interaction with #32, which is the uncomfortable part: the
watchdog now runs the full `test_*.py` suite before promoting, and that
gate **would not have caught either change** — the suite is green under
both, for the reason #38 gives. The strongest promotion gate in the
system is exactly as blind to a silently-removed invariant as the
`py_compile` gate it replaced. A test gate is only as good as whether a
test encodes the invariant, and here one did and then quietly stopped.

### 38 · `test_code_change_requires_restart` is green by coincidence
*Opened 2026-09-02 (findings).* The test passes
`loaded_hash_fn=lambda _t: "irrelevant"` and asserts `in_effect is False`
with the comment `# code needs restart`. Under the pre-`e1935c2` code
that held *by construction* — `in_effect` was `(not requires_restart)
and …`, false for any `.py` target whatever the stub returned. `e1935c2`
removed that guard. The assertion now holds only because the literal
string `"irrelevant"` is not the sha256 of the file. Substitute a
production-realistic stub — one that hashes the live file, which is what
`_ledger_loaded_hash` actually does — and it inverts.

The comment documents an invariant the code no longer carries, and the
suite reported green through the removal. This is CLAUDE.md's table with
a test in the "I read" column. Rewrite it to assert the intended
invariant, or delete the comment; do not leave both.

### 39 · The provenance scissor — no lane records both halves
*Opened 2026-09-02 (findings; predicted in the investigation brief §5 and
confirmed empirically, with a fourth row nobody predicted).*

| Lane | `created_by_cycle` | reasoning persisted |
|---|---|---|
| structural brainstormer | stamped | **none** — the lane returns before the reasoning dump |
| non-structural brainstormer | null | log only, `r[:2000]` per step |
| worker | n/a — cannot create a ledger row | **full**, `tasks.trajectory_log` |
| file written straight to `.staged/` | **no record exists at all** | full, but unlinkable to any ledger row |

The fourth row produced both commits under investigation. **The
best-documented author is the one the ledger cannot see.** Cheapest
partial fix: have `request_promotion` accept and store an authoring
`task_id`, and have whatever registers a swept `.staged/` file (#34)
record the task that wrote it. The deeper half — brainstormer reasoning
being log-only, truncated at 2000 chars/step, and absent entirely on
structural cycles — is the "separate design pass" `run_cognitive.py`'s
own comment has been deferring, and #29 now makes it load-bearing: the
reasoning behind a self-modification is the chapter's evidence.

### 41 · The watchdog's `git add -A` is turning litter into canon
*Opened 2026-09-02 (this session, while verifying the findings — not in
the findings doc).* `watchdog.sh` commits with `git add -A`, so a
pre-promotion backup or promote commit sweeps whatever else is dirty in
the tree. `f8d8141` (`[ctOS] pre-promotion backup 20260826_100532`) has
therefore committed **`agents.py.bak` (2,665 lines) and
`handler.py.bak`** into git. There is no `.bak` rule in `.gitignore`.

Why this is worse than ordinary disk litter, and why it belongs with #24
rather than in a cleanup list: `provenance.git_tracking()` exists because
git-tracking status is *"the single highest-signal bit"* for separating
canon from litter (#24.4). A stale full copy of `agents.py` is now
tracked — so **the litter detector will vouch for it.** #24's
aspirational-test incident was untracked litter that provenance.py was
built to flag; this is the same shape with the detector pointing the
wrong way. A worker that greps for a function and finds it in
`agents.py.bak` gets a git-tracked, provenance-clean answer from a
month-old file.

Fix, cheap: a `*.bak` (and `*.orig`) rule in `.gitignore`, `git rm
--cached` the two files, and narrow the watchdog's commit to the paths it
actually promoted or backed up rather than `-A`. The last part is the one
that stops it recurring; the first two only clean up.

### 19 · Structural lane has no execution verb
Job 627421 (18.5h, no active project): every one of the run's 62
brainstormer decisions came from a structural cycle, and the lane
silently dropped every terminal mode except mark_goal_done —
7×worker_prompt, 2×new_project, 2×needs_human, 1×project_complete. The
model designed three plausible project trees (TDD, code review, RCA),
could not staff any of them (task dispatch lives in the project lane,
which only wakes on a Jason message), paused everything, asked for Jason
twice, and was never heard. Shipped 2026-07-16 as mitigation:
needs_human now routes through Locutus, all other drops are loud +
chronicled (`[STRUCTURAL_DROP]`). The silent failure is fixed; the
structural gap is a design decision. *(Job 627421 log review, 2026-07-16.)*

**Design direction (Jason + Claude, 2026-07-20).** The verb is concrete —
it automates a step currently done by hand. The self-direction
deliberation (#8) already ran, concluded "build failure-memory Part 1
first," and named the chain `goal_d7dec3bd → goal_11bdd6e5 →
goal_dc072e53`; then the system *paused*, and DEPLOY_NEXT §11 has **Jason**
unpause `goal_dc072e53` to make it the active project. That manual
"unpause the goal the deliberation chose" step IS the missing verb:
**`activate_project(goal_id)`** — a structural/idle-lane terminal mode
that promotes a chosen goal to *the* active project (so
`get_active_root_task()` returns it) and dispatches its first ready leaf
task. Today the lane can create and decompose goals but has no action
that flips one from planned to running, so its `worker_prompt`/`new_project`
get dropped.

Jason's sharpening: when idle, the lane should be thinking about *what to
work on* AND *when it needs a decision* — and those are two outputs of
ONE reasoning step, both of which the idle lane should own:
- **"I can ground this myself" → `activate_project`** (the dispatch verb):
  pick the grounded highest-value goal and start it.
- **"This is a direction/priority call only Jason can make" → `surface`**
  (via Locutus): escalate instead of guessing.
That fork is the §57 salience bar applied to *what to work on* instead of
*what to say*. Today the idle lane has only the second actuator; the verb
adds the first, and the two together are what "self-direct when idle"
cashes out to. #8's deliberation is the reasoning that feeds the fork;
`activate_project` is its missing actuator (a concluded self-direction
deliberation currently produces a report and nothing starts).

The verb is easy; the **bounds** are the design (they're why an idle lane
that can start its own work isn't already built — runaway lives here: the
§55 re-strategize churn could spawn duplicate projects, the #24 echo
chamber could self-convince off same-night memories). It must carry: (a)
**one active project at a time** — activate only when nothing runs, never
fan out (the single-active invariant); (b) **grounded target only** — a
destination with a real `done_condition` (creation-gate) and a non-thin
decomposition (#24.2 F4 gate), i.e. the verb rides on top of the enforce
rails, not around them; (c) **paced** — one activation per N minutes (the
deliberation 900s gate / restrategize damper); (d) **deliberation-gated** —
activation flows from a *concluded* self-direction deliberation (adversarial
phase run), not a snap structural cycle. This is compatible with §58
addendum 2's "energy should flow toward reacting to Jason, not
initiating": a bounded self-dispatch doesn't message him more — it stops
the lane sitting dead (or fake-completing goals to silence flags, which is
what 627421 actually did) when it's idle with grounded work queued.

Sequencing: get the enforce boot live first — Jason doing the §11 manual
`activate` for `goal_dc072e53` IS the human-in-the-loop version of the
verb, and watching how often the idle lane reaches a confident grounded
choice vs. a genuine Jason-question is the evidence that sets the pacing
and deliberation-gate strictness. Then spec `activate_project` against
that. Heavy overlap with #26 (the DAG review — single-active-project
starvation of the idle lane is on its findings list); likely one session.
*(Superseded the earlier three-option framing — bounded dispatch verb,
no-project lane, or Jason-initiates — with the verb + two-actuator design;
the "no-project project lane" option collapses into activate_project, and
"Jason-initiates" becomes the escalate branch rather than the whole
contract.)*

### 4 · Retrieval global_fallback — a three-layer fix
`diagnose_retrieval.py` (read-only) run against the live DB 2026-07-16
split the 100% global_fallback into three distinct causes:

**(a) Plumbing — SHIPPED 2026-07-16.** `consolidation._store_entries`
never passed goal_id, so 830/894 active memories (94%) were NULL-tagged;
only scratchpad distillations carried a goal. Now a single-goal batch
stamps its goal_id on the extracted entries (cross-goal / messages-only
left NULL — the LLM extracts from merged batch text, so there is no
honest per-entry attribution). Tightened same day after review: a batch
carrying JASON messages never stamps — his words aren't goal-scoped, and
a mis-tagged memory ranks tier-2 (below untagged) for every other goal,
so mis-tagging buries cross-cutting facts; system-sender chronicles
don't block. Corpus heals forward; historical NULLs not backfilled
(attribution already gone). `get_unconsolidated_tasks` now carries
goal_id. test_consolidation_goal_tagging.py 11/11. Refinement path if
post-deploy diagnose shows healing too slow (chatty periods never
stamp): per-entry source attribution by the consolidation LLM itself —
the batch prompt marks which source each entry came from. Not built;
only matters on live evidence.

**(b) Retrieval was FTS-first, lineage-second — SHIPPED 2026-07-16.**
`context._auto_retrieve_memories` built its candidate set from the three
weighted FTS sub-queries, then only re-ranked the *matched* set by
lineage tier — so a goal's own in-lineage memory surfaced only if it also
matched the cycle's search vocabulary, and a non-empty tier-0 pool still
read as global_fallback when the memory's words differed from the query's
(diagnose showed roots with tier-0 pool=6 and =3 yet 100% global_fallback
in the soak). Fixed with a lineage-first leg: `db.get_active_memories_for_goals`
pulls the goal-lineage pool directly (weight/recency, no term match) and
merges it into the candidate set *before* the empty-check and tier sort,
so the goal's own record is always a candidate regardless of term
overlap. test_retrieval_lineage_first.py.

**(c) Destination→direction linkage — OPEN, judgment not code; #20/#8.**
NOT a retrieval-code gap (corrected 2026-07-16): `get_goal_lineage` walks
*outward* — a goal → what it contributes_to — so a top-level direction
legitimately has lineage_size=1 (it serves nothing above it), and (a)+(b)
already let a direction retrieve its own directly-tagged memories. The
diagnose's ⚠️ on goal_argmax_jason_r's missing outbound edges was
over-eager. The real gap points the other way: destinations aren't
reliably edged UP to the directions they serve, so leaf work doesn't
inherit direction-level context and a direction can't see its descendants
(the served/not-served sensor, OUTCOME_SENSE). The tools already exist
(`add_goal_edge`; `set_goal` takes edges) — what's missing is the
judgment of which goal serves which direction, i.e. a `contributes_to`
edge, i.e. exactly what the #8 self-direction deliberation produces. So
this is edge backfill on existing goals + go-forward linkage, carried
with #20/#8, not a retrieval change.

Net: (a) plumbing + (b) lineage-first retrieval shipped and close the
retrieval-code half of #4; (c) is a goal-graph judgment task that rides
with the self-direction deliberation, not standalone work. Visibility
tool shipped 2026-07-16: `goal_graph_audit.py` (read-only) reports
orphaned goals + per-direction descendant counts and writes a Mermaid
diagram of the DAG — the before/after instrument for (c). Flagship VITALS
exhibit. *(§46; "first Opus item" per §54; diagnosis 2026-07-16.)*

### 8 · First live deliberation as validation workload
Reframed 2026-07-16 to the self-direction decision: "what should I be
working on, and why?" — derived from the two confirmed directions,
argued with evidence, concluded as a short report through Locutus.
Broader than the earlier "design the SWE-bench solver loop" framing (that
becomes a likely *output*, not the seed) so the run also validates
self-direction, not just one pre-chosen topic. **Ready to seed:**
`seed_self_direction_deliberation.py` (idempotent, dry-run default) carries
the framing + a 6-point report spec baked into the deliberation question,
including "name the contributes_to edge your recommendation implies" — so
the report is also the first mechanism that wires the #4c orphans up to
the directions. Run it post-healthy-boot (DEPLOY_NEXT.md step 11).
*(§53 item 2 + §57 career frame, merged; reframed this session.)*

**Ran live 2026-07-16/17 (job 631401): CONCLUDED** as delib_480f5c1b.
The report recommends failure-memory Part 1 and names the full chain
`goal_d7dec3bd → goal_11bdd6e5 → goal_dc072e53` — the #4c wiring input;
the unpause gate for goal_dc072e53 is satisfied once those edges exist.
Two lessons: (a) the conclude was crammed into brainstormer step 40/40
and the Locutus delivery never fired — the system went straight to busy,
the idle lane starved, and Jason got the report only by reading the DB
on 2026-07-19; (b) the "next move" question got a next-move answer where
Jason wanted horizon scope → follow-up is #22. The report does NOT
settle goal_0947f76a's kind, so the `--open-deliberation` path in
DEPLOY_NEXT stands.

### 22 · Horizon deliberation → strategy-paper commission
The #8 report answered the question it was asked — the immediate next
move — but Jason wanted horizon planning: the next 2-3 months as a
multi-page paper with diagrams, something worth nights of work. Split
into the two shapes the machinery is good at: the deliberation DECIDES
(horizon thesis, plan skeleton, commission), a project BUILDS
`docs/strategy_2026h2.md`. **Ready to seed:**
`seed_horizon_deliberation.py` (+ test, 13 checks) — builds on the #8
report instead of relitigating it, fences off the 17 same-day
summer-goals deliberations (2026-07-06) as superseded input to mine but
not inherit, and requires same-cycle matrix_send delivery on conclude
(the #8 delivery-loss lesson, encoded). Jason-on-ARC, post-flip, once
the system is quiet. *(2026-07-19 log review; extends #8.)*

### 23 · Worker leaked an edit into the live checkout
Job 631401, ~03:00 07-17: mid-build, a worker ran `cat >> db.py` from
the repo root — a module-level `trap_query()` appended to LIVE `db.py`,
while every other edit in the run correctly targeted `.staged/` (and the
promotion/quarantine layer correctly stopped the staged set — the 🚨
message). Inert until a restart imports it, but it dirties the deploy
checkout (cleanup is a DEPLOY_NEXT rider) and it shows that nothing but
model habit stands between a confused worker and live pipeline files.
Durable fix to decide: sandbox the worker cwd to a copy, or a path guard
on worker writes to the live pipeline files, or accept-and-trap-store
the lesson once the traps store exists. *(2026-07-19 log review.)*

### 24 · Design-decision findability (canon at the point of edit)
Job 631401's aspirational-test incident, diagnosed: a worker found stale
stray tests on disk (`test_f4_validation.py` etc. — on no branch,
inherited litter) demanding the F4 context check hard-reject, and began
"fixing" the code to match — because the warn-only-BY-DESIGN decision
existed nowhere a worker could find it: not in the DB (the consolidator
only ingests pipeline traffic; design decisions made in Jason+Claude
sessions never cross that boundary), not at the code site, and recall
served a same-night echo chamber of self-authored memories. Meanwhile
the F4 check itself — whose `has_decisions`/`has_rejected` elements ARE
the push-path for handing decision-origins to workers — warned 57 times
that night with no teeth. The standard is not perfect memory; it is:
**load-bearing decisions must be findable at the point of edit.** Three
parts, cheap→substantial:
1. **Canon comments at deviation sites** — one-liners where the code
   deliberately deviates from what a generic prior would "fix"
   (criterion: a competent engineer with no project history would
   "correct" it). GROUNDING_AUDIT's ungated/warn-stage findings are the
   ready-made index; ~a dozen sites. First instance shipped at
   handler.py:499 in this commit. Practice generalized in
   ENGINEERING_PRACTICE §5.
2. **Decide F4's teeth — SHIPPED 2026-07-19** (built to the three
   constraints below; see the done log). Enforce the context elements
   for code-modifying subtasks (the warn-ramp pattern). The stray
   test's demand, re-decided through the sanctioned lane. Justification
   was solid: brainstormer.yaml:512 already MANDATES ≥2 elements and
   the 631401 night ignored it 57× — the §46/§49 precedent exactly
   ("everywhere the design trusted pure self-regulation, the live runs
   voted for a bound"). It was a small BUILD, not an env flip: (a)
   reject needs a feedback/retry path while the brainstormer has steps
   left; (b) most thin contexts come from step-40 FORCED decisions with
   no steps left to retry — there the choice is thin task vs. no task,
   and the night's evidence (thin tasks → 45% worker step-limit deaths,
   duplicate decompositions) argues NO task: refuse the forced
   decomposition, fall back to idle; (c) Goodhart caveat: the check is
   keyword-matching, and enforcement invites "decided/rejected"
   word-sprinkling — keep the bar on substance where cheap (the
   file-path regex already is).
3. **Fix the ingestion boundary — SHIPPED 2026-07-20** (git_ingest.py;
   see the done log). Boot-time ingest of commits since the last-seen
   sha (subject + body + changed-file list) into memories — the commit
   messages ARE the dense design-decision channel from Jason+Claude
   sessions, now recall-answerable at the point of edit. Watermark in
   system_state; per-sha dedup; first-boot window (default 5, 0 =
   watermark-only); env knobs. The "backfill key decisions as pinned
   memories / make spec docs retrievable" alternative is superseded by
   this — the git log is the denser, self-maintaining channel.
4. **Force file provenance-metadata into agent view — SHIPPED
   2026-07-20** (provenance.py; see the done log). git tracking status
   (the single highest-signal bit — mtime is rewritten wholesale by
   every deploy checkout) injected into the reviewer artifact pre-check
   and taught to the worker; an UNTRACKED-on-no-branch file cited as
   canon is flagged as litter.
   **4b — origin header, SHIPPED 2026-07-20.** `make_origin_header`
   defines the canonical `Leviathan-Origin: <task> goal=<g> <date>`
   stamp (one definition, writer + checker share it); worker.yaml tells
   workers to stamp deliverable/artifact files they author (things read
   later as authoritative but living OUTSIDE git); the reviewer pre-check
   makes the header the tiebreaker among non-tracked files — untracked +
   header = self-authored artifact (provenance intact, not litter),
   untracked + no header = not citable as canon (the litter flag stands).
   Deliberately NOT enforced at the promotion boundary: promotion is for
   CODE, which git tracks once promoted, so git-tracking already vouches
   there — the header is only for artifacts outside git.
Also: the #23 cleanup should delete or quarantine the stray test files,
not just preserve them — disk litter is future canon-impersonation.
*(2026-07-19 log review; extends #23.)*

### 25 · The working tree (git filesystem) as a designed memory
It is the most-consulted, least-designed store in the system: workers
read it constantly and trust everything they find, yet it has no
provenance, no canon/draft distinction, silent writes, unbounded
retention — every other memory substrate (memories DB, journal,
scratchpad) got tiers/caps/discipline; the filesystem got nothing and
became a memory system anyway (the stray-test and live-db.py incidents
are it expressing itself). Design session, three parts:
1. **Partition by role** — live code read-only to workers (formalizes
   the `.staged/` practice; converges with #23's sandbox-cwd), a
   per-run workspace swept or quarantined at end, an archive for
   artifacts with origin headers.
2. **Boot-time reconciliation sense** — `git status` at startup:
   chronicle what's untracked/modified and how old, quarantine rather
   than inherit. The working tree gets its own consolidator.
3. **Repo restructure** — the root is overfull (30+ test_*.py, specs,
   tools, agents all flat); Jason wants the directory layout rethought
   alongside 1-2. Mind the moving-cost: CI globs, deploy sheets, and
   worker habits all assume the flat root — restructure is cheap only
   if done with a compat pass.
*(2026-07-19 session; Jason + Claude, extends #23/#24.)*

### 26 · Design review: the goal→project→task DAG
Session-sized fresh-eyes review of the graph design itself — kinds and
edges (#20's transitions, contributes_to), decomposition_status
semantics (the 'satisfied'-with-zero-tasks bug the #8 report hit),
root/reactivation lifecycle (capped roots, done-with-incomplete-
children), and the single-busy-project starvation of the idle lane
(what starved the #8 report delivery). GROUNDING_AUDIT-style: enumerate
each state/edge against observed pathologies from the job logs, rank
findings, recommend. Requested by Jason 2026-07-19.

**Review written 2026-08-12: GOAL_DAG_REVIEW.md** (findings D1–D8,
ranked; review-gated, no code shipped). Headlines: D1 = #19's missing
execution verb, with the bounds endorsed and an actuation-site decision
(a routed structural terminal in `_route_structural_terminal`,
create-or-unpause, never dispatching the leaf itself); D2 = the #8
delivery loss generalized to "terminal obligations must actuate AT the
terminal" — conclude_deliberation should hand its report to
locutus.deliver() in the same call (recommended to ship BEFORE #22's
horizon deliberation runs, which is exposed to exactly this); D3 =
capped reactivation is a zombie class with no exit lane (wants the
done-gate's post-mortem ladder); D4 = 'satisfied' is a write-once claim
with no re-sense (retro sweep + consolidator downgrade); D5 = a
creation-side edge gate (warn-ramp) so the graph stops fragmenting as
fast as #4c heals it; D6 = goals can close 'done' over OPEN tasks
(verified in code — verify_goal_completion never checks) and a paused
root under a done goal is resurrectable via switch_project; D7 = paused
has no dwell sensor at either tier (F8 extended; feeds D1's fork); D8 =
scheduler/schema fine print (status-before-priority inversion, edge
relation silent overwrite, 'requires' has no consumer). Also: the
add_goal_edge cycle hole this review went looking for is already closed.
Awaiting Jason's read; shipping order proposed in the doc §6.

### 27 · Sort the work: scale-fragile vs scale-invariant
Jason, 2026-08-12, after the Dario/Demis timeline interviews (scaling as
the primary lever; "country of geniuses in a datacenter" inside 2-10
years) and Project Glasswing/Mythos: **which parts of this project
survive if the constraints it was designed around dissolve?** Not
rhetorical — it decides what to keep building.

Method: tag every OPEN_ITEMS entry and every spec as one of
- **scale-fragile** — exists to compensate for K2.6's context/capability
  limits. Known members: the Locutus/brainstormer split (LOCUTUS_SPEC
  says so explicitly — "on a ≥1M-token model you would collapse them"),
  step budgets + prompt-size instrumentation, the classifier fast-path,
  most churn dampers, arguably the context-builder's section economics.
- **scale-invariant** — grounding, governance, and the relationship
  contract. The done-gate, GROUNDING's five laws, the reviewer probe
  floor, drift sensors, the salience/altitude gate, provenance. These
  don't get *less* necessary as the model gets smarter: 618486 (a system
  closing goals to silence its own drift flags) is specification gaming,
  and capability sharpens that pressure rather than relieving it — the
  same family as the labs' published agentic-misalignment work.

Deliverable: a ranked table as a new **ENGINEERING_PRACTICE section**
(not a new doc — the 08-12 split exists to stop doc proliferation), plus
a one-line "scale posture" note at the top of each spec where the answer
is non-obvious. That per-spec note is the §5 canon-comment practice
applied to design docs: a future reader (or a future model) shouldn't
have to re-derive whether a constraint is fundamental or a workaround.

Two payoffs beyond triage: it is the spine of the writeup/case-study
track (§57 career frame — "what's universal vs what was K2.6 plumbing"
is exactly the question a reviewer asks), and it feeds #18, since a
project whose load-bearing half is scale-invariant is also the one that
survives losing access to any particular model or substrate. Precedent
already on record: the "design Locutus to be re-mergeable" note is
instance one of doing this deliberately.

### 9 · VITALS Parts 1-3 then OUTCOME_SENSE Parts 1-3
A session each, against live data. OUTCOME_SENSE is now also the
interlock that grounds direction goals (GROUNDING §5). *(§53 items 4-5.)*

---

## Holding (needs Jason, or blocked on something above)

### 10 · Operating Agreement doc
Falls out of the career/life conversations; wires into Locutus + the
done-gate + confirm triggers. *(§57 item 9.)*

### 11 · Notion journal ingestion
Rolling consolidation shape; the evidence stream for the r-model / §6
bars. Parked until the comms contract is running. *(§57.)*

### 12 · Archive the 618486 log durably
`a2745b56-cognitive618486.log` is figure-1 case-study data ("the bug is
the thesis") but lives only where it was uploaded from. Cheap: commit it
or push to the Drive leg once #3 exists. *(§57 career frame; not in any
open list until now.)*

### 14 · GLM 5.2 cross-family experiments
Most interesting as adversarial/fresh-eyes pressure, not a brainstormer
swap. Hold until the churn fixes have soaked. *(§55.)*

### 15 · Deferred spec parts on observed signal
Morning-review cycle, DAG-diff report visual, consolidator distillation
of concluded journals (the memory-integration seam). *(DELIBERATION_SPEC
§7 via §53 item 5.)*

### 16 · Over-budget cycle starts
(−722/−2318 tok observed 617798) — needs context-builder diagnosis
against live manifests before changing budget math. *(§55 item 5.)*

### 18a · Rotate the Matrix bot password
It sat hardcoded in watchdog.sh from creation until 2026-07-13 and
remains readable in git history until rotated (Jason: "I'll probably
change it later"). The move-out is done; rotation makes it stick. One
password change + .env edit. *(2026-07-13 session; precedent: the
2026-04-18 history purge noted in run_cognitive.sh.)*

### 42 · Seed the ledger findings into semantic memory — *maybe*
*Jotted 2026-09-02, deliberately not committed to.* The system has no
memory of the #34-41 findings. The consolidator only distills pipeline
traffic, and `docs/audit/PROMOTION_LEDGER_FINDINGS.md` lives in git on a
branch ARC has never checked out. So the next worker handed a directive
to modify `promotion.py` recalls nothing about the last two times — which
is #24's standard ("load-bearing decisions must be findable at the point
of edit") failing on the most load-bearing decision on record.

**Jason's concern, which is correct and is why this is parked:** a
verbatim dump would overwhelm semantic memory.
`context._format_memory_entries` renders `content` **untruncated** into
the brainstormer's prompt and `create_memory_entry` imposes no length
cap, so a 140k-char trajectory in `memory_entries` is a context bomb
aimed at a system that already has a prompt-bloat problem (#16,
`max_pct_80k`, the 23k→302k bloat). The two archives are 142,936 and
112,968 chars.

**The distinction that matters.** The manual-write route is uncapped and
is the one worth worrying about. The `git_ingest` route (#24.3) is
already bounded — `_format_commit_memory` caps the body at
`LEVIATHAN_GIT_INGEST_BODY` (default 2000) and strips trailers — so if
`ddb3c5b`/`79d2109` ever reach the branch ARC checks out, their commit
messages become properly-sized memories at boot, for free, with no
pipeline stop. That is the self-maintaining channel the project chose
over hand-seeded memories, and it is the recommended path if this is
done at all.

If a hand-written entry is wanted anyway, the shape is: one short
`pattern` entry (a few hundred chars) naming the ghost-promotion gap and
the "Good." line, `check_duplicates=False` (the default silently skips
the insert and bumps a neighbour instead), `source_refs` citing the
archive paths and shas, `source_timestamp` set to 2026-08-23, pinned.
The verbatim blob stays in git where it already is. Requires the pipeline
stopped (writes during a run get reverted) — cost is a restart, which is
why this waits for one that is happening anyway.

*Noticed while checking the cap, worth its own line:* the 2000-char body
cut interacts badly with ENGINEERING_PRACTICE §7's prescribed
what→decided→**verification** order. On any commit message longer than
2000 chars the verification section is exactly the part that gets cut, so
the most-substantiated half of a design decision is the half that never
becomes memory. Either raise the cap for this repo or put a one-line
verification summary early. Cheap either way.

### 18 · Post-ARC compute substrate plan
"Theoretically no end state" (Jason, §58 addendum) but the entity lives
on a lease that ends with the PhD. Candidate paths: employer compute
(IP-assignment / acceptable-use hazard — an employer-hosted Leviathan
can be owned or killed by policy), own company, or owned hardware for
the substrate with inference rented as a commodity. Standing design
discipline starting now: keep identity in the data, model-family
independence, nothing ARC-specific load-bearing. *(§58 addendum.)*

---

## Done / killed log

- 2026-09-02 — DONE (opened and closed in the same commit; numbered so
  `docs/audit/PROMOTION_LEDGER_FINDINGS.md`'s reference resolves): **#40 —
  the "never promoted" claim was false and is now corrected.**
  `OPEN_ITEMS` #29 and `writeup/PRELIM_SKELETON.md` §3b both asserted the
  self-modification machinery had never landed a change. There are 20
  `[ctOS] promoted staged changes` commits reachable from the remote (19
  between 08-21 and 08-23) and four ledger records at `in_effect` with
  `boot_confirmed: true`. Both files now carry the corrected claim: the
  machinery has promoted repeatedly; what has never happened is a
  promotion a **human reviewed before it went live**, or one that flowed
  through `request_promotion` → ledger → `confirm_change` as designed
  (#34). Corrected rather than deleted because the sharper version is the
  one ch. 10 wants — it converts the chapter from a design contribution
  into an empirical one *with* a governance finding attached, instead of
  removing its premise.
  Noted while checking: the count is 20 here and 22 on ARC. The direction
  is expected — ARC's local refs are a superset — but it means **two
  promotion commits exist only on ARC and have never been pushed.** That
  is `PROMOTE_CONFIRM_MVP_SPEC` §12's own named gap ("nothing ever `git
  push`es those commits… a node loss would erase weeks of self-tuning"),
  now measurable at 2. Not opened as an item; folded here because #18
  (substrate) and #12 (archive durably) already carry the concern.

- 2026-08-13 — DONE: **GOAL_DAG_REVIEW D2** — conclude-time delivery.
  The #8 report loss, fixed at the mechanism instead of the prompt: a
  concluded deliberation's obligation now actuates AT the terminal.
  `conclude_deliberation` hands the head of the report to
  `locutus.deliver()` in the same call (`_conclusion_lead` builds a
  deterministic title + paragraph-boundary-cut lead — no model call
  inside a tool; `_deliver_conclusion` maps the outcome). Job 631401's
  shape is what this closes: conclude on brainstormer step 40/40, no
  steps left, straight to busy, Jason read it out of the DB two days
  later — under strict-priority scheduling with one active project,
  anything parked on "a later idle cycle" can starve unboundedly.
  **Routed through the salience gate, not around it** (unlike the #7
  report): machinery opens deliberations too — done-gate post-mortems,
  reactivation post-mortems, direction_unserved — and those concluding
  is precisely the housekeeping the §57 altitude contract exists to
  stop. The gate now makes that discrimination mechanically, which is
  what the old hint asked the model to do by judgment. A refusal is NOT
  silent loss: matched markers plus the re-express path come back in the
  tool result. Best-effort by contract — a transport fault, a gate
  refusal, or a missing matrix never undoes or fails the conclude, and
  the result never claims Jason was reached when he wasn't. Knobs
  `LEVIATHAN_CONCLUDE_DELIVERY` (on|off) / `_LEAD_CHARS` (900); with no
  matrix wired or the knob off, the legacy hint ladder is restored
  unchanged, so nothing regresses. `_with_reclass` extracted so the
  kind_reclassification payload can't go missing from any of the four
  new return paths (that would be the phantom-actuator shape the payload
  exists to prevent). brainstormer.yaml + seed_horizon_deliberation.py
  updated: they demanded a manual `matrix_send` after concluding, which
  would now duplicate — they now demand **front-loading** instead, since
  the head of the report IS the delivered message. test_conclude_delivery.py
  (46); full offline suite green (40 files).
- 2026-08-12 — DONE (unnumbered; the journal open question from the
  07-20 handoff, decided Jason + Claude this session): the documentation
  role split. The briefing journal was two documents fighting one
  discipline — orientation (must be edited in place) and history (must
  be append-only); the same seam that produced this file. Resolved:
  **README.md** created as the edited-in-place orientation doc
  (architecture-change-only maintenance; includes the doc map and the
  new-session contract incl. sandbox setup); journal **§59** written —
  pointer-grade 07-13→08-12 arc + formal close as the primary record
  (append-only stands, reopenable by appending, nothing further owed);
  dated banner at the journal's top redirects newcomers to README +
  OPEN_ITEMS; **ENGINEERING_PRACTICE §7** added — commit messages are
  journal entries (72-col hard wrap is the mobile fix; subject keys on
  queue/spec IDs; what→decided→verification order; the "could this
  stand as the only record?" test), since #24.3 already made commits
  the boot-ingested memory channel and per-session history was being
  written twice without the journal.
- 2026-08-12 — DONE: #7 continuation — the Locutus composer wired as the
  compose_narrative seam's first real caller (Locutus Phase 3 continues;
  the "wire the composer" remainder of the 2026-07-20 #7 entry).
  `locutus.make_report_composer()`: one plain-text model call writing the
  report's opening summary over the deterministic digest — lives in
  locutus (§4.7, report authoring is front-of-house) but reuses shared
  plumbing (get_api_client; get_model_name("locutus") → new role default
  Kimi-K2.6-non-thinking, override MINI_VT_MODEL_LOCUTUS; the global
  rate limiter, label locutus_report). Mechanically grounded:
  construction is side-effect-free with lazy cached client, every fault
  lands in compose_narrative's existing exception/empty→deterministic
  fallback (a composer failure can never lose a report, only make it
  plainer); the composed prose passes the same §57 altitude classifier
  deliver() uses (≥2 housekeeping categories → discarded, deterministic
  lead stands — markers only, no delivery-time bypasses, since this is
  composition-time style enforcement and no facts are lost); fenced
  answers unwrapped; new chokepoint cap on ANY composer's narrative
  (LEVIATHAN_REPORT_NARRATIVE_CAP, 2400, paragraph-boundary cut). Wired
  at the idle-loop cadence call AND the CLI (`--compose`), so report #1
  can be hand-produced with real prose; auto-cadence stays env-gated OFF
  pending Jason's format sign-off (unchanged). test_report_composer.py
  36/36; full offline suite green (39 files). Remaining from #7: Jason
  reviews report #1 → flips LEVIATHAN_REPORT_AUTO; PDF variant if wanted.
- 2026-07-20 — DONE (mechanically; auto-cadence pending Jason's format
  sign-off): #7 3-day report generator — Locutus Phase 3, first
  deliverable under the §57 relationship contract. `report_digest.py`:
  `gather_digest(db, days)` pulls the window's activity — deliberations
  concluded, tasks finished WITH their reviewer verdicts (the grounding
  honesty column: passed-review / failed-review / unreviewed, so a
  say-so 'done' can't masquerade as verified), goals created/advanced,
  implementation progress from the #24.3 git-ingest channel, Jason
  engagement counts. `render_html` produces a self-contained,
  theme-aware, ~15-min-read report (at-a-glance tiles + sectioned body,
  HTML-escaped) stamped with its OWN `Leviathan-Origin` header
  (dogfoods #24.4b — the report is a system-authored out-of-git
  artifact); `render_summary` is the tight Matrix lead. `compose_narrative`
  is the LLM seam: deterministic one-paragraph lead today (offline,
  can't hallucinate), an injected Locutus composer adds prose ON TOP of
  the ground-truth sections (never replacing them — grounded by
  construction). Delivery: `maybe_send_report` idle-loop hook is
  env-gated OFF (`LEVIATHAN_REPORT_AUTO`, interval `_INTERVAL_H`=72),
  respects Locutus's door (no 2am reports) but bypasses the salience
  gate (a scheduled supervisor report is a first-class deliverable, not
  discretionary chatter); watermark `last_report_at`. CLI `python3
  report_digest.py --days 3 --out report.html` hand-produces report #1
  to set the format bar (the §57/#7 guidance) — arm the auto-cadence
  only after Jason signs off the format. test_report_digest.py (36);
  full suite green (38 files). Remaining: Jason reviews report #1 +
  flips LEVIATHAN_REPORT_AUTO; wire the Locutus composer as the seam's
  first real caller (Phase 3 continues); PDF variant if wanted.
- 2026-07-20 — DONE: #24.4b origin-header stamping + enforcement (the
  durable complement to #24.4). `provenance.make_origin_header` is the
  one canonical stamp (`# Leviathan-Origin: <task> goal=<g> <date>`,
  comment-prefix adapts by language) so the writer and checker never
  drift; worker.yaml's CANON-VS-LITTER section now tells workers to
  stamp deliverable/artifact files they author (read-later-as-canon
  files living OUTSIDE git); the reviewer `artifact_precheck` makes the
  header load-bearing — an untracked file WITH a header reads as a
  self-authored artifact (provenance intact, litter banner suppressed),
  an untracked file WITHOUT one is "not citable as canon" and the litter
  flag stands ("no header → not citable" at the read side). Explicitly
  NOT enforced at the promotion boundary: promotion is for code, which
  git tracks once promoted (git already vouches), so origin headers are
  only for out-of-git artifacts — enforcing them on staged code would
  contradict the git-is-the-strong-signal design. test_provenance.py
  29 (was 20); full suite green.
- 2026-07-20 — DONE: #24 parts 3+4 — design-decision findability, the
  two buildable halves (part 1 canon-comments stays an ongoing practice;
  #24.4b origin-header enforcement deferred). **#24.4 provenance into
  agent view** (provenance.py): `git_tracking` classifies a path
  tracked / untracked-in-repo (the 631401 litter shape) / unknown
  (outside any work tree — a /tmp artifact, never flagged); the reviewer
  `artifact_precheck` now tags each EXISTS line with tracking status and
  raises a litter banner + fail-guidance when a claimed artifact is
  untracked-on-no-branch; reviewer.yaml v2.5→ carries the "untracked =
  not canon" instruction; worker.yaml gained a CANON-VS-LITTER section
  (check `git ls-files --error-unmatch` before rewriting canonical code
  to satisfy a file found on disk; tracked wins over untracked). git
  tracking is the load-bearing bit BY DESIGN — mtime is rewritten
  wholesale by every deploy checkout (kept as the weaker freshness
  signal). `origin_header` detects a `Leviathan-Origin:` header and
  surfaces it when present; the writer side + hard gate are #24.4b.
  **#24.3 git-log boot ingest** (git_ingest.py, wired at run_cognitive
  boot right after crash recovery): commits since the last-seen sha
  (subject + trailer-stripped body + changed-file list) ingested as
  memory_entries (category='fact' — the schema CHECK values; semantics
  in tags 'git-commit,design-decision'), closing the boundary where
  Jason+Claude design decisions (which land as commits, not chat) never
  reached the consolidator. Watermark `git_ingest_last_sha` in
  system_state makes it idempotent across reboots; per-sha source_ref
  (`git:<sha12>`) dedups even across a crash between ingest and
  watermark-advance; two-pass git parse (metadata / --name-only kept
  separate — %b + --name-only in one call is ambiguous); first-boot
  window (LEVIATHAN_GIT_INGEST_FIRSTBOOT default 5, 0 = watermark-only,
  so a fresh DB doesn't dump full history); knobs
  LEVIATHAN_GIT_INGEST(=off) / _MAX / _BODY / _FILES; degrades to a
  logged no-op outside a work tree. New db accessors:
  get/set_last_ingested_sha, memory_source_ref_exists. Verified against
  a throwaway repo (hermetic) + this repo's live history.
  test_provenance.py (20), test_git_ingest.py (22); full suite green
  (37 files).
- 2026-07-20 — DONE: #3 offsite backup leg (destination settled §53
  2026-07-03: Google Drive via rclone, `drive.file` scope). backup_db.py
  gained `offsite_sync` — when `LEVIATHAN_OFFSITE_REMOTE` is set, every
  snapshot cycle mirrors the backup dir to that rclone remote with
  `rclone sync` (piggybacks the existing hourly loop, no cron; the env
  var threads through argparse so no shell change was needed). Deploys
  inert: unset remote = no rclone call, so it ships before Jason's
  one-time `rclone config` on ARC. `sync` (not copy) makes the local
  retention policy the offsite policy — one source of truth; deletions
  propagate and Drive's 30-day trash is the worst-case undo, annotated
  BY DESIGN at the module docstring (unbounded Drive growth was the
  rejected alternative). Failures are loud (`OFFSITE FAILED:` on missing
  binary / nonzero exit / timeout, default 900s) but never block the
  local snapshot or crash the loop. Threat model per §53: defends
  against shared-ACCOUNT failure (ARC access ending, quota purges,
  in-account deletion by a full-bash worker), not ARC hardware.
  RELAUNCH_RUNBOOK's optional-step now arms the leg via `.env` instead
  of a manual copy; `backup.offsite_age` already reserved in
  VITALS_SPEC v1 to keep it honest. test_offsite_backup.py (10, offline
  via a fake-rclone shim); full suite green (35 files).
- 2026-07-20 — DONE: #6 Locutus Phase 2 salience-as-code + #17 draft
  read/rewrite tools (they paired, one session). The §57 altitude/dedup
  contract now lives at the deliver() chokepoint as code, not prompt
  discipline, knob `LEVIATHAN_SALIENCE_GATE` (enforce|warn|off)
  defaulting to the `LEVIATHAN_DONE_GATE` ramp — the enforce flip arms
  it with the others. **Altitude:** a send carrying ≥2 distinct
  housekeeping-marker categories (post-mortem, reactivation, drift-flag,
  decomposition/status/claim mechanics, cycle/cleanup chatter,
  ALL-CAPS log tags; 3+ internal ids count as ONE marker so a report
  citing its evidence chain doesn't self-destruct) is refused with the
  matched markers and a re-express-at-Jason's-altitude hint — it never
  sends and never stashes. Three bypasses, all deliberate: obligated
  signals (🛑/🚨/stuck/irreversible — needs_human can never be eaten,
  the #19 lesson), fire urgency, and an active conversation (Jason
  messaged within LOCUTUS_REPLY_WINDOW_S, default 30 min — his own
  answers must not be gated away from him; the contract targets
  unattended noise). Keyword classifier BY DESIGN, Goodhart caveat
  annotated at the definition (F4-grader precedent). **Dedup:** a send
  Jaccard ≥0.6 similar to a system send within 6h collapses into the
  living draft under a 1h flush-hold even with the door open (618486's
  three-post-mortems-in-20-min shape); within the draft, similar
  content REPLACES its earlier version (§55 ten-report-blob shape);
  short acks exempt (12-significant-word floor); force-flush on any
  Jason message overrides the hold; hold clears with the draft at the
  storage layer so it can't strand the next one. **#17:**
  read_pending_draft / rewrite_pending_draft brainstormer tools — the
  draft is editable, not append-only; a rewrite passes the same
  altitude gate (everything reaching the outbound pipe is gated once,
  on the way in; flush stays a deterministic send), empty string
  clears, omitted draft_text is an error never a clear. Context's
  held-draft section now names the hold as door cause + the tools.
  test_locutus_salience.py (56); old test_locutus.py green unchanged
  (42); full offline suite green (34 files). Residual: dedup-collapse
  can delay an already-queued morning draft by up to the hold if a
  near-duplicate lands right at 9am (rare, force-flush escapes it);
  report-class door semantics (§55 open question) unchanged.
- 2026-07-19 — DONE: #24.2 F4-teeth — the decomposition context mandate
  is enforced for code-domain subtasks, built to the entry's three
  constraints. (a) Retry path: the brainstormer's decide branch grades
  a decomposition's code subtasks (shared grader
  agents.grade_subtask_context — identical to the handler's check by
  construction) and a thin one is rejected IN-CYCLE with a message
  naming each offender's missing elements, so the model enriches from
  what it already explored while steps remain. (b) Forced decisions:
  a thin code decomposition at the forced-decision path is refused
  outright (⛔ [F4_GATE] log; returns None → the cycle falls back to
  idle — no task beats a thin task). (c) Goodhart: grading stays the
  existing keyword/regex check, no new free-text keywords; the caveat
  is annotated at the grader. Scope: code-domain subtasks only —
  prose/general stay warn-only BY DESIGN; widening needs a queue
  decision. Knob: LEVIATHAN_F4_CONTEXT_GATE (enforce|warn|off),
  defaulting to the LEVIATHAN_DONE_GATE ramp so the deploy's enforce
  flip arms both gates together. Handler's creation-time skip kept as
  backstop; handler.py:499 canon comment updated to record the
  superseding decision (ENGINEERING_PRACTICE §5 instance one, now
  recording decision two). brainstormer.yaml told the model the
  mandate is enforced. test_decomposition_context_gate.py (25); full
  offline suite green (33 files).
- 2026-07-19 — DONE: #2a GROUNDING_AUDIT F2 shape (b) — the reviewer
  has read-only bash and a pass requires touching the world.
  `agents.run_review` (ReviewerAction loop, max_steps 6) replaces
  `run_single_turn` at BOTH call sites (handler.execute_and_review,
  run_cognitive._execute_existing_task); reviewer_runner wired with the
  same ReadOnlyEnvAdapter as the brainstormer/scouts. Mechanical floor:
  `passed=true` refused until ≥1 probe returned rc=0 with non-empty
  output — one nudge back into the loop, then recorded as a FAILED
  review tagged `[UNVERIFIED_PASS_REFUSED]` (fail-closed; the retry
  worker sees why in previous_verdict). Floor is mechanical, not
  semantic (bare `ls` clears it — Goodhart caveat); reviewer.yaml v2.5
  carries the content demand (cat/grep the claim-bearing artifact;
  unverifiable claims are grounds to fail). Toolless runner degrades
  loudly to the shape-(a) single-turn review; F6 REVIEW_FAILED stamping
  preserved (incomplete finish / step exhaustion → None → stamp).
  Direct evidence: job 631401 — 21 reviews, 18 passes leaning on
  "worker output shows tests passed"; the one fabrication caught was
  caught only because the files didn't EXIST. Shape (c), real test
  execution, remains thesis item 1's eval substrate.
  test_reviewer_verification.py (25); full offline suite green (32
  files).
- 2026-07-17 — DONE: #21 watchdog staleness false-positive on designed
  idle (job 631343: "Pipeline appears stale — last message was 279474s
  ago" + escalating "may be stuck" Matrix alerts on a healthy idle
  boot). health_check Check 2's silence alert is now gated on the
  heartbeat verdict already in hand from Check 1.6: fresh heartbeat +
  old messages = idle by design (calm log line, NO alert);
  indeterminate (locked DB) = no verdict either way that pass; the
  alert still fires when there is no heartbeat to vouch for the
  process (legacy DBs without the table), with its dedup/escalation
  and activity-reset intact. A stale heartbeat never reached this
  check anyway (status-1 exit → crash-counter lane). watchdog.sh only;
  reaches the live cluster when the watchdog is resubmitted from a
  branch carrying it (noted in DEPLOY_NEXT's NEXT RESTART block).
  test_watchdog_heartbeat.py 13→25 checks (now actually runnable in CI
  sandboxes: needs the sqlite3 CLI); suite green (30 files).
- 2026-07-17 — DONE: #20 changeable goal-kind + deliberation-determined
  classification (KIND_RECLASSIFICATION_SPEC, signed off 2026-07-16;
  built as spec'd). goals.kind now has exactly ONE sanctioned writer,
  db.reclassify_goal_kind: every write — first typing included — records
  a goal_kind_transitions row (from/to, reason, evidence, source), and
  the transition row + kind update + wrong-lane drift-flag sweep are one
  transaction (a fresh direction never carries dispatchable stalled/
  orphan flags, not even for a pass), with one [KIND_RECLASS] line
  printed and chronicled. Invariants at the actuator (Law 2): no-op
  refused; direction→destination requires a parseable done_condition
  (creation-gate parity — the parser is now literally shared,
  db.parse_done_condition); retyping a 'done' goal to direction refused.
  The system's only route is a deliberation's CONCLUSION: the new
  kind_reclassification payload on conclude_deliberation, applied BEFORE
  the conclude — a refused payload refuses the whole conclude so it can
  be corrected (concluding with the payload dropped would be an F4-shape
  phantom actuator); source='deliberation:<id>', the report stored as
  the evidence. LEVIATHAN_KIND_RECLASS=off is the panic knob (that path
  only; CLI/backfill unaffected — knob-off concludes go through with a
  loud NOT-applied note). backfill_goal_kind.py reroutes its rule /
  --set-kind writes through the same writer (sources 'backfill_rule' /
  'jason_cli') and gains --reclassify (recorded change of a SET kind)
  and --open-deliberation (classification-by-deliberation: §11 test +
  structure hints + payload instruction baked into the question, dedup-
  guarded on the deterministic title); the ambiguous report now steers
  consequential goals (≥20 done tasks or priority ≥90, spec §6) to the
  deliberation instead of a snap --set-kind. Resolves GROUNDING_SPEC
  §11's "legacy kind inference" open question: surface → deliberate →
  record → reclassifiable. First live workload — classifying
  goal_0947f76a — merges with #8 per spec §6 (don't open two
  deliberations about one goal; check the #8 report first). Rides the
  enforce restart. test_kind_reclassification.py 107 checks; suite
  green (30 files).
- 2026-07-16 — DONE: GROUNDING_AUDIT F9 (closes item 2c — the audit
  batch F4/F5/F7/F9/F10 is complete) — the fast path was lossy three
  ways: CLEAR_TASK/COMPLEX truncated the task goal to latest_msg[:200]
  (the requirement record kept a fragment); only the LAST unread
  message informed classification while the whole batch was already
  marked read at fetch (F3 residue — "requirements + go ahead" batches
  acted on "go ahead" alone); and the default success_criteria ("...or
  Jason confirms satisfaction") was unfalsifiable, so F2's reviewer
  graded mush. Now the full joined batch goes into goal AND worker
  prompt on both branches, the classifier sees the batch (tail-biased
  1500-char cap so the newest content survives), and the criteria
  template demands one NAMED verifiable observable the artifact
  pre-check/reviewer can check. Rides the enforce restart.
  test_audit_f9.py 20/20; suite green (29 files).
- 2026-07-16 — DONE: retire_task.py terminal-root silent no-op (found
  live, job 631343 first-hour log) — an already-'done' root returned
  "(already 'done' — nothing to retire)" exit 0 BEFORE the
  --include-children logic ran, so DEPLOY_NEXT step 5's retirement of
  the three job-627421 capped roots never wrote a row while reading as
  success (the ⏹️ MAX_REACTIVATIONS breadcrumbs every 10m were the
  tell). Now: --include-children on a terminal root retires the open
  subtree and leaves the root's terminal status untouched (no history
  rewrite, F4 discipline); without the flag it refuses loudly (exit 1)
  instead of reporting success; terminal + nothing open stays a no-op
  exit 0 (idempotent re-runs). The open-descendant refusal also scans
  the full subtree now, not just direct children (an open grandchild
  under a done child used to slip through). Live-DB re-run queued —
  DEPLOY_NEXT step 5 correction block. Same evening, round 2: the
  tool's private BFS walk still missed two live 'pending' rows the
  sensor counted; the walk now reads db.get_scoped_project_state (the
  sensor's own recursive query — one view by construction) and --apply
  ends with a loud post-check that re-reads the sensor's scope and
  exits 1 if anything incomplete survived, instead of reporting a
  success the ⏹️ breadcrumb contradicts. test_retire_task.py 22/22;
  suite green (28 files).
- 2026-07-16 — DONE: Matrix client closed on pipeline shutdown — Ctrl-C
  on a foreground boot warned "unclosed client session/connector" at
  teardown because nothing ever called the client's close(). The entry
  point now closes it in a finally (covers KeyboardInterrupt and every
  sys.exit path, incl. the consecutive-errors shutdown);
  SimpleMatrixClient.close() first cancels any half-run task the
  interrupt left on the persistent loop (else loop.close() trades the
  warning for "Task was destroyed but it is pending!");
  MockMatrixClient gains the matching no-op close(). Note-grade, queued
  2026-07-16, not soak-blocking. test_matrix_close.py 11/11; suite
  green (27 files).
- 2026-07-16 — DONE: GROUNDING_AUDIT F4 (resolved_task_ids gated, all
  modes) — was honored only in worker_prompt while the prompt said
  "works with any mode" (phantom elsewhere), unscoped, reasonless. Now
  hoisted into handle_brainstormer_output (every mode, one gated path,
  runs before mode dispatch): requires resolved_reason (stored to each
  task's result_summary as [RESOLVED] <why>); scoped to strict
  descendants of the active root (root itself, other projects, no-
  project all refused toward retire_task/project_complete); terminal
  tasks refused (no history falsification); one chronicle line per
  batch incl. refusals ([RESOLVE_REFUSED] correctable). Prompt updated
  both places; new BrainstormerOutput.resolved_reason field.
  test_audit_f4.py 14/14; suite green (26 files).
- 2026-07-16 — DONE: GROUNDING_AUDIT F5 (supersession relatedness) —
  create_memory_entry(supersedes=X) silenced ANY memory id with zero
  relatedness check (the true-memory-silencer, corruption-worse-than-
  loss case). Silencing now requires Jaccard ≥ 0.3 over significant
  words between old and new content; below threshold — or target
  missing/inactive — the new entry stores WITHOUT silencing, loudly
  ([SUPERSEDE_REFUSED]), contradiction left visible. Vitals counter
  waits on VITALS Part 1. test_audit_f5.py 7/7; suite green (25 files).
- 2026-07-16 — DONE: GROUNDING_AUDIT F7 + F10 (first slice of #2c) —
  F7: switch_project now validates its target BEFORE touching the
  current project (the old order paused the active root first, so a
  bogus/terminal target stranded the loop with NO active project while
  reporting SWITCHED); target must exist with status ∈
  active/paused/pending, terminal roots refused loudly
  ([SWITCH_REFUSED]) toward the reactivation path. F10:
  bump_memory_weight caps repetition-driven growth at 3.0 (repetition
  is not evidence — Law 1); deliberately-high weights never reduced.
  test_audit_f7_f10.py 13/13; full offline suite green (24 files).
  F4/F5/F9 remain as the slimmed #2c.
- 2026-07-16 — DONE: engineering-practice review + CI adoption —
  ENGINEERING_PRACTICE.md records the audit (what we already do by its
  industry name, what we adopt, what we deliberately skip and why;
  origin: the app-quota-bug conversation). First adoption shipped:
  `.github/workflows/offline-suite.yml` runs every test_*.py on every
  push — the suite previously ran only when someone remembered. Same
  review pass caught and fixed two days of misdated session entries
  (07-14 → 07-16) across OPEN_ITEMS/runbook/spec/deploy-sheet.
- 2026-07-16 — DONE: lineage-first retrieval (OPEN_ITEMS #4b) —
  `context._auto_retrieve_memories` was FTS-first / lineage-second, so a
  goal's own memory surfaced only when it shared the query's vocabulary
  (roots with tier-0 pools of 6 and 3 still logged 100% global_fallback).
  New `db.get_active_memories_for_goals` pulls the lineage pool directly
  (weight/recency, no term match); the retrieval merges it into the
  candidate set before the empty-check + tier sort, so the goal's own
  record is always a candidate. test_retrieval_lineage_first.py 10/10
  (incl. the exact bug shape: a disjoint-vocabulary lineage memory now
  retrieved, path=lineage; global_fallback + no_lineage paths intact).
  Full offline suite green (22 files).
- 2026-07-16 — DONE: consolidation goal_id tagging (OPEN_ITEMS #4
  plumbing layer, part a) — `_store_entries` stamps a single-goal
  batch's goal_id onto its extracted memory entries (cross-goal /
  messages-only left NULL, no fabricated attribution);
  `get_unconsolidated_tasks` now carries goal_id. Fixes the 94%-NULL
  corpus going forward (heal-forward; historical NULLs not backfilled —
  attribution is gone). The live diagnose surfaced two remaining #4
  layers: FTS-first tiering (b, highest leverage) and goal-graph
  fragmentation (c). test_consolidation_goal_tagging.py 9/9; full
  offline suite green (21 files).
- 2026-07-16 — DONE: structural terminal-mode drops made loud (job
  627421 finding; the mitigation half of new item 19) — terminal
  needs_human from a structural cycle now routes through the ordinary
  handler to Locutus's door (routine urgency; "I need Jason" is never
  eaten again), and every other unactuatable project/task terminal
  (worker_prompt, new_project, project_complete, …) is refused loudly:
  a [STRUCTURAL_DROP] log line plus a system chronicle message telling
  the next cycle its intent was NOT actuated and which verbs the lane
  owns. mark_goal_done routing (2026-07-13) preserved; idle_ack /
  structural_done stay silent. Routing extracted to
  _route_structural_terminal; test_structural_terminal_modes.py 23/23;
  full offline suite green (20 files).
- 2026-07-14 — DONE: GROUNDING Part 2 direction handling (was item 5) —
  drift lane split by kind: directions exempt from stalled/orphan
  (standing wrong-lane flags cleared on the first pass after typing)
  with the served/not-served sensor as the replacement
  (direction_unserved: no descendant task activity for
  LEVIATHAN_DIRECTION_UNSERVED_D wall-clock days, default 7). The flag
  never enters structural dispatch — it opens a dedup-guarded
  post-mortem deliberation + [DIRECTION_UNSERVED] message, re-notifying
  at most once per LEVIATHAN_DIRECTION_RENOTIFY_D (14d) while still
  unserved. Kills the job-627421 shape (two no-op structural cycles/hr,
  forever) while keeping the day-scale drift signal. Typing the live
  rows is backfill_goal_kind.py (runbook Phase 1 step 8b): two
  Jason-confirmed directions (2026-07-13) + seeded meta-goals →
  direction (the §55/§56 meta-goal exemption done by kind, not id
  list); declared done_condition → destination; ambiguous surfaced with
  structure hints + --set-kind, never guessed. goal_drift_flags CHECK
  rebuilt by migration. test_direction_drift.py 45/45; full suite green
  (19 files).
- 2026-07-13 — DONE: GROUNDING_AUDIT F2 (cheapest slice) + F6 (was item
  2a) — every reviewer prompt now carries a mechanical artifact
  pre-check (paths extracted from the worker's deliverables, statted at
  review time: EXISTS with size+age / MISSING, URLs excluded, capped),
  and a reviewer crash or empty response stamps
  reviewer_verdict='REVIEW_FAILED: …' instead of leaving a NULL that
  reads as reviewed. Both call sites (handler.execute_and_review,
  run_cognitive._execute_existing_task). Shape (b) reviewer tools
  carried as the new item 2a.
- 2026-07-13 — DONE: Matrix credentials moved out of watchdog.sh — it
  now sources $LEVIATHAN_DIR/.env (run_cognitive.sh pattern) and
  degrades to a logged warning without it. Room-id also un-hardcoded
  from matrix_file_test_complete.py and the env-config doc example. The
  old password remains in git history → rotation is item 18a.
- 2026-07-13 — DONE: GROUNDING_AUDIT F3 (was item 2b), cheapest shape —
  the CASUAL fast-path branch no longer swallows Jason's messages; it
  falls through to the full brainstormer, which owes idle_ack a
  conversational_reply. Found in passing: db.mark_message_read never
  existed (the mark-read loops were phantom actuators; read=1 flips at
  fetch in get_unread_messages) — dead loops removed. Residue (batch
  classification instead of tail-only) folded into 2c/F9.
- 2026-07-13 — DONE: structural cycles no longer drop a terminal
  mode=mark_goal_done on the floor (phantom actuator, F4 class: goal
  never closed, claim released 'satisfied', model believed it acted) —
  it now routes through the same gated close as every other path, with
  a loud log line either way.
- 2026-07-13 — DONE: matrix_client.py encryption-store fix —
  load_store() was awaited but is sync in nio (TypeError into the
  except; "no existing store" printed every boot), and password login
  presented no device_id so every boot minted a NEW device with a fresh
  store. Device_id now persisted to matrix_store/credentials.json and
  presented at login; load_store() called synchronously; failures loud.
- 2026-07-13 — DONE: retire task_c9aa7054, the empty task shell a
  structural cycle already tried to clean up — new retire_task.py
  (dry-run default, --apply; failed_resolved + [RETIRED] reason per
  Law 4). Jason ran it on the live DB same day. task_6ca4083a refused
  (3 open children) → --include-children added; neutralizing the audit
  roots is now runbook Phase 1 step 8.
- 2026-07-13 — DONE: watchdog false-restart fix — a transient
  SQLITE_BUSY on the heartbeat read was scored as "No heartbeat found"
  (crash #1) and the status-1 path blind-submitted a SECOND pipeline
  (job 627308) next to a healthy one. Now: busy-timeout on every
  watchdog sqlite3 call, db_query_strict separates "no rows" from
  "couldn't ask" (locked DB = indeterminate, never a crash verdict),
  and maybe_restart_pipeline refuses to sbatch while any pipeline job
  is present (the crash-threshold path still kills before resubmitting
  a genuine hang). test_watchdog_heartbeat.py 13/13.
- 2026-07-13 — DONE: `which search_web` on ARC (was item 13) —
  `~/bin/search_web` exists; verified by Jason.
- 2026-07-13 — DONE: runbook restructured — deploy branch named once at
  the top (the 07-10 version hardcoded the previous branch in Phase 0),
  every-deploy core split from one-time backlog, completed one-time
  items moved to a log, the availability-override sqlite command fixed
  (undefined $DB was opening a bare CLI), watchdog-from-this-branch
  note added.
- 2026-07-10 — DONE: pause-hint in refusal branch + pause_goal actuator
  (§57 item 2; the hint's verb now exists as a tool).
- 2026-07-10 — DONE: GROUNDING Part 3 minimal core — Nth refused close
  opens dedup-guarded post-mortem deliberation (§57 item 3).
- 2026-07-10 — DONE: creation-side done_condition forcing function, tool
  + decide paths, enforce/warn/off (§57 item 4).
- 2026-07-10 — DONE: §57 cheap-fix batch — consolidator envelope
  coercion, idle_ack action coercion, conditional conclude-summary hint,
  throttled ⏹️ breadcrumb, schema quick-reference context section +
  read-only PRAGMA through the SQL validator (§57 item 6).
- 2026-07-10 — DONE: worker-tier write guard, enforce/warn/off
  (§54 candidate 2, priority-bumped §55).
- 2026-07-10 — DONE: stale-leaf dispatch gate + confirmation cycle
  (§54 candidate 1 — the launch-day incident's actual hole).
- 2026-07-10 — DONE: decomposition-'satisfied' evidence gate +
  release-downgrade (§55 item 2's other half; spec'd in GROUNDING Part 1
  but missed in the first ship).
- 2026-07-10 — DONE: sweep_ungrounded_done.py retroactive sweep tool +
  runbook refresh (§58).
