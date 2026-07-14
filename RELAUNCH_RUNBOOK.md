# Relaunch Runbook

**Current deploy branch: `claude/grounding-part2-directions-g6towd`** — update
this one line when a new branch becomes the deploy target; every step
below says "the deploy branch" and means this.

*Restructured 2026-07-13 (was: branch-v065do runbook, 2026-07-10, which
this supersedes — that branch's commits are fully contained in the
current one). Split into the EVERY-DEPLOY core and the ONE-TIME backlog,
because the two had grown together: half of old Phase 0/1 was
this-deploy-only work that read as a permanent checklist. Completed
one-time items move to the log at the bottom instead of being re-run.*

## Phase 0 — Every deploy (before anything opens the DB)

1. `squeue -u j23` — scancel any lingering cognitive/watchdog job
   (especially the watchdog: it would resubmit OLD code — and it now
   also refuses to double a live pipeline, so a stale one just sits).
2. In the live checkout, pull the deploy branch (named at the top of
   this file):
       git fetch origin <deploy-branch> && git checkout <deploy-branch> && git pull
3. Pre-deploy snapshot BEFORE any script opens the DB (migrations fire
   on open): `cp data/cognitive_run.db data/cognitive_run.db.pre.$(date +%s)`
4. Leave `~/leviathan_stable` as-is (rollback target = last-known-boots).
   Refresh it only after ~48h clean running.
5. Check the gate knobs in `.env` are where you want them for THIS boot
   (see Phase 3 for the warn→enforce ramp; once enforce has stuck, this
   step is a glance).
6. Host sanity: `python3 -c "import run_cognitive"` then
   `python3 test_done_gate.py && python3 test_grounding_fixes.py &&
   python3 test_write_guard.py && python3 test_stale_leaf_gate.py &&
   python3 test_deliberation.py && python3 test_locutus.py &&
   python3 test_rate_limiter.py && python3 test_matrix_device_persistence.py &&
   python3 test_watchdog_heartbeat.py && python3 test_direction_drift.py &&
   python3 test_structural_terminal_modes.py`
   Any failure here: stop and fix before booting.

## Phase 1 — One-time items for THIS deploy

*(Strike items into the log below as they're done; don't re-run them
next deploy.)*

7. **Retroactive done-sweep** — the gate only guards future closes; this
   finds the past ones:
       python3 sweep_ungrounded_done.py
   Expect the 618486 phantom subtree (goal_11bdd6e5 + parts) in the output.
   Jason paused the traps work himself (mem_bc7dd2ca), so paused is the
   honest status:
       python3 sweep_ungrounded_done.py --reset-goal goal_11bdd6e5 --to paused --apply
   Repeat per part-goal the report flags (same command, same --to paused).
   Any OTHER ungrounded done goal: judge per §54's rule — leave what was
   legitimately done elsewhere, reset what is phantom.
8. **Neutralize the remaining §55 audit root(s)** — task_6ca4083a was
   refused by retire_task.py (3 open children: task_78b4fbbb,
   task_4061c079, task_dbcada76); task_248d82f4 unchecked. Judge per
   §54's rule first: if the F9-F13 children are still WORTH DOING, pause
   the root instead of retiring; if the audit work is superseded, take
   the whole open subtree honestly:
       python3 retire_task.py task_6ca4083a --reason "<why>" --include-children
   (dry-run first — it lists every open descendant — then --apply).
   Same treatment for task_248d82f4 if it shows the done-root +
   open-children shape.
   Job 627421 (the 07-13 warn soak) surfaced three more roots in that
   shape, each at MAX_REACTIVATIONS and burning a ⏹️ breadcrumb every
   ~10m forever: task_03d97f89, task_23b448e7, task_f567e586. Judge
   each per §54's rule (children still worth doing → pause; superseded
   → retire the subtree honestly).
8b. **Type the legacy goals (GROUNDING Part 2)** — the drift-lane split
   (directions exempt from stalled/orphan, served/not-served sensor
   instead) only engages on goals carrying a `kind`. Report first:
       python3 backfill_goal_kind.py
   Rule-classified rows (the two Jason-confirmed directions
   goal_argmax_jason_r + goal_dc072e53, the seeded meta-goals, any
   declared-done_condition destinations) are written by:
       python3 backfill_goal_kind.py --apply
   Then judge each AMBIGUOUS goal in the report yourself — closable-once
   on checkable evidence → destination; standing, never closable →
   direction — and apply per goal:
       python3 backfill_goal_kind.py --set-kind <goal_id> --kind <k> --apply
   Ambiguous goals left untyped stay destination-shaped for the gates
   (status quo), so there is no rush — but the direction lane doesn't
   protect them until typed.
9. **Availability-override check** — the old command left `$DB` undefined
   and just opened the sqlite CLI. Run it with the real path, from the
   checkout:
       sqlite3 data/cognitive_run.db "SELECT * FROM system_state WHERE key LIKE '%avail%';"
   Empty output = no stuck override (it self-expires 9am anyway).

## Phase 2 — Boot (every deploy)

10. Foreground smoke — export .env into the shell first (run_cognitive.py
    does NOT read .env itself):
        set -a; source .env; set +a
        python3 run_cognitive.py
    Watch for: migration lines, Matrix connect showing
    `(device: ... (reused))` — a `(NEW device)` on anything but the very
    first boot after the matrix fix means device persistence is broken —
    startup ping, boot structural drain. Clean -> Ctrl-C.
    (Job 627421 was that first post-fix boot and minted device
    `DqR4hgZiiC`; from now on `(reused)` with that id is the pass
    condition. Part 2's goal_drift_flags CHECK rebuild fires the FIRST
    time new-branch code opens the DB — normally Phase 1 step 8b
    (backfill_goal_kind.py opens via MiniDatabase), not this boot.
    Expected exactly once, wherever it appears; this is why step 3's
    snapshot precedes every Phase 1 script. Also expected once: the
    boot drain may dispatch up to 2 last structural cycles on the
    leftover direction stalled-flags — the drain runs before the first
    consolidator pass, and the pass is what clears legacy flags on
    newly-typed directions. One last pair at boot is fine; direction
    cycles recurring after the first consolidator pass are not.)
