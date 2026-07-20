# Relaunch Runbook

**Current deploy branch: `claude/grounding-part2-directions-g6towd`** — update
this one line when a new branch becomes the deploy target; every step
below says "the deploy branch" and means this.

*Restructured 2026-07-13 (was: branch-v065do runbook, 2026-07-10, which
this supersedes — that branch's commits are fully contained in the
current one). Split into the EVERY-DEPLOY core and the ONE-TIME backlog,
because the two had grown together: half of old Phase 0/1 was
this-deploy-only work that read as a permanent checklist. Completed
one-time items move to the log at the bottom instead of being re-run.
Reformatted 2026-07-16: each step is a heading (so `8b` renders as
itself, not renumbered) and every command is in a fenced block.*

---

## Phase 0 — Every deploy (before anything opens the DB)

### Step 1 · Cancel lingering jobs
`squeue -u j23`, then scancel any lingering cognitive/watchdog job —
**especially the watchdog** (it would resubmit OLD code; it now also
refuses to double a live pipeline, so a stale one just sits). Cancel the
watchdog BEFORE the pipeline.

```bash
squeue -u j23
# scancel <jobid> for each lingering job — watchdog first
```

### Step 2 · Pull the deploy branch
In the live checkout, pull the branch named at the top of this file:

```bash
git fetch origin claude/grounding-part2-directions-g6towd
git checkout claude/grounding-part2-directions-g6towd
git pull
```

### Step 3 · Pre-deploy DB snapshot
BEFORE any script opens the DB (migrations fire on open):

```bash
cp data/cognitive_run.db data/cognitive_run.db.pre.$(date +%s)
```

### Step 4 · Leave the rollback target alone
Leave `~/leviathan_stable` as-is (rollback target = last-known-boots).
Refresh it only after ~48h clean running.

### Step 5 · Check the gate knobs
Check the gate knobs in `.env` are where you want them for THIS boot
(see Phase 3 for the warn→enforce ramp; once enforce has stuck, this
step is a glance).

### Step 6 · Host sanity
Import-check, then run the offline suite. Any failure here: **stop and
fix before booting.**

```bash
python3 -c "import run_cognitive"
python3 test_done_gate.py && python3 test_grounding_fixes.py && \
python3 test_write_guard.py && python3 test_stale_leaf_gate.py && \
python3 test_deliberation.py && python3 test_locutus.py && \
python3 test_rate_limiter.py && python3 test_matrix_device_persistence.py && \
python3 test_watchdog_heartbeat.py && python3 test_direction_drift.py && \
python3 test_structural_terminal_modes.py && \
python3 test_consolidation_goal_tagging.py && \
python3 test_retrieval_lineage_first.py && \
python3 test_goal_graph_audit.py
```

---

## Phase 1 — One-time items for THIS deploy

*(Strike items into the log at the bottom as they're done; don't re-run
them next deploy.)*

### Step 7 · Retroactive done-sweep
The gate only guards future closes; this finds the past ones:

```bash
python3 sweep_ungrounded_done.py
```

Expect the 618486 phantom subtree (goal_11bdd6e5 + parts) in the output.
Jason paused the traps work himself (mem_bc7dd2ca), so paused is the
honest status:

```bash
python3 sweep_ungrounded_done.py --reset-goal goal_11bdd6e5 --to paused --apply
```

Repeat per part-goal the report flags (same command, same `--to paused`).
Any OTHER ungrounded done goal: judge per §54's rule — leave what was
legitimately done elsewhere, reset what is phantom.

*(2026-07-16 note: on the current DB this reports clean — the sweep is
done. It stays here as the should-stay-clean check, not as pending work.)*

### Step 8 · Neutralize the remaining §55 audit root(s)
`task_6ca4083a` was refused by retire_task.py (3 open children:
task_78b4fbbb, task_4061c079, task_dbcada76); `task_248d82f4` unchecked.
Judge per §54's rule first: if the F9-F13 children are still WORTH DOING,
pause the root instead of retiring; if the audit work is superseded, take
the whole open subtree honestly. Dry-run first (it lists every open
descendant), then `--apply`:

