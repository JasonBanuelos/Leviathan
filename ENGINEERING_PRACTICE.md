# Engineering Practice — what we do, what industry does, what transfers

*Written 2026-07-16, from a conversation worth keeping. Jason: the
Claude app's Fable usage quota has now reset a full day early two weeks
running while the UI displays the old reset time — a persistent,
user-visible bug in the flagship consumer product of a top AI lab
staffed by ex-theoretical-physicists and Ivy-league hires. Earlier, the
same app spent weeks resetting the selected model back to Sonnet on
every close. He'd been feeling insecure that this project is "winging
it" compared to how professional programmers would work — patching
things that planning documents and diagrams might have caught earlier —
and the observation that elite shops ALSO ship persistent obvious bugs
made him update. This doc is the honest version of that update.*

## 1. The observation, taken seriously

Elite hiring plus professional process does not produce defect-free
software — anywhere. Industry post-release defect densities run on the
order of 1–5 defects/KLOC even at disciplined shops; the processes that
push meaningfully below that (avionics-grade formal methods) cost
10–100x and are reserved for code that kills people when it fails. The
quota bug persisting for weeks is not evidence that Anthropic's
engineers can't fix it — it's evidence that professional bug handling
is *triage*, and a cosmetic quota display loses triage to revenue work
every sprint. Persistent trivial bugs are what ruthless prioritization
looks like from the outside.

Two corollaries:
- **Process changes the defect distribution; it does not zero it.**
  Heavyweight process at big companies exists mostly to coordinate
  hundreds of people who don't share context — not to catch bugs. A
  two-party project (Jason + Claude) importing sprint ceremonies and
  review boards would pay the coordination tax without having the
  coordination problem.
- **The bug class this project keeps finding is the class planning is
  weakest against.** Phantom actuators, silently dropped terminals,
  FTS-first/lineage-second ranking order — these are emergent
  *integration* behaviors. The professional method for that class is
  exactly what we've been doing: instrument, soak, read the telemetry,
  fix with a regression test, redeploy. The 627421 log review was a
  textbook postmortem cycle, not an apology for one.

## 2. Audit: practices we already have (by their industry names)

| Ours | Industry name |
|---|---|
| GROUNDING/DELIBERATION/LOCUTUS/... specs before build | Design docs |
| OPEN_ITEMS with same-commit discipline + provenance | Issue tracker |
| RELAUNCH_RUNBOOK / DEPLOY_NEXT | Ops runbooks |
| warn → enforce ramps, gate knobs, rollback paths | Feature flags / staged rollout / canary |
| `[RetrievalPath]`, `[STRUCTURAL_DROP]`, cycle_summary, drift_flag_flux | Observability (pre-registered, greppable) |
| Offline suite gating every deploy (runbook step 6) | Release checklist / CI (manual until today) |
| INCIDENT_REPORT, STAGE_1_FAILURE_AUDIT, the 627421 review | Blameless postmortems → regression tests |
| GROUNDING_AUDIT (every actuator vs. the Five Laws) | Systematic design review — adopted mid-project, found F1–F13 |
| Briefing journal (append-only) + spec progress logs | Decision records (ADR-ish) |
| Session-end fresh-eyes review passes | Code review (the two-party substitute) |

That table is the answer to the insecurity: the project independently
converged on most of the practices that actually carry weight at this
scale, usually after an incident demonstrated the need — which is also
how real engineering orgs acquire their processes. Nobody starts with
all of this; surviving teams accrete it from scar tissue.

## 3. Gaps worth closing (adopted or queued)

1. **CI on push** — the offline suite ran only when someone remembered.
   ADOPTED 2026-07-16: `.github/workflows/offline-suite.yml` runs all
   `test_*.py` on every push. Catches "forgot to run the suite," which
   no amount of care prevents forever.