11. `sbatch run_cognitive.sh`; `tail -f logs/cognitive-<jobid>.log`.
12. First-hour health checklist:
    - `[DONE_GATE:warn]` lines (while warn) — each is a close the gate
      WOULD have refused; read each one.
    - `[CREATION_GATE:warn]` lines — should trend to zero within cycles.
    - `[WRITE_GUARD]` blocks — should be ZERO; any hit is an incident
      prevented or a false positive to review.
    - 🕰️ stale-leaf lines — held leaves + at most one confirmation cycle
      per 6h per unchanged set.
    - 🧭 direction lane (after step 8b): the standing stalled flags on
      argmax/dc072e53 clear on the FIRST consolidator pass; hourly
      🚩-structural cycles on direction goals should be GONE; expect at
      most one [DIRECTION_UNSERVED] post-mortem per direction per 14d.
      Direction-flagged structural cycles still firing = the split
      didn't engage — check the goals actually carry kind='direction'.
    - `[STRUCTURAL_DROP]` lines — each is a structural cycle that ended
      on a project/task decide-mode the lane can't actuate (job 627421
      dropped 10 of these silently; now they're loud + chronicled).
      Occasional is fine; the same mode dropping repeatedly means the
      model wants a verb the lane doesn't have (OPEN_ITEMS #19).
    - The §53 list still applies: [RateLimit] in_flight <= 10, no 429s,
      no "Section not found", [RetrievalPath] noted for Opus.
13. Within the first hour: `python3 verify_backup.py` (restore drill).
14. Only when healthy: `sbatch watchdog.sh`. NEVER earlier (crash-loop).
    The watchdog must be running from THIS branch's checkout — the
    2026-07-13 duplicate-job fix (busy-timeout + resubmit guard) lives
    in watchdog.sh itself.

## Phase 3 — Gate ramp (until enforce has stuck)

15. First boot(s) run `LEVIATHAN_DONE_GATE=warn`. After ~24h of warn with
    the `[DONE_GATE:warn]` stream read and understood (false-positive
    shapes resolved, not just quiet): set `LEVIATHAN_DONE_GATE=enforce`
    in .env (or remove the line — enforce is the default) and restart via
    the normal restart path. Env vars are read at process start; a hot
    prompt reload does NOT flip the gate. One knob moves both gates (the
    goal-creation gate defaults to the done-gate's mode).
16. Post-flip watch: the first `⛔ [DONE_GATE] refused` on a live goal,
    then — after a second refusal on the same goal — the
    `🧭 refused-close post-mortem` deliberation opening, and the
    idle-slot deliberation lane advancing it. If refusals accumulate
    WITHOUT deliberations opening, that is a bug — capture the log.

## Follow-up glances (5 min each)

Next morning (from the checkout):

    sqlite3 data/cognitive_run.db "SELECT cycle_type, COUNT(*) FROM cycle_summary GROUP BY cycle_type;"
    sqlite3 data/cognitive_run.db "SELECT id, title, status FROM deliberations ORDER BY created_at DESC LIMIT 10;"
    sqlite3 data/cognitive_run.db "SELECT id, done_refusal_count FROM goals WHERE done_refusal_count > 0;"
    python3 sweep_ungrounded_done.py    # should trend toward clean
    python3 backfill_goal_kind.py       # report-only; ambiguous list should shrink
    python3 diagnose_retrieval.py       # read-only; the OPEN_ITEMS #4 verdict

Good signal: 'stale_leaf_review' cycles present only when stale leaves
exist; done closes carrying verified=1; refusal counts either 0 or paired
with an open post-mortem deliberation.

24h / 72h (§44 cadence): `python3 inspect_state.py gaps` and
`python3 dump_baseline.py` — read, don't act; input for future sessions.

Optional (10 min): one-time `rclone config` for a drive.file-scoped
Google Drive remote + one manual
`rclone copy data/backups/ <remote>:leviathan-backups/` — bounds the
worst case today; the automated leg is still unbuilt (OPEN_ITEMS #3).

## If it goes sideways

- A crash alert = the safety net working. Capture the log first.
- Rollback path: watchdog -> ~/leviathan_stable (deliberately NOT yet
  refreshed) + the pre-deploy DB snapshot from step 3.
- Gate-specific rollback: `LEVIATHAN_DONE_GATE=off` +
  `LEVIATHAN_WRITE_GUARD=off` in .env and restart — the gates are
  knobs precisely so a bad interaction never requires a code rollback.
- Don't hotfix the live checkout by hand; note findings, fix on a branch,
  redeploy. §46's lesson stands.

## Completed one-time items (log — don't re-run)

- 2026-07-13 — task_c9aa7054 retired via retire_task.py (empty task
  shell; was step 7b of the 07-10 runbook). Run by Jason on the live DB.
- 2026-07-13 — `which search_web` verified on ARC: `~/bin/search_web`
  exists (open since §55).
- 2026-07-13 — seed_self_knowledge_v2.py already run and applied on the
  live DB (was step 9 of the 07-10 runbook).
- 2026-07-10 — audit-root check task_6ca4083a: CONFIRMED still in the
  done-root + open-children shape (3 open children). Neutralization is
  Phase 1 step 8 above.