```bash
python3 retire_task.py task_6ca4083a --reason "<why>" --include-children
python3 retire_task.py task_6ca4083a --reason "<why>" --include-children --apply
```

Same treatment for `task_248d82f4` if it shows the done-root +
open-children shape.

**Three more roots from job 627421** (the 07-13 warn soak): each at
MAX_REACTIVATIONS, burning a ⏹️ breadcrumb every ~10m forever —
`task_03d97f89`, `task_23b448e7`, `task_f567e586`. Inspect, then judge
each per §54's rule (children still worth doing → pause; superseded →
retire the subtree honestly):

```bash
sqlite3 data/cognitive_run.db "SELECT id, goal, status, reactivation_count FROM tasks WHERE id IN ('task_03d97f89','task_23b448e7','task_f567e586');"
```

*(2026-07-16: `task_6ca4083a` retired with `--include-children` — its
three children were already terminal, so it retired cleanly.)*

### Step 8b · Type the legacy goals (GROUNDING Part 2)
The drift-lane split (directions exempt from stalled/orphan;
served/not-served sensor instead) only engages on goals carrying a
`kind`. Report first, then apply the rule-classified rows (the two
Jason-confirmed directions goal_argmax_jason_r + goal_dc072e53, the
seeded meta-goals, any declared-done_condition destinations):

```bash
python3 backfill_goal_kind.py            # report only
python3 backfill_goal_kind.py --apply    # writes the rule-classified rows
```

Then judge each AMBIGUOUS goal in the report yourself — closable-once on
checkable evidence → **destination**; standing, never closable →
**direction** — and apply per goal. `--set-kind` fills NULL only (never
overwrites):

```bash
python3 backfill_goal_kind.py --set-kind <goal_id> --kind <destination|direction> --apply
```

**The six paused traps-build goals are all destinations** (each names a
concrete artifact — a store, a table, a tool, a gate). Copy-paste to type
them in one go:

```bash
python3 backfill_goal_kind.py --set-kind goal_11bdd6e5 --kind destination --apply   # failure-memory store (parent)
python3 backfill_goal_kind.py --set-kind goal_d7dec3bd --kind destination --apply   # Part 1 — mechanical capture
python3 backfill_goal_kind.py --set-kind goal_46e0f96a --kind destination --apply   # Part 2 — traps store + table
python3 backfill_goal_kind.py --set-kind goal_826cc2ff --kind destination --apply   # Part 3 — trap_query tool
python3 backfill_goal_kind.py --set-kind goal_b042b18f --kind destination --apply   # Part 4 — trap injection gate
python3 backfill_goal_kind.py --set-kind goal_0a4f27b7 --kind destination --apply   # Part 5 — trap_write tool
```

`goal_0947f76a` ("ace SWE-Bench") is also a destination — a checkable
benchmark milestone — that should be edge-linked `contributes_to` the
research direction rather than standing alone. Its deeper framing is
OPEN_ITEMS #20's deliberation workload; type it now only if you want to
commit the destination call before that:

```bash
python3 backfill_goal_kind.py --set-kind goal_0947f76a --kind destination --apply
```

Ambiguous goals left untyped stay destination-shaped for the gates
(status quo), so there is no rush — but the direction lane doesn't
protect them until typed. The only must-do-before-boot is the two
confirmed directions (covered by `--apply` above).

### Step 9 · Availability-override check
Run it with the real path, from the checkout (the old command left `$DB`
undefined and just opened the sqlite CLI):

```bash
sqlite3 data/cognitive_run.db "SELECT * FROM system_state WHERE key LIKE '%avail%';"
```

Pass = empty output OR a timestamp in the PAST — locutus honors the
override only while it's in the future; the row outlives the effect, so
expired residue is normal (seen 2026-07-16). Only an unintended FUTURE
timestamp needs clearing.

---

## Phase 2 — Boot (every deploy)

