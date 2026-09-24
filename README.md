# Leviathan

*The edited-in-place orientation document: what this project is, how it is
put together, and where everything else lives. If you are new here — human
or Claude session — this file and `OPEN_ITEMS.md` are the two things to
read before touching anything. Maintenance discipline: this file changes
only when the **architecture** changes (a new lane, a new gate class, a new
subsystem, a moved responsibility) — never to record per-session state.
Live state belongs in `OPEN_ITEMS.md`; history belongs in the done-log,
the spec progress logs, and the commit messages (ENGINEERING_PRACTICE §7).*

## What Leviathan is

Leviathan is built to be **a singular entity that remembers everything and
can reason across all of Jason's projects and life**. Its goal DAG is
rooted in Jason's goals — research direction, career arcs, deadlines,
preferences — and every system-level goal exists because it serves
something further up the tree that Jason cares about. When Jason talks to
it, he is talking to the same entity that has been thinking about his work
for weeks, not a fresh instance.

Concretely: an autonomous multi-agent cognitive pipeline running as a
Slurm job on ARC (Virginia Tech's research computing cluster), talking to
Jason over Matrix, persisting everything in SQLite. One base model family
at a time (GLM-5.3 by default since #53, served OpenAI-compatible on ARC)
plays every seat; a "role" is context + tools + objective, not a
different mind. Standing design discipline: identity lives in the data,
nothing model-family- or ARC-specific is load-bearing (the substrate is
a lease, not a home — OPEN_ITEMS #18). Every number sized to a model —
prompt soft cap, context budget, history window — derives from the
served window in `agents._FAMILY_CONTEXT_TOKENS`, so a model swap
resizes them (ENGINEERING_PRACTICE §11).

## The architecture at altitude

**The seats** (all `AgentRunner` over the same weights, per-role
model/temperature in `agents.py` + `prompts/*.yaml`):

- **Brainstormer** — plans, decides, decomposes; the only seat with the
  full tool surface. Runs explore→decide cycles with a step budget.
- **Worker** — executes leaf tasks (bash, staged edits); writes are
  guarded (worker-tier write guard; live pipeline files are canon,
  `.staged/` is the sandbox).
- **Reviewer** — critiques task results with **read-only bash**; a pass
  mechanically requires having probed the world (an unverified pass is
  refused and recorded).
- **Consolidator** — distills episodic activity into semantic
  `memory_entries` (goal-tagged), emits drift flags.
- **Scouts / classifier** — bounded research fan-out; a fast-path
  classifier routes inbound messages.
- **Locutus** — the system's voice (`locutus.py`, LOCUTUS_SPEC). Every
  Jason-facing send passes its door (quiet hours 20:00–09:00 + voice-set
  availability), its salience gate (altitude + dedup — internal
  housekeeping never reaches Jason), and its single living draft (held
  content is one revised draft, never a queue). Also owns the 3-day
  progress report (`report_digest.py`).

**The graph** — two coupled structures (reviewed in `GOAL_DAG_REVIEW.md`):

- The **goal DAG**: `goals` (kind = destination/direction; destinations
  carry a falsifiable `done_condition`, directions are tracked and never
  closable) linked by `contributes_to`/`requires` edges. Kind has exactly
  one sanctioned writer and an append-only transition record
  (KIND_RECLASSIFICATION_SPEC).
- The **task tree**: `tasks.parent_id`; roots are projects; leaves are
  the executable unit. **One active root at a time** — this is the
  scheduler's core invariant.

**The lanes** (the main loop in `run_cognitive.py`):

- **Project lane** — services the active root: leaf execution (with a
  stale-leaf confirmation gate), decomposition, re-strategize (damped).
- **Structural lane** — budgeted, claim-CAS'd cycles that tend the goal
  DAG itself (drift flags, `decomposition_status='needed'`); its terminal
  modes are routed or refused loudly, never silently dropped.
- **Deliberation lane** — paced multi-cycle reasoning on named questions,
  with an append-only journal per deliberation and a conclude step whose
  report is the deliverable.

**The governing idea — grounding** (GROUNDING_SPEC; the audits enforce
it): the system must not be able to talk itself into believing its own
claims. Five laws: (1) anchor on evidence the agent can't author;
(2) check at the actuator; (3) an actuator must never silence a sensor
without achieving the goal; (4) every claim carries its evidence;
(5) stuck/idle must actuate. In practice this is a family of mechanical
gates, all on one `enforce|warn|off` ramp keyed to `LEVIATHAN_DONE_GATE`:
the done-gate (goal and project close), the F4 decomposition-context
gate, the salience gate, the write guard, the stale-leaf gate, the
reviewer probe floor, and promote-and-confirm for self-modification.
Where code deliberately deviates from what a fresh competent editor would
write, the decision is annotated at the site (ENGINEERING_PRACTICE §5).

**Memory**: `memory_entries` (consolidator-distilled, goal-tagged,
lineage-first retrieval), boot-time git-log ingest (`git_ingest.py` —
commit messages are a first-class design-decision channel), per-goal
scratchpads, deliberation journals, and origin headers
(`Leviathan-Origin:`) that make out-of-git artifacts citable
(`provenance.py`). Backups run hourly with an optional rclone offsite
leg.

## Documentation map

| Role | File(s) |
|---|---|
| **The queue** (live state — start here) | `OPEN_ITEMS.md` |
| Current redeploy sheet / permanent process | `DEPLOY_NEXT.md` / `RELAUNCH_RUNBOOK.md` |
| Subsystem designs | `GROUNDING_SPEC.md`, `LOCUTUS_SPEC.md`, `DELIBERATION_SPEC.md`, `MESSAGE_TIMING_SPEC.md`, `KIND_RECLASSIFICATION_SPEC.md`, `VITALS_SPEC.md`, `OUTCOME_SENSE_SPEC.md`, `COST_SENSE_SPEC.md`, `MEMORY_FRESHNESS_SPEC.md`, `FAILURE_MEMORY_SPEC.md`, `SELF_MOD_GOVERNANCE_SPEC.md`, `PROMOTE_CONFIRM_MVP_SPEC.md` |
| Audits & reviews | `GROUNDING_AUDIT.md`, `STAGE_1_FAILURE_AUDIT.md`, `GOAL_DAG_REVIEW.md`, `INCIDENT_REPORT.md` |
| Methodology | `ENGINEERING_PRACTICE.md` |
| Research writeup track (paper / dissertation / portfolio) | `writeup/` — starts with `writeup/PRELIM_SKELETON.md` |
| **History** (append-only, closed as primary record at §59) | `Leviathan_v2.3_Stage1_Briefing.md` — read only the §§ your work cross-references, never end-to-end |
| Ops env reference | `docs/ENVIRONMENT_CONFIGURATION.md`, `docs/MATRIX_ROUTING.md` |

Code map, briefly: `run_cognitive.py` (main loop + lanes), `agents.py`
(runners, schemas, API), `handler.py` (decide-mode actuators), `db.py`
(schema + all state), `locutus.py` (voice), `context.py` (context
builder), `consolidation.py` (memory + drift), `report_digest.py`,
`git_ingest.py`, `provenance.py`, `backup_db.py`, `watchdog.sh`,
`prompts/` (per-role YAML). Tests are the flat `test_*.py` set — every
file is a standalone script; CI (`.github/workflows/offline-suite.yml`)
runs them all on every push. (The flat root is known debt — OPEN_ITEMS
#25 holds the restructure.)

## Working on Leviathan (a new session's contract)

1. **Read `OPEN_ITEMS.md` first.** It is the queue; the handoff summary
   names your items. Follow its discipline: any session that opens or
   closes an item edits that file in the same commit.
2. **Sandbox setup** (Claude Code cloud sessions):
   `pip install pydantic matrix-nio openai` and install the `sqlite3`
   CLI (`apt-get install -y sqlite3`) — without the CLI,
   `test_watchdog_heartbeat.py` silently skips all its checks.
3. **The suite must be green before you push** — run every `test_*.py`;
   CI mirrors exactly that.
4. Develop on the branch your session was given; never push elsewhere.
5. Deploys are **Jason-on-ARC**, never session work. Sessions prepare
   branches and sheets; `DEPLOY_NEXT.md` is the current sheet.
6. Write commit messages to ENGINEERING_PRACTICE §7 — since the journal
   closed, the commit message is usually the session's primary record,
   and the boot ingester reads it into the system's memory.