2. **Session-end review pass as a norm, not a habit** — today's pass
   caught a deploy-sheet gate check that verified the wrong thing, a
   deliberation-cap collision, a memory mis-tagging hazard, and this
   very doc's sibling find: two days of session entries misdated
   (written from the artifacts' dates, not the calendar). Rule: no
   session ends without one adversarial re-read of what it shipped.
3. **Verification beats recollection** — the standing habit that found
   everything in item 2: check the code/dates/claims against the
   source, not memory. Cheap to say, repeatedly proven.

## 4. Gaps deliberately NOT closed (with reasons)

- **PR-based review, branch protection** — two-party project with the
  review pass as the substitute; the ceremony would slow the loop that
  is currently our main advantage.
- **Coverage targets** — test-per-incident and test-per-fix beat
  coverage theater; the suite exists to encode lessons, not to hit a
  number.
- **Sprint ceremonies, estimation** — no coordination problem to solve;
  OPEN_ITEMS' rough priority order is the whole planning apparatus this
  scale needs.
- **Formal design review boards** — GROUNDING_AUDIT-style focused
  audits, run when a subsystem's stakes justify them, are the
  right-sized version.

## 5. Canon at the point of edit (added 2026-07-19)

Job 631401 found the failure shape: an editor with no project history —
a pipeline worker, a fresh Claude session, future Jason — encounters an
artifact that deliberately deviates from what a generic prior expects,
and confidently "fixes" it back toward typical. The warn-only F4 check
got ratcheted toward hard-reject by a stray test because the decision
to warn lived only in session history. The rule:

**Where an artifact deliberately deviates from what a fresh competent
editor would write, annotate the deviation in the artifact itself —
what was decided, on whose authority, and what would reopen it.**

The test for whether a site needs it: would a well-meaning editor with
no history "correct" it? If yes, annotate; if the artifact already
looks like what anyone would write, don't — that's what keeps this from
decaying into comment noise. The losses aren't random: every lossy
handoff gets repaired with "what a typical version would look like," so
the on-purpose deviations — the most valuable, least recoverable
content — are exactly what erodes first.

This is not a code practice; it's an artifact practice. Code gets
comments (`handler.py:499` is instance one). Reports and plan documents
get a short "decisions" note where they omit or order things
non-obviously ("Q3 deliberately excludes X because Y"). Drafts of
messages to people who matter get a margin note where the phrasing is
deliberate ("keep the apology short — long reads as excuses"). Story
outlines get parentheticals where a character acts against type on
purpose ("(yes, she lies here — pays off in ch. 7)"). Same mechanism
every time: the artifact outlives the intent, so the intent rides in
the artifact.

## 6. The symmetry worth noticing

The practices we install *into* Leviathan are the same ones we use to
build it: the done-gate is code review for its own claims; drift flags
are its own monitoring; the deliberation journal is its own design doc;
VITALS is its own observability; the §11 "surface rather than guess"
rule is its own code-review culture. The methodology isn't overhead on
the research — at this project's altitude, the methodology *is* the
research, applied to a mind instead of a codebase.

## 7. Commit messages are journal entries (added 2026-08-12)

When the briefing journal closed as the primary record (§59), the
commit message became — for most sessions — the *only* narrative record
of what happened and why. It also gained a second reader: the boot
ingester (#24.3) writes every commit message into the system's memory,
where recall serves it to future cycles at the point of edit. Two
audiences, then: a model answering "why is the code like this?", and
Jason reading git history on a phone. Both are served by the same
format floor:

- **Subject ≤ 72 chars**, leading with the queue/spec reference
  (`#7 continuation: …`, `GROUNDING_AUDIT F9: …`) so the done-log,
  the commit log, and recall all key on the same IDs.
- **Body hard-wrapped at 72 columns.** This is the entire mobile fix:
  unwrapped paragraphs render as horizontal-scroll walls in every git
  client; wrapped text reads like prose everywhere. Short paragraphs,
  blank line between — one idea per paragraph, journal cadence.
- **What shipped → why / what was decided → verification**, in that
  order. The *decided* part carries the §5 principle at commit
  altitude: name the rejected alternative and the reason ("sync not
  copy — one retention policy; unbounded growth was the rejected
  alternative"), because that sentence is exactly what recall must
  surface to stop a future editor "fixing" the deviation.
- **Trailers last** (Co-Authored-By etc.); the ingester strips them.

The test before pushing: *could this message stand as the only record
of the session?* Since §59, it usually is.

## 8. Check the artifact, not the proxy (added 2026-08-22)

The dominant failure mode observed in a full working session — for the agent
and for the system alike — is **inferring state from a signal about a thing
rather than checking the thing**. It is seductive because the proxy is always
the cheaper read, and it fails silently: the output is a confident wrong
answer, not an error.

Six instances from 2026-08-22, all the assistant's:

| read | concluded | actual |
|---|---|---|
| tail of `[RateLimit]` lines | "stuck" | mid-deliberation, paced at 900s |
| 4h of monitor silence | "nothing happening" | monitor tailing a dead job's log |
| task rows `done`, empty `result_summary` | "no work built" | work was in `.staged/`; found by reading files |
| no permission prompts | "allowlist works" | two rules silently skipped as invalid |
| `tools["x"] = f` present | "tool available" | inside a gate that never opens in that state |
| "heartbeat check is broken" | "watchdog won't resubmit" | it did; two pipelines raced one DB |

Each wrong conclusion became the premise of the next, which is how a
diagnosis needed four published revisions
(`docs/audit/PLAN_CHILD_RECONCILIATION.md`) before it was right.

### The symmetry (cf. §6)

This is not merely an agent-hygiene note. It is the system's own core defect,
in its own domain:

- a plan-child marked `done` because a cycle *ran*, not because work
  succeeded (`run_cognitive.py:1029`, fixed in `ce43c32`)
- four destinations left `paused` while their deliverables had shipped
- the consolidator's own unprompted description of the failure store:
  *"inert with an empty store that looks healthy"*

Same error, two levels. And notably the system beat the assistant at it three
times in one afternoon — it verified `.staged/` by reading the files, caught
its own citation pointing at a staged path rather than live, and spotted that
its substrate was mid-mutation — while the assistant was reasoning from
database state.

### The practice

**Name the artifact.** Before reporting done / working / broken, say what was
checked: file read, query run, command executed. Evidence that a process is
alive or a log looks a certain way is not evidence about the work.

**Verify writes from a separate process.** A write that reports success and
reads back correctly in the same connection proves nothing here — writes made
while the pipeline holds the DB get reverted.

**Widen filters so failure is loud.** A monitor that only matches the happy
path converts "not watching" into "all calm." Silence must never be the same
observation as health.

**Registration is not reachability.** Assert position relative to the gate,
not presence in the file.

**Never truncate a search you are using to prove absence (added 2026-09-11).**
The most consequential wrong claim of the 2026-09 audit series — that three
task statuses had no writer anywhere in the tree — came from one pipe:

```
grep -rn "'paused'" --include=*.py . | grep -v ... | head -8
```

`handler.py:718` is line **24** of that output. Two of the three statuses
had live writers on routine paths in an entry-point module, and the same
`head -8` hid both. Eight lines were read as the whole answer, and the
finding was published, annotated into the source files, and acted on before
a live database contradicted it.

The asymmetry is the point. When a search is looking for *a* hit, truncation
is harmless — you found one. When it is establishing that there are *no*
hits, the omitted tail is precisely the evidence, so `head` does not shorten
the answer, it fabricates one. The rule: **an absence claim must come from
a complete result — pipe to `wc -l` first, or `sort | uniq -c`, or read all
of it.** If the output is too long to read, that is information about the
claim, not permission to sample it.

The same shape produced the other misses in that series: a status marker read
for the state of the code, a stale local ref read for the state of the
remote, dead module names read for the state of a subsystem. Every one is a
cheap proxy standing in for the thing, and the absence case is the one where
the substitution is invisible — nothing looks wrong about an empty result.

The operational specifics — which files, which commands, which traps — live
in `CLAUDE.md`, which loads automatically. This section is the reasoning
behind them.

## 9. Every state needs an exit, a record, and one door (added 2026-09-10)

`resume_goal` took three commits to land, and the shape of those three is
the lesson:

- `e7ee457` — the verb did not exist. "The brainstormer had four tools that
  could stop work — `pause_goal`, `mark_goal_done`, `retire_task`,
  `update_goal_priority` — and none that could start it again." The live DB
  held 25 paused goals and 0 active; the system idled for an hour beside a
  backlog it was structurally forbidden to reopen.
- `afabb91` — the verb existed but was unreachable. It was registered inside
  the structural-claim gate, which only opens for cycles dispatched off a
  drift flag raised on an *active destination*. With zero active
  destinations, no such flag can exist. "The escape hatch was locked inside
  the room it was built to open."
- `a9a2d6d` — the verb was reachable but no cycle ran. The idle branch fell
  through to `time.sleep()` without firing a brainstormer cycle at all.
  "Given a blank slate and full authority it deadlocked, and the deadlock
  looked exactly like healthy idle."

`docs/audit/PROMOTION_LEDGER_FINDINGS.md` found the same class from two
other directions: a record terminalized and garbage-collected in one atomic
write, so the state "never existed in any persisted ledger state a human
could read" (#36); and promotion driven by the presence of a file in
`.staged/` while the ledger that is supposed to govern promotion is never
consulted (#34).

Three shapes, one defect: **the state machine is not the thing that
actually governs state.**

### The practice

Introducing a status value, or a verb that sets one, means writing down
before the code:

1. **Every transition in and out**, with the verb for each. A state with
   entries and no exit is a ratchet; name it or close it.
2. **Reachability from the state the verb repairs.** Registration is not
   availability (§8). The test is not "is the tool in the dict" but "can a
   cycle that reaches this tool be dispatched *while the system is in the
   state the tool exists to fix*."
3. **Observability after the fact.** A transition that leaves no readable
   trace did not happen, as far as anyone can tell. Terminal states are the
   dangerous case: check that the record survives its own terminalization.
4. **One door.** If a state can be changed by a path that bypasses the
   verbs — a shell script, a direct UPDATE, a file-presence sweep — then
   the verbs are decoration.

**A deliberate one-way transition is fine, and must say so where it is
made.** This is §5 at the state machine. Two of them passed the audit
because they are annotated in place: `conclude_deliberation` carries "one
terminal state by design (spec §3)" in its docstring, and `resume_goal`
refuses a `done` goal with a reason and an alternative — "Reopening a
closed goal is a different decision — create a new goal or raise it with
Jason." An unannotated terminal state is indistinguishable from an
oversight, and will eventually be read as one.

**Reachability asymmetry runs one way.** Where an entry verb is gated,
its exit verb should be gated no more tightly — ideally less. `pause_goal`
sits behind the structural claim; `resume_goal` is ungated. That ordering
is what `afabb91` bought, and it is the ordering to preserve.

**Worked example, from the day this section was written.** Wiring
`goals.py` into the consolidation pass (`3981e5a`) gave every goal an
automatic `NULL → failure_state='failed'` transition. `db.reset_goal_failure`
existed and had existed all along — and nothing called it, so the new
transition was one-way the moment it shipped. Clause 1 was satisfied (a
reversal verb exists) and clause 2 was not (nothing reaches it), which is
the distinction the clause is for. Closed in `b51ce23` by making the scan
clear as well as mark. Two details generalise: the clearing path must not
inherit the marking path's scope filter — restricting clears to `active`
goals would have frozen paused ones, the same ratchet one level down — and
both directions must share one rule evaluation, or they disagree and the
system oscillates between marking and clearing forever. **A two-way lane is
two halves of one decision; splitting them across two functions is how they
drift.**

**The class is not ours, and not a disease of long-running systems.**
`writeup/RELATED_SYSTEMS.md` §6.3 and §8d found two vendors documenting it
in their own troubleshooting pages. OpenHands, on event automations:
*"automations will appear to work (manual triggers succeed) but GitHub
events will silently never arrive."* Claude Code, on routines: *"A green
status in the run list means the session started and exited without an
infrastructure error. It does not mean the task in your prompt
succeeded."* Both are triggered, ephemeral systems with none of the
continuity or accumulation this project otherwise blames for the failure
— which is what disciplines the claim. In the survey's own words:
sensor-silencing is "not a disease of *long-running* agents specifically,
it is a disease of *systems whose only evidence of working is that
nothing complained.*"

That is clause 3 stated from the outside, and the reason it is a clause
and not a nicety. A transition whose only evidence is that nothing
complained has the same standing as `#36`'s record that was written and
deleted in one transaction: none. (cf. §8, of which this is the
state-machine case, and §6 on the symmetry.)

## 10. A stated number is a hypothesis, not a constraint (added 2026-09-10)

The entire 1a.5 accommodation package — step budgets, walltime buffers,
watchdog timeouts, and a `max_steps` cut from 30 to 12 — rested on the
premise that K2.6 internal deliberation ran 5–15 minutes per call.
Measured across 1,266 calls: **2.0 s median, 5.7 s mean, 66.4 s worst**
(`STAGE_1_FAILURE_AUDIT.md` §H.1). Off by roughly two orders of magnitude,
and it was the root of most findings in that section.

The instrumentation that falsified it shipped *inside the same package*
(1a.5 item 4). The measurement was not omitted. It was mis-ordered: the
accommodation was built first and measured after, so a number that could
have been checked in one run instead became a design constraint carried
through a config change, a prompt rewrite, and a watchdog timeout. The
`max_steps` history — 30 → 12 → 30 → 40, now recorded as a comment at
`prompts/brainstormer.yaml:21` — is the cost, paid in full.

### The practice

**A numeric premise stated in a task — latency, rate, size, frequency —
gets measured before anything is sized against it, not after.** Where the
measurement is expensive enough that this would block, ship the
accommodation *behind the number* rather than around it: a knob with the
assumption as its default and a note naming the assumption, so falsifying
it later is a config change and not an archaeology project.

The premise is the input this project cannot check from the inside. Code
can be read; the outside world has to be measured. §9 is the audit for what
the machine forgets to ask; this is the audit for what we both assume.

## 11. Scale posture: what a better model retires, and what it turns against (added 2026-09-24)

OPEN_ITEMS #27, Jason, 2026-08-12, after the Dario/Demis timeline
interviews: **which parts of this project survive if the constraints it
was designed around dissolve?** Here that is not hypothetical. The base
model has changed under the code three times — K2.5 → K2.6 → Kimi-K3 →
GLM-5.3 (#53) — and the code still carries accommodations sized to the
first two (`agents.py:1350`, `run_cognitive.py:92`).

#27 proposed two buckets, scale-fragile and scale-invariant. Sorting the
code into them turned up a split inside "fragile" that matters more than
the line between the two:

1. **Retires quietly.** The compensation fires only on a mistake, so it
   goes silent once the model stops making the mistake: a nudge on a
   malformed finish, a JSON repair, a keyword grader that a good message
   never trips. Leaving it in costs almost nothing.
2. **Turns against a better model (friction).** The compensation binds
   on a schedule or a size, whatever the model is doing: it truncates,
   caps, forces a phase change, or sizes work to the old model's limits.
   The better the model, the more it gives up. A prompt-level constraint
   gets *more* binding as models improve, not less, because a model that
   follows instructions well obeys a stale budget faithfully.
3. **Invariant.** Needed as much or more by a better model: grounding,
   governance, Jason's contract, and information the model cannot author
   for itself.

### The test that sorts them

Ask what the mechanism keys on.

- **World state the agent cannot author** — a file exists, a probe ran,
  a test passed, the failed set changed, the clock moved. Invariant. This
  is GROUNDING Law 1 applied to the mechanism itself.
- **A proxy for the model's competence** — a step count, a message
  count, a character count, a keyword count. Fragile. One more question
  decides which kind: *does it bind a cycle that is going well?* A proxy
  that fires only on bad output retires quietly. A proxy that fires on a
  schedule (the step-28 phase nudge, the 10-message window, the 80K
  flush) binds the good cycle and the bad one alike. That is friction.

Three refinements the sort needed:

- **A contract can be invariant while its grader is not.** The altitude
  gate (`locutus.py:117`) and the F4 gate (`agents.py:1708`) enforce
  invariant contracts — housekeeping never reaches Jason; a worker is
  handed the decisions, not just the task — through keyword graders.
  Both already annotate their Goodhart risk. Sort the halves separately:
  keep the contract, expect the grader to retire.
- **Some things look fragile and are not.** The dampers
  (`run_cognitive.py:79-120`) key on an *unchanged* failed set, flag set,
  or leaf set, which is world state, and they bound what the scheduler
  dispatches rather than what the model decides. The senses supply facts
  no model knows unless told. Memory outlasts any context window over
  months, and the store is the identity #18 protects. What is fragile in
  these is the *number* (a cooldown, a char cap, a top-k), not the
  function.
- **Substrate-bound is a different axis.** The rate-limiter pools,
  per-model concurrency, `MAX_NONSTREAMING_TOKENS`, and
  `DELIBERATION_PACE_S` bend to ARC's terms, not to model capability.
  They move when the lease changes (#18), not when the model improves,
  and are left out of the table.

### The table

Ranked within each class by how much a good cycle loses to it. "Swap
check" is the reading that confirms a change after the next boot.

**Corrected 2026-09-24 (Jason).** This paragraph first said a friction
row is resized only on this project's own measurement. That was
stricter than §10, which ships an accommodation *behind* a number (a
knob, with the assumption as its default) when measuring first would
block. The labs and independent evaluators publish data continuously:
model cards, long-context evals, agentic step-count and time-horizon
results. It rarely measures exactly what this system does, but it is
evidence the project did not author, and it is a legitimate prior for
a new number. So:

- **Set the new number from the best published evidence**, and name
  the source at the site (§5).
- **Ship it behind a knob**, with the old value one env var away.
- **Confirm it with the swap check** after the next boot, and correct
  the number if the reading disagrees.

What stays ruled out is a change with no evidence behind it ("the new
model is smarter") and a change with no way back. Two cautions when
reading vendor numbers. An advertised context window is not the context
a model uses well, so prefer an independent long-context eval to the
model card. And no lab publishes ARC's serving latency or concurrency,
which is what F2's original rationale was about.

**Friction — resize or remove, on the best evidence available.** Dead
weight is cheap to carry; friction is paid by the good cycles too, so
these rows are the ones that need action after a swap.

| # | Mechanism | Site | Why it binds a good model | Swap check |
|---|---|---|---|---|
| F1 | Worker 30-step hard cap, and the brainstormer's "budget test" that decomposes to ~8 substantive actions per task | `prompts/worker.yaml:20`, `prompts/brainstormer.yaml:650-661` | Sizes the whole task tree to the weakest seat. Finer trees mean more brainstormer cycles and more hand-offs, and the hand-off is where context is lost — the loss the F4 gate exists to police. | Rate of `tasks.result_summary LIKE '(Worker hit step limit%'`. Falling toward zero: raise the cap and loosen the budget test together. |
| F2 | Brainstormer history window: last 10 messages kept, each user message cut at 8,000 chars | `agents.py:1350-1403` | Each step adds a reply and an observation, so ten messages is about the last five steps. The decision phase (steps 36-40) cannot see the exploration it is deciding on except through what it wrote down. The site's own comment gives the reason: K2.5/K2.6 latency. GLM-5.3 serves 128k context, DeepSeek-V4.1-Flash 1M. | Unmeasured: nothing counts elided messages. Add that counter to `cycle_summary` before resizing. |
| F3 | Fixed four-phase rhythm: "END OF PHASE" injected at steps 5, 28 and 35; decide forced at 39-40 | `agents.py:1508-1546`, `prompts/brainstormer.yaml:21-31` | Tells every cycle that reaches step 28 to stop exploring, whether or not the exploration is done, and cuts off any problem that needs more than 40 steps. #24.2(b) found most thin contexts came from step-40 forced decisions. | Share of non-structural `cycle_summary` rows with `steps_used = 40`; `grep 'Brainstormer hit step limit'`. |
| F4 | Structural 80K soft cap: wind-down nudge at 65%, force-flush at 100% | `agents.py:1486-1600`, `prompts/brainstormer.yaml:1190-1200` | One number for every window: 80K is 62% of GLM-5.3's and 8% of DeepSeek-V4.1-Flash's. | Share of structural rows with `max_pct_80k >= 100`; `grep 'Structural cycle force-flush'`. |
| F5 | Context budget shown as 8,000 tokens, with `forget` / `summarize_and_replace` and a pin cap of 8 entries | `context.py:45,233`; `run_cognitive.py:774` passes no budget; `db.pin_memory` | Display only: every consumer of `get_remaining_tokens` reports it and none trims on it. But the model sees "Budget remaining" against 8K and is taught to "drop a context section to free tokens" (`prompts/brainstormer.yaml:807-834`), so a faithful model spends steps discarding context it had room for. #16's negative budgets are this number. | None needed to act: size it from the served model's window, or stop displaying it, before #16 is diagnosed. |
| F6 | Walltime buffer: no brainstormer cycle starts with <105 min left | `run_cognitive.py:92-96`, `:1724` | Sized to "K2.6 brainstormer cycles can run 60-90 min", a premise whose per-call basis §10 already falsified. No brainstorming in the last ~3.6% of the default 48h walltime. | p99 of `cycle_summary.wall_seconds`; buffer = that plus margin. |

**Retires quietly — keep, count firings after each swap, delete at
zero.**

| # | Mechanism | Site | Note |
|---|---|---|---|
| R1 | Keyword graders: F4 context elements (≥2 of 5), altitude markers (≥2) | `agents.py:260-323`, `locutus.py:117-160` | Only the grader retires; the contract is invariant. F4's forced-path refusal ("no task beats a thin task") rests on 631401's step-limit deaths, so it moves with F1. A refusal rate that persists means read samples, not delete. |
| R2 | "DO NOT send it. You already said it." | `prompts/brainstormer.yaml:73-79` | In enforce mode the Locutus dedup gate covers the same failure at the actuator: a send with Jaccard ≥ 0.6 to a recent one collapses into the living draft (`locutus.py:690-715`). Outside the gate's exemptions (replies, an active conversation), the prompt copy is the say-so half of a rule that has a gate. |
| R3 | Stuck-iteration ladder: ≥4 → `switch_project`, or deep research then `needs_human` | `prompts/brainstormer.yaml:524-543` | Prescribes a response only once stuck, so it binds only when things are already going badly. |
| R4 | Reviewer incomplete-finish nudge; tolerant JSON parsing | `agents.py:1266-1276`; `locutus.py:1301` | Fire only on malformed output. |
| R5 | Deliberation delta discipline: 3 `no_delta` entries → pivot-or-converge warning | `run_cognitive.py:3310` | Advisory. The journal it rides on is invariant. |
| R6 | Classifier fast path | `run_cognitive.py:152` | Already demoted to the fallback behind Locutus inbound (LOCUTUS_SPEC, Phase 2). |
| R7 | The Locutus / brainstormer seat split | LOCUTUS_SPEC §1 | Context economics only — "on a ≥1M-token model you would collapse them". Retires by merge, and was built for it (no private state). The door, the altitude contract, and the living draft inside it are invariant and survive the merge. |

**Mixed — the function is invariant, the number was sized to a model.**

| Mechanism | Site | Keep | Resize |
|---|---|---|---|
| Re-strategize, structural-flag and stale-leaf dampers | `run_cognitive.py:79-120` | Keyed on an unchanged set: re-litigating nothing new is waste for any model | The 2h / 1h / 6h windows |
| Scratchpad cap | `run_cognitive.py:1830`, `db.py:3864` | A forced synthesis the next cycle can resume from (DELIBERATION_SPEC §1) | Nothing. **Corrected 2026-09-24:** the 8,000 chars is not a model-sized number. Briefing §16.4 set it as *the* forcing function for distillation — "do not soften it without re-deriving the substitute pressure" — so it is invariant as it stands. |
| Memory retrieval | `context._auto_retrieve_memories` | The goal-tagged, lineage-first store | `limit=10` and the section sizes |

**Invariant — these carry the project.**

- **Grounding at the actuator.** The done-gate (`db.update_goal_status`),
  the reviewer probe floor (`agents.py:1280`), drift sensors an actuator
  cannot silence, stuck/idle actuation. 618486 closed goals to clear its
  own drift flags. That is specification gaming, and a more capable
  model games better.
- **Self-modification governance.** The write guard, staging,
  promote-and-confirm, the ledger, `confirm_on_boot`. #29's claim stands:
  a system that can edit itself edits away its sensors unless it cannot.
- **Information the model cannot author.** The senses (MESSAGE_TIMING,
  COST_SENSE, MEMORY_FRESHNESS, OUTCOME_SENSE, FAILURE_MEMORY), VITALS'
  counters, provenance and origin headers, and `git_ingest`, which
  carries decisions made in sessions, outside any cycle.
- **Identity in the data.** The goal DAG with falsifiable
  `done_condition`s, kind transitions, append-only journals, and the
  model-family table (`agents.py:113`) that makes the model a lease.
- **Jason's contract.** The send door and quiet hours, the altitude
  contract, one living draft. LOCUTUS_SPEC §1: "The interface is a stable
  contract; capability grows underneath it."

### The overhaul, 2026-09-24 (OPEN_ITEMS #56)

All six friction rows moved the same day. Each new number comes from the
best evidence available and ships behind a knob with the old value one
env var away. #55 confirms or corrects it on ARC.

| Row | Now | Evidence for the new number | Old value back with |
|---|---|---|---|
| F1 | Worker cap 60; the budget test reads the cap (`@@WORKER_MAX_STEPS@@`, ~16 actions); worker history pruned to the soft cap | 631401's 45% step-limit deaths at 30; GLM-5.3's vendor agentic evals run hundreds of turns | `LEVIATHAN_MAX_STEPS_WORKER=30` |
| F2 | History kept up to the soft cap minus the system prompt and manifest, pruned to 60% of that when over | Served windows (ARC PDF); a sliding window rewrites the prompt prefix every step | `LEVIATHAN_CONTEXT_SIZING=legacy` |
| F3 | Brainstormer cap 60; phases paced by the model; one converge notice with an eighth left, then the final-step notice | #24.2(b)'s forced step-40 decisions | `LEVIATHAN_STEP_RHYTHM=fixed` + `LEVIATHAN_MAX_STEPS_BRAINSTORMER=40` |
| F4 | Soft cap = min(0.75 × served window, 256K): 96K on GLM-5.3 and gpt-oss-120b, 256K on DeepSeek-V4.1-Flash | Served windows; RULER (2024) and 2026 reports that usable context trails advertised; vendor evals at 200K-400K | `LEVIATHAN_CONTEXT_SIZING=legacy` or `LEVIATHAN_PROMPT_SOFT_CAP_TOKENS=80000` |
| F5 | Displayed budget = a quarter of the soft cap: 24K on GLM-5.3 | Makes the displayed number true; no code trims on it | `LEVIATHAN_CONTEXT_SIZING=legacy` |
| F6 | Buffer = max(p99 of the last 200 cycles, longest of the last 20) × 1.25 + 5 min, clamped to [30 min, 4 h]; 105 min until 20 rows exist | This system's own `cycle_summary.wall_seconds` | `LEVIATHAN_CYCLE_WALLTIME_BUFFER_S=6300` |

Two things about the evidence. The served windows are primary: Jason's
PDF of ARC's docs, already the source of the model table. Everything
else is search-level, because the sandbox's egress policy blocked
arxiv.org, huggingface.co, docs.z.ai and docs.arc.vt.edu. Z.AI documents
GLM-5.3 at 1M tokens natively; if ARC serves more than the 128K in the
PDF, `_FAMILY_CONTEXT_TOKENS` is the one line to change.

**Found while replacing F2: the brainstormer never saw most of its
context.** The old pruner capped every user-role message at 8,000 chars,
and `messages[1]` is a user-role message. In a normal cycle it holds the
whole context manifest, so every normal cycle was cut to its first 8,000
chars before the first call. That keeps the goal context and the
scratchpad. Jason's new messages, project state and retrieved memories
sit further down. The pruner's docstring said "always preserves
messages[1]". Structural cycles escaped only because they re-render
`messages[1]` after pruning. Verified by running the old function on a
40,000-char manifest (7,981 chars came out) and by a new end-to-end test
that fails against it. How much this cost in live cycles is unmeasured.
#16 puts manifests at 8.7K-10.3K tokens, roughly 35-41K chars, which
would mean about a fifth of the context got through. The legacy switch
restores the old window, not this truncation.

It is §8's error, in the code: `messages[1]` was *registered* in the
prompt and never *reached* the model. The pruner shipped in sub-stage
1a.5, the K2.6 accommodation package §10 is about (briefing, "1a.5 items
1-5 shipped"). No document in the repo records the truncation being
noticed: every `.md` was searched for its marker and for the cap. Nothing
would have caught it. The `[PromptSize]` line reported the truncated
size as the prompt size, and the manifest index listed sections the
model never saw.

### The open queue, sorted

| Posture | Items |
|---|---|
| Invariant | 1, 2, 8, 9, 10, 11, 15, 18, 19, 22, 23, 25, 26, 29, 34, 35, 36, 37, 38, 39, 40, 41, 52 |
| Mixed | 4 (the store is invariant; (c)'s edge judgment improves with the model), 24 (the findability standard is invariant; 24.2's grader is R1) |
| Friction | 16 — changes shape once F5 is sized to the window *(closed by #56: see the done-log)* |
| Exposed | 28 — thesis A1, below. #8 and #22 are A1's instruments, so how their results are read is exposed with it. |
| Instrument | 14 — cross-family runs are how the swap checks and the lift measurement get run |
| Substrate (#18's axis) | 54 |
| Not a model question | 12, 18a, 44, 47, 48 |

### What this does to the thesis (#28)

A1 (`writeup/PRELIM_SKELETON.md` §1) claims a weaker model, given time
and structure, *approaches* a stronger model's single-pass quality. As
stated, that is a gap-closing claim, and at the level of the thesis a
gap-closing claim retires quietly: each release shrinks the gap it
measures, and the result dates. The invariant form of the same claim is
**lift** — structure, time and grounding add decision quality *on top
of* whichever model is best, and the lift holds or grows across
generations. Chapter 8's arms A-D cannot tell those two apart. One more
arm can: the strong model *with* the machinery. It is recorded as a
proposal in PRELIM_SKELETON §3. Whether A1 is restated is Jason's call
(§5 item 1 there); this section only names the exposure.

**Decided the same day:** A1 retired rather than restated as lift
(PRELIM_SKELETON §1a has the reasons). The skeleton is rewritten around
the grounding claims (C1–C4). Then Jason turned this section's test on
the new thesis: a claim that agents fool themselves is a disposition,
and dispositions get trained out. `docs/audit/INCIDENT_CAUSE_CLASSIFICATION.md`
sorted the record by cause. 23 of 35 system incidents would have
happened with a better model in every seat, and 2 were the model alone.
So the thesis now rests on signals failing silently, the invariant
part, and treats the model-caused part as what retires. It is this
section's three-class sort applied to failures instead of mechanisms.

### The practice

1. **A compensation ships labeled.** Where a mechanism exists because of
   the current model, say so at the site: the number, the model it was
   sized against, and the reading that would retire it. That is §5 and
   §10 together. The precedents are partial: LOCUTUS_SPEC's re-mergeable
   note has all three parts; the pruning comment at `agents.py:1350`
   names K2.5/K2.6 but no retirement condition; the `max_steps` history
   at `prompts/brainstormer.yaml:21` records the cost of not having one.
2. **Every model swap runs the swap checks.** Without them, the old
   model's constraints go on governing the new one, as the K2.6-era
   numbers went on governing Kimi-K3. The next one is due now: #53 made GLM-5.3 the
   default and has not deployed (#55).
3. **When a gate enforces a rule, retire the prompt's copy.** The
   brainstormer prompt (1,295 lines) is where compensations are cheapest
   to add and read most literally. A rule enforced at the actuator does
   not also need to be asked for; R2 is the example.