### Step 10 · Foreground smoke
Export `.env` into the shell first (run_cognitive.py does NOT read `.env`
itself) and make sure `MINI_DB_PATH` is set ABSOLUTELY in `.env` — the
2026-07-16 deploy showed a smoke without it creating and booting a fresh
empty DB in the CWD (looked healthy, validated nothing DB-side). Then:

```bash
grep -q '^MINI_DB_PATH=' .env || echo "MINI_DB_PATH=$PWD/data/cognitive_run.db" >> .env
set -a; source .env; set +a
python3 run_cognitive.py
```
Fresh-DB migration lines (`added reactivation_count` / `added goal_id` /
`built messages_fts`) during a smoke = you are on a wrong/empty DB; stop.

Watch for, in order:

- **Migration lines.** Part 2's `goal_drift_flags` CHECK rebuild fires
  the FIRST time new-branch code opens the DB — normally Phase 1 step 8b
  (backfill_goal_kind.py opens via MiniDatabase), not this boot. Expected
  exactly once, wherever it appears; this is why step 3's snapshot
  precedes every Phase 1 script.
- **Matrix connect** showing `(device: ... (reused))`. Job 627421 was the
  first post-fix boot and minted device `DqR4hgZiiC`; from now on
  `(reused)` with that id is the pass condition. A `(NEW device)` on
  anything but that first boot means device persistence is broken.
- **Startup ping** into the room.
- **Boot structural drain.** May dispatch up to 2 last structural cycles
  on the leftover direction stalled-flags — the drain runs before the
  first consolidator pass, and the pass is what clears legacy flags on
  newly-typed directions. One last pair at boot is fine; direction cycles
  recurring *after* the first consolidator pass are not.

Clean → Ctrl-C.

### Step 11 · Submit + tail

```bash
sbatch run_cognitive.sh
tail -f logs/cognitive-<jobid>.log
```

### Step 12 · First-hour health checklist
- `[DONE_GATE:warn]` lines (while warn) — each is a close the gate WOULD
  have refused; read each one.
- `[CREATION_GATE:warn]` lines — should trend to zero within cycles.
- `[WRITE_GUARD]` blocks — should be ZERO; any hit is an incident
  prevented or a false positive to review.
- 🕰️ stale-leaf lines — held leaves + at most one confirmation cycle per
  6h per unchanged set.
- 🧭 direction lane (after step 8b): the standing stalled flags on
  argmax/dc072e53 clear on the FIRST consolidator pass; hourly
  🚩-structural cycles on direction goals should be GONE; expect at most
  one `[DIRECTION_UNSERVED]` post-mortem per direction per 14d.
  Direction-flagged structural cycles still firing = the split didn't
  engage — check the goals actually carry `kind='direction'`.
- `[STRUCTURAL_DROP]` lines — each is a structural cycle that ended on a
  project/task decide-mode the lane can't actuate (job 627421 dropped 10
  of these silently; now they're loud + chronicled). Occasional is fine;
  the same mode dropping repeatedly means the model wants a verb the lane
  doesn't have (OPEN_ITEMS #19).
- The §53 list still applies: `[RateLimit]` in_flight ≤ 10, no 429s, no
  "Section not found", `[RetrievalPath]` noted for Opus.

### Step 13 · Backup restore drill
Within the first hour:

```bash
python3 verify_backup.py
```

### Step 14 · Start the watchdog
**Only when healthy** — NEVER earlier (crash-loop). The watchdog must run
from THIS branch's checkout — the 2026-07-13 duplicate-job fix
(busy-timeout + resubmit guard) lives in watchdog.sh itself.

```bash
sbatch watchdog.sh
```

---

## Phase 3 — Gate ramp (until enforce has stuck)

