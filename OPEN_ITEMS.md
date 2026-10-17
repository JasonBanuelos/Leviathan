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

### 44 · Delete `task_manager.py`
It calls itself *"the canonical path for all task status updates"* and
nothing imports it, so a reader grepping for task lifecycle lands on a
file that governs nothing. Superseded rather than unwired: its
`_capture_failure` is FAILURE_MEMORY Part 1's original scratchpad shape,
and `db.record_failure` → the `failures` table is the later design that
won. Two stragglers to re-home first — `mark_task_stuck` (nearly moot now
that `worker_action_outcome` writes `stuck`) and `resolve_tasks` (live
counterpart: `handler._resolve_tasks`). Its `_log_task_event` inserts into
a `task_events` table that does not exist in the schema, inside a
try/except, so even calling it would have been a silent no-op.
*(docs/audit/LIVE_DEAD_CENSUS.md #44.)*

### 47 · Two documents still stale toward pessimism
`failure_logging_infrastructure_audit.md` rates four `trap_write`
components and "automated failure capture" as Missing/Critical; all have
shipped. `FAILURE_MEMORY_SPEC.md` §7's progress log is empty though Parts
2 and 3 landed and Part 1 landed in a different shape. `GROUNDING_AUDIT`
is done — F4/F5/F7/F10 marked 2026-09-10. The durable fix is the
discipline, not the sweep: the commit that ships a fix marks the finding.
*(docs/audit/LIVE_DEAD_CENSUS.md #47.)*

### 48 · Keep the live/dead census runnable
`python3 live_dead_census.py` answers "is this file live?" in one command
— import graph from the real entry points, production and test closures
kept apart. Worth a line in RELAUNCH_RUNBOOK or the CI workflow **as a
report, never a gate**: dead-on-purpose files are legitimate and the
staged forks must not fail a build. The value is that the answer stops
depending on whether someone thinks to grep.
*(docs/audit/LIVE_DEAD_CENSUS.md #48.)*

---

---

## Next (post-deploy, roughly in order)

### 52 · Worker notes: first live read
#51 shipped the lateral worker channel tested only against a scripted
model. Four premises, each falsifiable from the DB after one day of
workers (`python3`, not `sqlite3` — ARC nodes lack the CLI):
(a) **workers post at all** — `SELECT COUNT(*) FROM worker_notes`; zero
after ~10 worker runs means the prompt section is not landing, not that
there was nothing to say;
(b) **the evidence check bites** — `SELECT evidence_status, COUNT(*) …
GROUP BY 1`; all-`verified` would suggest the substring match is too
loose (the basename match in `verify_evidence` is the first suspect),
all-`inferred` that workers are dodging citations;
(c) **the fields parse** on GLM/DeepSeek — `grep '\[WorkerNote\]'` vs.
`post_note` errors in the log;
(d) **notes are read** — a later worker's trajectory citing or
re-checking a sibling's note. The one that matters; (a)–(c) are plumbing.
Kill switch: `LEVIATHAN_WORKER_NOTES=off`. Deferred until (a)–(d) have
data: the reviewer seeing a task's own notes, and consolidation reading
notes as chronicle input. *(#51.)*

### 55 · Swap checks on the first GLM-5.3 soak
The next boot changes two things at once: the model (#53, Kimi-K3 →
GLM-5.3) and the friction rows #56 re-sized from published evidence
(ENGINEERING_PRACTICE §11, "The overhaul"). This item confirms or
corrects those numbers on ARC. Read after about a day of cycles, with
`python3`, not `sqlite3`. `cycle_summary` now records `model` and
`soft_cap_tokens` per row, so pre- and post-swap rows split cleanly.
(a) **F1** — worker step-limit deaths: the share of worker-run tasks
whose `result_summary` starts `(Worker hit step limit`. 631401 saw 45%
at a cap of 30. The cap is 60 now.
(b) **F3** — the share of non-structural rows with `steps_used` equal to
the cap (60; 40 on pre-swap rows), and `grep 'Brainstormer hit step
limit'`.
(c) **F4** — the share of structural rows with `max_pct_80k >= 100`,
which is now a percentage of that row's `soft_cap_tokens` (96K on
GLM-5.3); `grep 'Structural cycle force-flush'`.
(d) **F2** — `grep '\[HistoryPrune\]'`: how often a cycle outgrows its
history budget, and how much it drops.
(e) **F6** — the ⏰ skip lines, and p99 of `cycle_summary.wall_seconds`
against the buffer they print.
(f) **Latency, which no lab publishes** — `[API Call] streaming complete
in Ns` against `[PromptSize] est_tokens`. Bigger prompts cost prefill
time, and GLM-5.3's pool is 4 (#54). If calls slow badly, lower
`LEVIATHAN_PROMPT_SOFT_CAP_TOKENS` before anything else.
(g) **The manifest reaches the model** — a normal cycle's first
`[PromptSize] chars` should be about the system prompt plus the whole
manifest (tens of thousands of chars more than before), not ~60K.
(h) **R1** — counts of `[F4_GATE` and `[SALIENCE] refused housekeeping`.
Any row that reads badly rolls back alone. DEPLOY_NEXT's banner has the
knob for each and a one-line full rollback. Before treating a number as
a change, confirm the live DB holds pre-swap rows; that was not
verifiable from the sandbox. *(#27 → §11 → #56.)*

### 41 · Memory supersession has no reversal verb
`create_memory_entry` flips the superseded entry to `status='superseded'`;
nothing anywhere restores one, and no comment says the one-way-ness is
intended. The way *in* is gated (`db.py:4240-4256`, Jaccard ≥ 0.3 — F5's
shipped fix); the way out does not exist, so a supersession that clears
the threshold and is still wrong is unrecoverable through any actuator the
system has. Either a `restore_memory` mirroring `resume_goal`
(reason-required, chronicled) or an annotation at the write site with the
rationale, per ENGINEERING_PRACTICE §9. F5 called the surviving row
"reversible", which is true of the row and not of the system.
*(docs/audit/STATE_TRANSITION_AUDIT.md #41.)*

### 36 · A terminalized ledger record is GC'd by the write that terminalizes it
`_mutate` (`promotion.py:165-177`) calls `_gc` immediately after the
mutating function, and `_gc` drops terminal records with `promoted_at`
older than `GC_AGE_DAYS = 7`. Any long-open record — exactly the ones
`superseded_by_evolution` exists to settle — is already past the cutoff
when it terminalizes, so the verdict is written and deleted in one atomic
write and never observable. `chg_75698917` is the worked example: promoted
2026-07-17, settled 2026-08-23, absent from the file today. Fix: GC on
time-since-*terminalization*, or persist an audit trail before collecting.
*(docs/audit/PROMOTION_LEDGER_FINDINGS.md #36.)*

### 35 · `confirm_on_boot`'s `rejected` bucket is unreported and mislabelled
`run_cognitive.py:638` guards the Matrix send on `in_effect_confirmed`
only, so `rejected` reaches nobody, and it prints as *"orphaned staged
record(s) rejected"* — a label describing only the oldest of three
branches now feeding it. Has already fired once unreported
(`cognitive-727728-runtime.log:34`, 2026-08-23). Notify on a non-empty
`rejected`, list ids and target paths, relabel per branch.
*(docs/audit/PROMOTION_LEDGER_FINDINGS.md #35.)*

### 37 · `superseded_by_evolution` shipped with no spec entry and no test
`c5febb8` added a terminal state and turned drift from signal into
persisted verdict. `PROMOTE_CONFIRM_MVP_SPEC` describes neither;
`test_promotion.py` predates it. The worker verified it at authoring time,
but that verification lives in a DB column rather than the suite. Add spec
text and tests for all three `confirm_on_boot` branches.
*(docs/audit/PROMOTION_LEDGER_FINDINGS.md #37.)*

### 38 · `test_code_change_requires_restart` is green by coincidence
`test_promotion.py:104` uses `loaded_hash_fn=lambda _t: "irrelevant"`. The
assertion it guards held under the old guard by construction; it now holds
only because that literal is not a valid hash. A production-realistic stub
inverts it. Rewrite to assert the intended invariant, or delete the
comment claiming an invariant the code no longer carries.
*(docs/audit/PROMOTION_LEDGER_FINDINGS.md #38.)*

### 40 · #29 and `PRELIM_SKELETON` §3b are stale about promotion
`OPEN_ITEMS.md:124` says the machinery *"has never successfully promoted a
change"*; `writeup/PRELIM_SKELETON.md:433` says *"it has never landed a
change."* There are 22 `[ctOS] promoted staged changes` commits, 19 between
08-21 and 08-23, and four ledger records `in_effect` with
`boot_confirmed: true`. The north star was met and the notes still call it
pending. Correct carefully rather than quickly: what has *not* happened is
a promotion a human reviewed before it went live. **Left unedited on
purpose** — rewriting #29 is the substance of this item, not its prelude.
*(docs/audit/PROMOTION_LEDGER_FINDINGS.md #40.)*
**PRELIM half done 2026-09-24:** PRELIM_SKELETON §3b now carries the
record: 20 promotion commits reachable from origin (22 on the ARC
checkout per the audit), 4 ledger records, none human-reviewed, and two
commits to `promotion.py` itself (`e1935c2`, `c5febb8`). #29's half is
still owed.

### 58 · The watchdog's `git add -A` is turning litter into canon
*Opened 2026-09-02 as #41 on a side branch (while verifying the findings — not
in the findings doc); renumbered 58 on merge, 41 being taken. Re-checked
2026-10-17: both `.bak` files still tracked, no `.bak` rule, `watchdog.sh`
still commits with `git add -A`.* `watchdog.sh` commits with `git add -A`, so a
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
   ⚠️ **Corrected 2026-09-10: the general pattern is not ours.** The
   OpenHands workflow-automation guide recommends the same three-phase
   promotion unprompted — "shadow mode" (watch real events, comment
   what it would do, change nothing), then compare against what the
   team did, then widen "one rung at a time… each promotion waiting on
   a clean record at the level below." Do not claim the ramp as a
   contribution. The narrower residue, which is defensible: theirs
   promotes the *agent's authority*, `LEVIATHAN_DONE_GATE` promotes a
   *verifier's enforcement* across a family of gates on one switch.
   Cite their passage first, then claim the smaller thing. Full quote
   and the argument: `writeup/RELATED_SYSTEMS.md` §6.1.
5. What generalizes vs. what was K2.6 plumbing. → **#27** produced
   this: ENGINEERING_PRACTICE §11 (2026-09-24).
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

**Thesis replaced 2026-09-24 (after #27; Jason agreed A1 is gap-closing
and should go).** The sharpened thesis above is A1. PRELIM_SKELETON is
rewritten around grounding as the claim: C1 phenomenon, C2 method, C3
scale invariance, C4 self-modification, scoped by the §8c conjunction.
It has a new ch. 8, a cross-family gate study. **Open for Jason:** this
puts reliability back at the center he moved away from on 08-12. The
AI-scientist line now rides on C4, and PRELIM_SKELETON §5 item 1 lays
out the alternative that leads with it.
**Answered and restated, same day.** Jason put reliability at the
center (the system was always meant to do much more than AI science).
He then objected that "an agent comes to believe its own claims" is a
disposition labs will train out. The incident record was sorted by
cause to test it (`docs/audit/INCIDENT_CAUSE_CLASSIFICATION.md`,
scheme committed before reading): 23 of 35 system incidents are
world-caused, 10 joint, 2 model-only. The builders' 16 are 11
model-diligence. The thesis now rests on signals failing silently, not
on agents fooling themselves, and ch. 8 adds fault injection.

**Related-systems track opened 2026-09-10.**
`writeup/RELATED_SYSTEMS.md` — what deployed agent platforms mean by
"always-on," starting with OpenHands / Agent Canvas. Artifact-level
finding: their automation service owns cron/webhook dispatch while a
separate agent server executes, and their own automations RFC (#13275)
states each run "creates a real `AppConversation`" with no reuse of
state between runs — so "always-on" there names host availability, not
agent continuity. Purpose in #28: answer "isn't this what OpenHands
already does?" in one sourced paragraph, and hold the honest converse
(a triggered agent cannot drift, so the grounding machinery is the
price of unprompted dispatch).

**Upgraded to primary sources the same day.** Jason supplied the eight
blocked sources as PDFs (MLSys 2026 SDK paper arXiv 2511.03690v2, four
automations/SDK docs pages, both blog posts, one async page), all read
in full, so §2–§6 of that file are citable rather than snippet-level.
Three things changed on contact with the primary sources, and all three
are worth more than the original finding:
- **A correction.** The SDK *does* persist and resume conversations
  (auto-saved event log, <20 ms crash recovery), and Table 6 of their
  paper shows all five major agent SDKs do. Never claim persistence as
  a differentiator. What distinguishes this system is *what* is stored
  — a replayable transcript recomposed by a summarizing condenser
  versus a schema'd store queried by structure — which strengthens
  §2d's composition-medium argument instead of weakening it.
- **A named rejected alternative.** Their §7 records considering "a
  traditional database-backed model" and rejecting it as coupling the
  SDK to a storage backend and making offline replay difficult. That
  turns a novelty claim into a tradeoff argument, and their two reasons
  are real costs this project pays (cf. #18, "the substrate is a lease").
- **A claim lost and a claim gained.** Lost: the warn→enforce ramp,
  see the ⚠️ on section 4 above. Gained: their Event-Based Automations
  page opens its prerequisites with "automations will appear to work
  (manual triggers succeed) but GitHub events will silently never
  arrive" — the thesis's central failure mode, in a vendor's own
  troubleshooting section, in a design with none of the properties
  (continuity, accumulation, unprompted action) this project blames for
  it. Best outside evidence found so far, and it disciplines the claim:
  sensor-silencing is a disease of systems whose only evidence of
  working is that nothing complained, not of long-running agents
  specifically.

**LangGraph checked the same day, from its source (§7).** Its
checkpointers are thread-scoped crash/pause recovery — durable
execution, not accumulation. But `BaseStore`'s own docstring reads
"Stores enable persistence and memory that can be shared across
threads, scoped to user IDs, assistant IDs, or other arbitrary
namespaces," with `search` over structured filters *and* natural
language. **So a second claim retracts: a queryable store spanning
sessions is not novel** — the most widely used agent framework ships
one as a primitive. What survives is narrower and should be stated that
way: a store is memory a triggered run may consult, not an entity that
decides to; and namespaced entries hold what was learned, where the
goal DAG holds what the system is *for*, with falsifiable
`done_condition`s and gates that refuse. Note the pattern — twice now
the strong substrate claim met a primary source and lost, and twice
what survived was more specific. Expect a third.

**And a third, same day — the one that matters most (§7c).** The
blocking question was whether a scheduled run reuses a thread. It does,
optionally: `CronClient.create_for_thread(thread_id, assistant_id, *,
schedule, …)` — "the thread ID to run the cron job on" — POSTs to
`/threads/{thread_id}/runs/crons`, and its `multitask_strategy`
(reject/interrupt/rollback/enqueue) exists precisely because successive
firings contend for the same thread. The sibling `create()` is the
stateless form; the docs say "Stateless cron jobs create a new thread
for each execution." **So state accumulates across scheduled dispatches
in a shipping product, and that must never be claimed as unoccupied.**

**Net effect on #28's framing — read this before drafting.** Three
retractions in one day (no durable store → they have one; nobody
queries across sessions → LangGraph ships a cross-thread store;
nothing accumulates across dispatches → thread-bound crons do). One
claim survives where three stood, and it is load-bearing for the whole
persistence axis: **nothing surveyed dispatches work in the absence of
a trigger.** A cron still fires on a human's schedule with a human's
input; no system chooses *whether* now is the moment or *what* the run
should be about from its own state. Two supports underneath it: goals
that can refuse (falsifiable `done_condition`s and gates, versus
accumulated conversation), and the observation that the nearest
occupant accumulates *in the medium that degrades* — a thread appended
to forever, mitigated by a condenser, which is exactly the term §2d
argues a schema'd store does not pay. That last point is now the most
defensible thing in the file.

**And a fourth, from the harness this session runs in (§8).** The
counterexample predicted above arrived within the hour. Claude Code's
`/loop` without an interval has the agent pick its own delay "based on
what it observed," and bare `/loop` runs a built-in ladder — continue
unfinished work, then tend the branch's PR, then cleanup passes "when
nothing else is pending" — with the agent able to end the loop itself.
That is self-paced dispatch over a lane ladder, which is the shape of
`run_cognitive.py`'s idle path. **So "nothing dispatches without a
trigger" is false too.** §7d is annotated in place rather than edited,
so the sequence stays legible.

**The fourth and final version of the claim (§8c) — use this one.**
What the docs also say bounds it precisely: tasks "only fire while
Claude Code is running and idle," recurring ones "automatically expire
7 days after creation," a self-paced loop "isn't restored" on resume,
and Claude "does not start new initiatives outside that scope." So:

> Self-paced dispatch exists in shipped tooling, but only within a
> human-opened session, about a human-named task, over a horizon capped
> in days, choosing among ways to continue that one task. Unoccupied is
> the **conjunction**: dispatch chosen from a durable structure of
> standing objectives, over an unbounded horizon, across a process
> expected to die and be resubmitted — where each cycle asks not "how do
> I continue this task" but "which of my goals is it right to advance
> now, and is any of them finishable."

Four wide claims became one narrow conjunction in a day. That is the
right outcome and the file says so, but note what it implies for
drafting: **write the conjunction, never a component of it.** Each
component has now been shown to exist somewhere.

**Also gained (§8d):** a second vendor's docs carrying the project's own
failure mode — "A green status in the run list means the session
started and exited without an infrastructure error. It does not mean
the task in your prompt succeeded." With the OpenHands silent-drop
warning, that is two independent instances, which is the strongest
support #28 has that the taxonomy generalizes past n=1.

**State the purpose before the properties (Jason, 2026-09-10).** §8c
now leads with this and it repairs a real weakness. A four-property
conjunction whose intersection is this system invites "you described
your own feature list and called it novel." Purpose answers that:
every mechanism surveyed is a labor-saving device over a job a human
already decided on, so its bounds — seven-day expiry, session scoping,
"does not start new initiatives outside that scope" — are correct
engineering for that purpose rather than gaps anyone missed. This
system's loop is not labor-saving; the continuous operation is the
product, because the entity is meant to be the thing that holds the
goals. The conjunction is downstream of that different intent, which
is why it is unoccupied, and the writeup should not insinuate the
field overlooked something.

**Survey closed here.** Devin, Cursor background agents, Copilot coding
agent, Lindy, Zapier, Sierra stay unchecked, on the judgment that
marginal value had dropped once the §8c conjunction and the two
sensor-silencing instances were in hand. ⚠️ The expectation that Devin
and Lindy would land in the same place is recorded in §9.3 as **a
stated prior with its reasoning and a falsification condition, not a
finding** — four confident readings met primary sources today and four
lost, so a prior may be held but not cited. Also still open: the
third-party numbers the OpenHands blog cites second-hand (Copilot +26%,
the 16-developer slowdown trial, OWASP, Columbia).

### 29 · Land the first governed self-modification — the semester's north star
*Opened 2026-08-13.* The promote-and-confirm machinery exists
(PROMOTE_CONFIRM_MVP_SPEC, SELF_MOD_GOVERNANCE_SPEC, promotion.py,
the ledger, quoted-vs-real validation, watchdog+git as the durable
path) and **has never successfully promoted a change**. That makes
self-modification a design contribution today, not an empirical one.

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

**First move is diagnostic, not constructive.** Find out why nothing
has ever promoted. Built-and-never-fired is itself a finding, and the
cause may be small — a gate that never opens, a path that errors
silently, a confirm step nothing reaches. Blocked behind the enforce
deploy like everything else.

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

### 9 · VITALS Parts 1-3 then OUTCOME_SENSE Parts 1-3
A session each, against live data. OUTCOME_SENSE is now also the
interlock that grounds direction goals (GROUNDING §5). *(§53 items 4-5.)*
**2026-09-24:** VITALS is now load-bearing for the thesis too. Two-thirds
of the incident record is machinery failing silently, not the model
(`docs/audit/INCIDENT_CAUSE_CLASSIFICATION.md`), and the existing gates
mostly check the model's claims. PRELIM_SKELETON ch. 8 Part A needs
checks of the machinery against the world (did the write persist, did
the context arrive, did the decision actuate), and VITALS' counters are
their natural home.

---

## Holding (needs Jason, or blocked on something above)

### 34 · Ghost-promotion: the watchdog promotes on file presence, not on a ledger record
`watchdog.sh:394-406` globs `.staged/*.py`; `:613-625` promotes and
git-commits without a single ledger call. A worker told to write
`.staged/<file>` — the *correct*, instructed behaviour — gets its change
into live code and into git with no `staged_changes.json` record, no
`reason`, no `created_by_cycle`, nothing for `confirm_on_boot` to confirm.
Workers cannot call `request_promotion` (a brainstormer tool), so the only
lane that can author a file is structurally unable to register it. Options:
refuse to promote a `.staged/` file with no matching open record; have the
watchdog write a `provenance: watchdog-sweep` record itself; or give
workers a `request_promotion` equivalent. **Holding because it changes how
self-modification is allowed to happen — a governance call, not a
cleanup.** Pairs with #36: together they are why nobody can reconstruct
what the system did to itself, which is the thing #29 needs.
*(docs/audit/PROMOTION_LEDGER_FINDINGS.md #34.)*

### 39 · The provenance scissor, three-bladed
Structural cycles stamp `created_by_cycle` and log no reasoning;
non-structural cycles log truncated reasoning and stamp no cycle id;
workers persist reasoning in full and cannot create a ledger record at
all. No lane produces both halves. Cheapest partial fix: have
`request_promotion` accept and store an authoring `task_id`, and have
whatever registers a swept `.staged/` file (#34) record the task that
wrote it. Held with #34 — the fix shape depends on which option that one
takes. *(docs/audit/PROMOTION_LEDGER_FINDINGS.md #39.)*

### 60 · Agents can't reach what a person can reach on the web
Observed 2026-09-22 in a Claude Code web session. An exact-phrase quote
that Google puts first (a Twilight Imperium fandom page) did not appear
in six searches through the session's search tool. WebFetch on the page
returned `EGRESS_BLOCKED`, because the environment's network policy does
not allow fandom.com. Reading the page from an uploaded PDF also failed at
first: there was no `pdftotext` or `pdftoppm`, and `pypdf` crashed while
importing the system's broken `cryptography` build. Setting
`sys.modules['cryptography'] = None` before importing it made it work.
Leviathan has the same gap in a different form. It has no web search,
fetch, or browser tool among its registered tools. Workers get shell
`execute` (env_adapter.py:373), so whatever they can reach is whatever
the node's network allows through `curl`. Options: widen the cloud
environment's network policy (full access or an allowlist); add
poppler-utils and a working `pypdf` to the setup script; give Leviathan a
headless-browser fetch tool (Playwright, which gets past sites that block
plain HTTP) instead of raw `curl`. **Holding because the network policy
and what Leviathan may touch on the open web are Jason's call.**
*(2026-09-22 session, the Nekro Malleon aside.)*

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
**2026-09-23:** premise changed. Kimi-K3 and GLM-5.2 are retired, and
GLM-5.3 is now the *default* family (#53), so GLM is the home family,
not the cross-family pressure. The cross-family candidates are now
DeepSeek-V4.1-Flash and gpt-oss-120b.
**2026-09-24 (#28):** absorbed into PRELIM_SKELETON ch. 8, a cross-family
gate study (same snapshot, gates in warn, true catches adjudicated
blind). The plan there supersedes the adversarial-pressure framing.
**2026-09-24 (#27):** cross-family runs are also the instrument for
ENGINEERING_PRACTICE §11: the swap checks (#55), and the lift
measurement that tells a gap-closing A1 from a lasting one.

### 54 · Confirm ARC's blank-row concurrency
ARC's docs table gives a concurrency number only on each family's first
row (gpt-oss-120b 10, GLM-5.3 4, DeepSeek-V4.1-Flash 10). The variant
rows are blank. Merged cell (variants share the family pool) or per-row
(a blank variant has its own, smaller limit — Jason read 1)? The PDF
can't tell them apart, and docs.arc.vt.edu was unreachable from the
build sandbox. #53 enforces both, which is safe but serialises the three
parallel scouts on a blank-row model. Resolve from the page's HTML (a
`rowspan` on the concurrency cell = shared) or by asking ARC, then set
`LEVIATHAN_BLANK_ROW_CONCURRENCY=0` if shared. Needs Jason. *(#53.)*

### 15 · Deferred spec parts on observed signal
Morning-review cycle, DAG-diff report visual, consolidator distillation
of concluded journals (the memory-integration seam). *(DELIBERATION_SPEC
§7 via §53 item 5.)*

### 18a · Rotate the Matrix bot password
It sat hardcoded in watchdog.sh from creation until 2026-07-13 and
remains readable in git history until rotated (Jason: "I'll probably
change it later"). The move-out is done; rotation makes it stick. One
password change + .env edit. *(2026-07-13 session; precedent: the
2026-04-18 history purge noted in run_cognitive.sh.)*

### 18 · Post-ARC compute substrate plan
"Theoretically no end state" (Jason, §58 addendum) but the entity lives
on a lease that ends with the PhD. Candidate paths: employer compute
(IP-assignment / acceptable-use hazard — an employer-hosted Leviathan
can be owned or killed by policy), own company, or owned hardware for
the substrate with inference rented as a commodity. Standing design
discipline starting now: keep identity in the data, model-family
independence, nothing ARC-specific load-bearing. *(§58 addendum.)*

### 59 · Seed the ledger findings into semantic memory — *maybe*
*Jotted 2026-09-02 as #42 on a side branch (renumbered 59 on merge), deliberately
not committed to.* The system has no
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

### 57 · Instrument ambition (under-reach) as measured state, not aspiration
The meta-goal roots are deliberately enormous, and the design bet is a
system with ambition proportionate to them. A nine-document literature +
model-card pass (`docs/research/AMBITION_LITERATURE.md`) found that the
frontier failure on *fuzzy, unverifiable* goals is a policy of **retreat**:
agents drop their most ambitious hypotheses within a day, narrow on
rejection, and finish with budget unspent (Kapoor et al.); Anthropic's own
CB-2 assessment restates it (converges on one design, extends the user's
framing, runs shorter investigations, exaggerates completeness). Crucially,
**no lab measures under-reach at all** — every misalignment category in the
GPT-6 Astra and Fable/Mythos cards is over-reach, and Anthropic names the
impossible-task blind spot in writing. So instrumenting it here would be the
first data point for the model Leviathan actually runs (Kimi, not a frontier
model — the frontier *rates* do not transfer, only the structural pattern).
Four proxies, each computable from existing DB/ledger state, none requiring
new theory:
1. fraction of a root's initially-proposed children still `active` after N
   cycles (retreat = the ambitious children die first);
2. budget/tokens remaining at self-declared goal completion (early-quit
   signal; cf. CLAUDE.md "done because a cycle ran");
3. on a re-strategize triggered by a reject, whether the successor plan's
   scope shrinks / holds / grows (scope proxy: leaf-task count, est. hours,
   or distinct promised artifacts) — pairs with the re-strategize damper in
   GOAL_DAG_REVIEW;
4. Decide-phase vs Build/Run token ratio per cycle (OpenAI reports theirs
   as "minimal"; Leviathan's should not be).
**Holding because it is a measurement-design call for Jason: which proxies
are worth wiring, where they live (a vitals-style read vs a stored series),
and whether any becomes an actuator (e.g. a damper on scope-shrink) or stays
observe-only.** Observe-only first is the safe default. *(docs/research/
AMBITION_LITERATURE.md §6b, §7; prompted by Jason 2026-09-16..18.)*

---

## Done / killed log

- 2026-09-24 — DONE: **#56 Friction overhaul: every model-sized number
  now derives from the model table or from this system's own history.**
  Jason, after #27: overhaul the friction rows, set the numbers from
  published evidence (the labs publish continuously) and confirm after.
  Shipped: `agents._FAMILY_CONTEXT_TOKENS` (served windows from the ARC
  PDF). From it: prompt soft cap = min(0.75 × window, 256K), 96K on
  GLM-5.3 where it was 80K; displayed context budget a quarter of that
  (24K, was 8K); brainstormer history kept up to the soft cap (was the
  last 10 messages); worker history pruned to the soft cap (was never
  pruned). Step caps 60/60 (were 40/30) as runaway bounds. The
  brainstormer paces its own phases, with one converge notice and the
  final-step notice, where it used to get END OF PHASE at 5/28/35. Its
  decomposition budget test reads the worker's real cap through prompt
  tokens. The walltime buffer is measured from `cycle_summary`.
  `cycle_summary` gained `model` and `soft_cap_tokens`. A
  `[HistoryPrune]` log line was added.
  Found: the old pruner cut `messages[1]` — the whole context manifest
  in a normal cycle — to 8,000 chars before the first call, since
  sub-stage 1a.5. Its docstring said it preserved `messages[1]`.
  Structural cycles escaped by re-rendering it. Fixed. The legacy switch
  restores the window, not the truncation. How much it cost live is
  unmeasured (#55 g).
  Decided: the scratchpad's 8K stays. Briefing §16.4 made it the
  distillation forcing function, which is not a model limit, and §11's
  Mixed row said otherwise until corrected. Structural cycles are not
  budget-pruned; their soft-cap force-flush stays the bound. The R2
  prompt rule stays while the salience gate runs in warn, with its
  retirement condition noted in the YAML header. Every change has a
  knob, and `LEVIATHAN_CONTEXT_SIZING=legacy` restores the context
  numbers as a set.
  Evidence strength: the served windows are primary. The fractions, the
  ceiling and the step caps are search-level, because arxiv.org,
  huggingface.co, docs.z.ai and docs.arc.vt.edu were blocked by the
  sandbox's egress policy. Z.AI documents GLM-5.3 at 1M natively, so if
  ARC serves more than the PDF's 128K, one table line changes.
  Verified: `test_context_budget.py` 22/22 and `test_walltime_buffer.py`
  8/8. Both manifest-truncation tests fail against the old pruner (run),
  the rhythm tests drive `run_brainstormer` to its cap with a stub, and
  an old-schema `cycle_summary` migrates. Full offline suite green.
  #16 closes into this.
- 2026-09-24 — CLOSED: **#16 Over-budget cycle starts.** The −722/−2318
  tokens were a manifest measured against the 8K display-only budget
  (no code trims on it). #56 sizes it to the served window (24K on
  GLM-5.3). Reopen if a negative budget reappears at 24K.
- 2026-09-24 — DONE: **#27 Scale posture: what a better model
  retires, and what it turns against.** ENGINEERING_PRACTICE §11 holds
  the ranked table, the open queue sorted by posture, and the practice.
  A one-line posture note now opens nine specs; KIND_RECLASSIFICATION,
  PROMOTE_CONFIRM_MVP and SELF_MOD_GOVERNANCE are plainly invariant and
  got none.
  Decided: three classes, not the two #27 proposed. "Fragile" splits
  into *retires quietly* (fires only on a mistake, cheap to carry) and
  *friction* (binds on a schedule or size whatever the model does, and
  binds harder as instruction-following improves). The sorting test is
  what a mechanism keys on: world state the agent can't author, or a
  proxy for the model's competence. Two of #27's priors moved. The
  dampers key on an unchanged set, which is world state, so only their
  windows are fragile. The altitude gate is an invariant contract whose
  keyword grader retires.
  Found: six friction rows. The largest is the worker's 30-step cap plus
  the brainstormer's matching "budget test". Together they size the
  whole task tree to the weakest seat. Others: the last-10-message
  window, the fixed step-28 phase rhythm, the 80K structural cap, and
  the displayed 8K context budget, which is display-only. That last one
  reframes #16. Also a 105-min walltime buffer sized to K2.6.
  Also: thesis A1 is gap-closing as stated, so each release erodes it.
  §11 names the invariant form, lift, and PRELIM_SKELETON §3 proposes
  the arm that tests it (arm E). Restating A1 is Jason's call.
  Verified: every site cited in §11 was read at its line on this branch.
  Two readings were not taken: the live-DB baseline, and whether any
  friction row binds on GLM-5.3. Opened #55 to take them.
- 2026-09-23 — DONE: **#53 ARC lineup + per-model concurrency.** ARC's
  docs page (Jason's PDF, 2026-09-23) retires Kimi-K3, which was this
  project's default family, along with GLM-5.2 and DeepSeek-V4-Flash. It
  now serves gpt-oss-120b, GLM-5.3 and DeepSeek-V4.1-Flash, and limits
  concurrency per model. The old code would have failed every call and
  enforced one global limit of 10.
  Shipped: `agents._MODEL_FAMILIES` rewritten from the page, default
  family GLM-5.3 (Jason ranks it most capable). Its light tier is
  thinking-high because ARC serves no lower GLM preset. Borrowing another
  family's fast model was rejected: it would break the single-family
  property #14 relies on. `rate_limiter` now takes `model=` and holds a
  per-family pool, plus a per-variant pool for rows the docs leave blank.
  That enforces both readings of the ambiguous table (#54). The global
  semaphore stays as a backstop. The ordering is variant, then family,
  then global, fixed for every request, so no two requests can deadlock.
  Verified: 8 new tests in `test_rate_limiter.py` (19/19). They cover
  thread-level peaks per model and per family under both readings, a
  check that a full GLM pool does not block DeepSeek, release on
  exception, an id-set equality check between the two tables, and an AST
  scan requiring `model=` at every production `request_slot` call.
  Disabling the pools, ignoring the variant cap, or unwiring the
  `agents.py` site each fails the suite. Full offline suite green (52
  files). Stale test/probe/comment references to retired ids updated.
  DEPLOY_NEXT carries a blocker banner: the deploy branch pins Kimi-K3.
- 2026-09-23 — DONE: **#51 Worker notes — a lateral channel between
  workers, carrying its evidence.** Jason hoped the memory system let
  workers "talk" to each other. Checked, it cannot: workers have no
  `recall` action (WorkerAction was run_bash/finish/stuck), their prompt
  carries no retrieved memories, they never write memories (only
  consolidation, seeds and git_ingest call `create_memory_entry`), and
  they run one at a time. Worker A reached worker B only through the
  chronicle → consolidator rewrite → FTS match → brainstormer paste,
  losing *how A knew* on the way. `worker.yaml`'s header claimed memory
  injection; that was stale and is corrected.
  Shipped: `worker_notes.py` + a `worker_notes` table; a `post_note`
  worker action (finding / warning / need); notes rendered raw into the
  next worker's prompt on the same goal (goal-less → same parent task)
  and into the brainstormer's context, since only it can act on a `need`.
  Every note cites read_file / ran_command / queried_db / inferred, and
  the citation is checked mechanically against the commands the author
  actually ran this run (with returncodes); a miss is stored and shown
  UNVERIFIED, not dropped, and the author is told at post time.
  Decided: a separate table, not a memory category — memory is
  consolidated and relevance-pulled, this needs raw and scoped. Rejected
  Literal-typed note fields: a bad value would cost a parse-retry
  round-trip instead of one readable error step.
  Verified: `test_worker_notes.py` (63 checks) drives a real AgentRunner
  over the real worker.yaml with a scripted model, and both worker call
  sites + the brainstormer context through their real entry points;
  unwiring each of the three sites was confirmed to fail the suite. Full
  offline suite green (52 files). Never run against a live model — see
  #52.
- 2026-09-23 — DONE: **#62 Code-written notices name things by what
  they are, not by id.** Opened the same day, while scoping #61. Messages
  written by code, dating from the first version of the system: "🎯
  Created goal: goal_…", "✅ Marked goal as done: goal_…", "🆕 Created new
  project: task_…", a bare "✅ Project complete!", and the boot message
  "…confirmed in effect after restart: chg_…" (really sent; see
  PROMOTION_LEDGER_FINDINGS Q3). Each now carries the goal or project's
  description, or the changed file and the reason for the change. The
  subtask-list notice is no longer sent, the same call as project switches.
  Named notices skip the handler's text-duplicate check, which would
  otherwise have suppressed "Goal done: X" after "New goal: X". They are
  also marked not rewritable, so the #61 shorthand check can't drop them.
  The altitude gate and Locutus's hold-and-merge still apply. New
  `test_handler_notifications.py` 19/19; 10 of 10 mutations caught; full
  suite green. *(2026-09-23 session.)*
- 2026-09-23 — DONE: **#61 Plain language for Locutus — the shorthand
  check.** Jason: jargon is fine between the system's agents but obscures
  Locutus's messages to him. The altitude gate refused only on
  housekeeping vocabulary, so a message built from §/#/④/F3 references got
  through. Now a send leaning on three or more references Jason hasn't used
  himself is refused with a rewrite hint, in `deliver()` and the draft
  rewrite. That includes an active conversation, but not replies to him or
  distress, which have no retry path. The conclusion-delivery hint follows
  the refusal reason. The brainstormer, router and composer prompts carry a
  plain-language rule with no conversation exemption. Tests 83/83 and
  51/51, nine of nine mutations caught, full suite green. The threshold
  is unmeasured (no live messages to check against), so deploy with
  `LEVIATHAN_SHORTHAND_GATE=warn` first; it defaults to the salience mode.
  LOCUTUS_SPEC §8 has the entry. Follow-up: #62.
  *(2026-09-23 session.)*
- 2026-09-22 — DONE: **#50 Locutus second opinion — four defects in #49,
  fixed; #49's false claims corrected in place.** Jason asked for a second
  opinion on the design review and everything done under #49. Each #49
  claim was tested against the code with probe scripts, not re-read from
  its reasoning. The review and most fixes held. Four defects did not, all
  with one cause: every #49 test built its state by hand and called one
  function, while each defect lives in where a call sits in the loop or
  how two pieces interact. That is CLAUDE.md's "registration is not
  reachability"; #49's wiring test asserted that calls existed, not
  where they sat.
  (1) **The F3 awaiting_human floor was dead in production**: ④ resets
  the root to 'active' in place before ⑤ calls inbound. Now
  `_reset_awaiting_human()` returns the pre-reset flag and the loop passes
  it.
  (2) **`fire` woke Jason for housekeeping**: it was inferred from
  "irreversible"/"emergency" anywhere in the body and skipped every gate,
  so a post-mortem went through an explicit DND at night — live even with
  inbound off, via handler.py. The distress list had the same bare-word
  hole ("stuck" was fixed in #49; its siblings were not). Now `fire` is an
  explicit leading 🚨, downgraded to routine when the content reads as
  housekeeping (a 🛑 needs_human is then held, never eaten — #19). The
  distress patterns need a real claim and are negation-aware.
  (3) **Availability / location / preferences stopped reaching the
  tools**: Locutus answered them as chat with no tools, and "offline
  until friday" got "Enjoy!" and no DND. Now two floor categories,
  router and brainstormer prompt text, and a test that the escalation
  target holds set_availability / set_jason_timezone in both its
  constructor tools and its action Literal.
  (4) **Replies could be silently held**: by dedup (via #49's topical
  check), and by a DND Jason set before writing again. The hold notice
  had promised "anything you send reopens the door", and nothing
  implemented it. Now `deliver(reply_to_jason=True)`, set by the Locutus
  chat lane and the brainstormer's conversational_reply: never
  collapsed, and it passes a DND Jason wrote after
  (`db.get_dnd_set_at()`). A held reply escalates. The notice now reads
  "If you message me, I'll still answer."
  **Corrected in place** in #49 and LOCUTUS_SPEC §8, marked [CORRECTED]:
  the F3 floor claim; the fire description; "costs exactly what it costs
  now"; and "can only add a lane". The last two are false because a
  clear task with an active project now costs a Locutus call plus a cycle
  instead of a direct task create (the §4.6 design, but a cost change).
  Three tested contracts changed, each assertion rewritten in place with
  its reason.
  Verification: test_locutus_reachability.py 73/73 — an AST check of
  statement order in main(), the real reset helper feeding the real
  router (with a control reproducing the old bug), every probe case, and
  an evening replayed end to end. **Every fix mutation-checked:** 9/9
  reversions in a scratch copy caught by the matching tests. Full suite
  51 files, 0 failing, real imports. NOT verified: live pipeline or real
  model; `LEVIATHAN_LOCUTUS_INBOUND` still defaults ON, and the router's
  judgement outside its floors is unproven until live traffic.

- 2026-09-22 — DONE: **#49 Locutus design review — five fixes + the
  Phase 2 inbound half.** Opened and closed this session; Jason asked
  how the design looked, then authorised fixing everything found and
  building the inbound voice. Full write-up in LOCUTUS_SPEC §8 (two
  entries). The architecture reviewed WELL — the Phase 1 decision to put
  the door at the send chokepoint instead of doing the spec's schema
  surgery, the single living draft, the fail-closed door, the
  gate-once-on-the-way-in invariant. Five defects, each **reproduced
  against the real modules before being called one** (the CLAUDE.md bar:
  four probe scripts, not a reading):
  (1) **the door silenced Jason's own conversation** — the
  active-conversation exemption covered the altitude and dedup gates but
  not the door, and commit_pending(force) fires BEFORE the reply is
  composed, so a 01:00 question got its answer at 09:00; door_open now
  runs explicit-available > explicit-DND > active-conversation >
  quiet-hours, so "going to bed" still beats the window saying it
  creates; (2) **deliver destroyed the held draft on a transport
  failure** — it cleared before sending, while commit_pending (the same
  operation) always cleared after; (3) **one word disarmed the altitude
  gate** — bare `\bstuck\b` gave a total bypass, so a three-marker
  post-mortem quoting `stuck_iterations` walked through the 618486 gate;
  obligated patterns now need first-person framing, #19's "never eat 'I
  need Jason'" intact; (4) **DRAFT_SEP was a markdown rule** and Phase 3
  ships reports, so a two-part report split into two items and a
  revision stitched the new first half onto the old second half —
  storage is now U+001E with render_draft() for presentation; (5)
  **"always passes" was false** — `fire` had no emitter anywhere, so 🛑
  distress passed the classifier and then waited till morning; wording
  corrected everywhere and urgency_for() gives the lane narrow real
  callers (🚨/emergency/irreversible; 🛑 stays routine by §8's original
  decision) [CORRECTED in #50: keyword inference fired on post-mortems
  and skipped every gate; now an explicit leading 🚨, checked]. Plus §4.5's dropped `until` horizon (durations/clock
  times/weekdays/dates, capped at 14d, loud on a parse failure — the
  prompt had been advertising "offline until Friday" into a hold that
  lapsed overnight), door_open's self-contradicting docstring, and
  door_open's recency check now honouring the `now` it is handed.
  **Phase 2's inbound half** (`locutus.inbound`) is the last unbuilt
  piece of the original four phases and the one that makes Locutus a
  seat rather than a filter — everything before it was subtractive,
  which is exactly what produced finding (1). Chat is answered in the
  same call that classifies it, no brainstormer cycle; work escalates
  with the §4.6 packet (verbatim quote as the specification, framing as
  advisory and explicitly losing to it) rendered as a PROTECTED context
  section. Two mechanical floors that can only push toward escalation:
  `awaiting_human` never routes to chat (decided with NO model call —
  GROUNDING_AUDIT F3 is the story of a bare "yes" being eaten at the
  front door) [CORRECTED in #50: dead in production — the loop reset the
  status before the call; the unit test built the pre-reset state], and a work-vocabulary floor overrides a "chat" verdict.
  The prompt's load-bearing rule: Locutus has no working memory, so
  anything needing task state / file contents / what a cycle concluded
  is work, never a guess. Every fault route escalates to the old
  `classify_and_route` path, and `LEVIATHAN_LOCUTUS_INBOUND=off`
  restores the previous behaviour exactly — relevant to **#27**, where
  the classifier fast path survives as the fallback lane rather than the
  primary one. Verification: test_locutus_inbound.py 71/71 (incl. the
  packet rendering into a REAL built ContextManifest, not a grep for the
  call site), test_locutus_door_fixes.py 73/73, test_locutus.py 44/44
  and test_locutus_salience.py 56/56 unchanged, test_report_digest.py
  36/36, test_report_composer.py 38/38; **full suite 50 files, 0
  failing, with real imports** — pydantic/nio/openai installed in this
  sandbox, so agents.py / handler.py / run_cognitive.py were genuinely
  imported rather than py_compile-checked. NOT verified: nothing ran
  against the live ARC pipeline or a real model — every LLM seam is
  exercised with a fake client, so the inbound router's *judgement*
  (as opposed to its plumbing and its floors) is unproven until it sees
  live traffic. Two further findings came out of replaying the fixes end
  to end rather than from re-reading code, both pre-existing and both made
  *reachable* by the fixes: (6) the active-conversation window was a
  blanket altitude exemption, so an off-topic post-mortem rode a
  benchmark conversation through the gate — and once (1) let a
  conversation open the door, riding it meant reaching Jason rather than
  merely being held; the bypass now needs topical overlap with what he
  actually said; (7) a `fire` flushed the held draft with it even through
  a SHUT door, so an emergency would have arrived with the night's routine
  updates stapled on — the exact content the door existed to spare him.
  **(7) changed an existing tested contract** (test_locutus.py's "fire
  flushed draft + msg"); the assertion was rewritten, not worked around,
  and the replacement states why in place. The per-site workaround that
  already existed for this (make_set_availability_tool using _raw_send to
  dodge the fire flush) is the evidence it was always wrong.
  Accepted tradeoff on record: a due 3-day report can now
  land at 02:00 if Jason is mid-conversation.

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
- 2026-08-24 — DONE: #30 Empty-stream fault + ARC 500s. Added duration-aware retry to avoid 1200s runaway. Ran schema probe, proved json_object mode causes instant 500 on Kimi-K3; removed json_object mode from streaming.
- 2026-08-24 — DONE: #31 Phantom-completion fix ungated path. Modified _handle_project_complete to return PROJECT_COMPLETE and moved DB update to _handle_cycle_result, gating it out of PRIORITY 3. Updated [PLAN_HELD] to read actual DB status.
- 2026-08-24 — DONE: #32 Promotion gate is py_compile only. Added offline test suite gate to watchdog.sh, refusing promotion if any test fails. Also added an age check to reject staged files older than their live counterparts.
- 2026-08-24 — DONE: #33 Human edits register as unexplained drift. Added a check in promotion.py so that if a file is cleanly tracked in git HEAD, its divergence from pre-live and staged hashes is classed as SUPERSEDED_BY_EVOLUTION rather than DRIFT.

- 2026-09-10 — DONE: **#42 `pin_memory` reported the attempt, not the
  outcome.** The UPDATE was always guarded on `status='active'`, but the
  method ignored `cursor.rowcount` and returned `True` unconditionally —
  so pinning a superseded or decayed entry printed `[DB] Pinned memory X`,
  returned True, and changed nothing. ENGINEERING_PRACTICE §8 inside the
  database layer. Now returns `rowcount > 0` with a distinct no-op line,
  matching the convention every sibling mutator already follows (`:1426`,
  `:2658`, `:3351`, `:3952`, `:3971`). `context.py`'s `pin()` needed the
  other half: it mapped ANY falsy return to "Pin budget exceeded", so the
  truthful rowcount would have produced a false error for a non-active
  entry — a status guard now sits ahead of the call, and with it plus the
  existing not-found guard, False does mean budget. `339927c`,
  test_pin_memory_rowcount.py (21 checks; confirmed the old `return True`
  fails 2 of them). *(docs/audit/STATE_TRANSITION_AUDIT.md #42.)*

- 2026-09-10 — DONE: **#43 GROUNDING_AUDIT F5 was fixed in code and
  unmarked in the document.** F5's prescribed overlap gate is live at
  `db.py:4240-4256`; it simply never got the FIXED marker its siblings
  carry. The sweep it triggered found F4, F7 and F10 in the same state —
  **four of five unmarked findings were stale**, so a reader triaging that
  file would have ranked four closed findings as open P1/P2 work. All four
  marked, dated. F8 is the only one genuinely open, and it called its shot:
  "the honest silencer quietly becomes a permanent one" is the 25-paused /
  0-active deadlock that arrived six weeks later. Found by accident —
  `test_pin_memory_rowcount.py` tripped over the shipped fix.
  *(docs/audit/STATE_TRANSITION_AUDIT.md #43.)*

- 2026-09-10 — DONE: **#46 `goals.py` was complete, tested, and never
  called.** Gen-2 goal-failure detection, imported by nothing but its own
  test, so `failure_state` was NULL for every goal in the live database
  however many of its tasks died — while task-level capture had been
  working all along (`db.record_failure` → the `failures` table, five
  sites). Wired into the consolidation pass as `_scan_goal_failures`,
  beside the other pure-SQL detectors, behind
  `LEVIATHAN_GOAL_FAILURE_SCAN` (on|detect|off). The first wiring
  (`3981e5a`) marked without clearing and so introduced a §9 ratchet one
  commit after §9 was written — `db.reset_goal_failure` existed and
  nothing called it, which is not an exit. Closed in `b51ce23`:
  `scan_failure_state` returns `(to_mark, to_clear)` from one snapshot and
  the pass acts on both, sharing `_rule_hits` so the two directions cannot
  drift and oscillate. Clearing deliberately does not inherit detection's
  `status='active'` filter — that would freeze paused goals, the same
  ratchet one level down. test_goal_failure_scan.py (26 checks).
  **Measures zero on the live DB** and will until more than one goal is
  active: only 1 of 103 is (79 done, 23 paused).
  *(docs/audit/LIVE_DEAD_CENSUS.md #46.)*

- 2026-09-11 — PART DONE / PART RETRACTED: **#45 "three task statuses are
  declared, rendered, ranked, read — and cannot be written."** One third
  was true. `stuck` genuinely had no writer: every worker that declared
  itself stuck was recorded `failed` with a note guessing at step-limit
  exhaustion, discarding what the worker had just said.
  `worker_action_outcome` (`run_cognitive.py`) now maps `action='stuck'` →
  `stuck` / `worker_stuck`, and `goals.detect_goal_failures` rule (a) was
  widened to count `stuck` in the same change — writing a new terminal
  status without that would have silently removed those tasks from
  goal-failure detection, a regression that only ever fails in the
  direction of noticing less. `3981e5a`, test_worker_stuck_status.py (9).
  **The other two thirds are retracted.** `awaiting_human`
  (`handler.py:433`, `:446`, the "blocked, need Jason" handler) and
  `paused` (`handler.py:718`, `_handle_switch_project`) both have live
  writers on routine paths in an entry-point module. The search that
  concluded otherwise ended in `head -8`; `handler.py:718` is line **24**
  of its output, and the same truncation hid both. The live DB's zero
  `awaiting_human` rows read as confirmation and were not —
  `run_cognitive.py:910` clears the state when Jason messages, so it is
  transient and zero-at-rest is expected. `run_cognitive.py:910`/`:1020`
  are NOT dead branches. Written up as ENGINEERING_PRACTICE §8: a search
  proving *absence* cannot be truncated, because the omitted tail is the
  evidence. *(docs/audit/STATE_TRANSITION_AUDIT.md #45.)*
