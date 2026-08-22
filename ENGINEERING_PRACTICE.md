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

The operational specifics — which files, which commands, which traps — live
in `CLAUDE.md`, which loads automatically. This section is the reasoning
behind them.