### Step 15 · warn → enforce
First boot(s) run `LEVIATHAN_DONE_GATE=warn`. After ~24h of warn with the
`[DONE_GATE:warn]` stream read and understood (false-positive shapes
resolved, not just quiet): set `LEVIATHAN_DONE_GATE=enforce` in `.env`
(or remove the line — enforce is the default) and restart via the normal
restart path. Env vars are read at process start; a hot prompt reload
does NOT flip the gate. One knob moves both gates (the goal-creation gate
defaults to the done-gate's mode).

### Step 16 · Post-flip watch
The first `⛔ [DONE_GATE] refused` on a live goal, then — after a second
refusal on the same goal — the `🧭 refused-close post-mortem`
deliberation opening, and the idle-slot deliberation lane advancing it.
If refusals accumulate WITHOUT deliberations opening, that is a bug —
capture the log.

---

## Follow-up glances (5 min each)

Next morning (from the checkout):

```bash
sqlite3 data/cognitive_run.db "SELECT cycle_type, COUNT(*) FROM cycle_summary GROUP BY cycle_type;"
sqlite3 data/cognitive_run.db "SELECT id, title, status FROM deliberations ORDER BY created_at DESC LIMIT 10;"
sqlite3 data/cognitive_run.db "SELECT id, done_refusal_count FROM goals WHERE done_refusal_count > 0;"
python3 sweep_ungrounded_done.py    # should trend toward clean
python3 backfill_goal_kind.py       # report-only; ambiguous list should shrink
python3 diagnose_retrieval.py       # read-only; the OPEN_ITEMS #4 verdict
python3 goal_graph_audit.py         # read-only; orphans + Mermaid DAG (#4c)
```

Good signal: 'stale_leaf_review' cycles present only when stale leaves
exist; done closes carrying verified=1; refusal counts either 0 or paired
with an open post-mortem deliberation.

24h / 72h (§44 cadence):

```bash
python3 inspect_state.py gaps
python3 dump_baseline.py
```

Read, don't act; input for future sessions.

Optional (10 min): arm the offsite backup leg (OPEN_ITEMS #3, built
2026-07-20). One-time `rclone config` for a `drive.file`-scoped Google
Drive remote, then point the loop at it via `.env` — every hourly
snapshot then mirrors automatically (`rclone sync`); no cron, no manual
copy:

```bash
rclone config                       # create a drive.file-scoped remote, e.g. "gdrive"
rclone mkdir gdrive:leviathan-backups
# then in .env (deploys inert until set):
echo 'LEVIATHAN_OFFSITE_REMOTE=gdrive:leviathan-backups' >> .env
```

The loop logs `offsite sync ok → …` per cycle, or a loud
`[backup_db] OFFSITE FAILED: …` line that never blocks the local
snapshot. `sync` mirrors the local retention policy (deletions
propagate; Drive's 30-day trash is the worst-case undo — BY DESIGN, see
backup_db.py's module docstring). Leave `LEVIATHAN_OFFSITE_REMOTE`
unset to keep the leg disabled.

---

## If it goes sideways

- A crash alert = the safety net working. Capture the log first.
- Rollback path: watchdog → `~/leviathan_stable` (deliberately NOT yet
  refreshed) + the pre-deploy DB snapshot from step 3.
- Gate-specific rollback: `LEVIATHAN_DONE_GATE=off` +
  `LEVIATHAN_WRITE_GUARD=off` in `.env` and restart — the gates are knobs
  precisely so a bad interaction never requires a code rollback.
- Don't hotfix the live checkout by hand; note findings, fix on a branch,
  redeploy. §46's lesson stands.

---

## Completed one-time items (log — don't re-run)

- 2026-07-16 — task_6ca4083a retired via retire_task.py
  `--include-children` (children already terminal; clean retire). Phase 1
  step 8 done for this deploy.
- 2026-07-13 — task_c9aa7054 retired via retire_task.py (empty task
  shell; was step 7b of the 07-10 runbook). Run by Jason on the live DB.
- 2026-07-13 — `which search_web` verified on ARC: `~/bin/search_web`
  exists (open since §55).
- 2026-07-13 — seed_self_knowledge_v2.py already run and applied on the
  live DB (was step 9 of the 07-10 runbook).
- 2026-07-10 — audit-root check task_6ca4083a: CONFIRMED still in the
  done-root + open-children shape (3 open children). Neutralization is
  Phase 1 step 8 above.
