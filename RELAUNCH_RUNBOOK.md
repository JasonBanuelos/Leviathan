# Relaunch Runbook — branch claude/leviathan-v2-3-next-steps-v065do

*2026-07-10. Supersedes the 2026-07-03 runbook (branch
claude/leviathan-fable5-review-qnbbad). Adds the GROUNDING done-gate deploy
ramp (§57/§58), the retroactive done-sweep, the worker write guard, and the
stale-leaf dispatch gate. ~1 hour active, then glances.*

## Phase 0 — Prep (before anything opens the DB)

1. `squeue -u j23` — scancel any lingering cognitive/watchdog job
   (especially the watchdog: it would resubmit OLD code).
2. In the live checkout: `git fetch origin claude/leviathan-v2-3-next-steps-v065do
   && git checkout claude/leviathan-v2-3-next-steps-v065do && git pull`
3. Pre-deploy snapshot BEFORE any script opens the DB (migrations fire on
   open): `cp data/cognitive_run.db data/cognitive_run.db.pre-gate.$(date +%s)`
4. Leave `~/leviathan_stable` as-is (rollback target = last-known-boots).
   Refresh it only after ~48h clean running.
5. **Gate ramp, first boot = warn.** In `.env`:
       LEVIATHAN_DONE_GATE=warn
   One knob moves both gates — the goal-creation gate defaults to the
   done-gate's mode. (The worker write guard has its own knob,
   LEVIATHAN_WRITE_GUARD, and ships enforce-by-default deliberately: its
   block shapes are narrow, incident-derived, and were false-positive-free
   in tests; loosen to warn only if it bites something legitimate.)
6. Host sanity: `python3 -c "import run_cognitive"` then
   `python3 test_done_gate.py && python3 test_grounding_fixes.py &&
   python3 test_write_guard.py && python3 test_stale_leaf_gate.py &&
   python3 test_deliberation.py && python3 test_locutus.py &&
   python3 test_rate_limiter.py && python3 test_matrix_device_persistence.py`
   Any failure here: stop and fix before booting.

## Phase 1 — DB hygiene (NEW this deploy)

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
7b. **Retire task_c9aa7054** — an empty task shell (no worker_prompt, no
   content) that a structural cycle already tried and failed to clean up;
   the structural tools can't reach it, so it's retired at deploy:
       python3 retire_task.py task_c9aa7054 --reason "empty task shell; a structural cycle already tried to clean it up"
   Eyeball the dry-run output (status, children), then re-run with
   `--apply`. If the dry-run shows the row is NOT an empty shell (goal or
   worker_prompt populated), stop and judge per §54's rule instead.
8. **§55 leftovers (carried, never struck):**
   - verify BOTH audit roots are neutralized (task_6ca4083a,
     task_248d82f4): done-root + pending F9-F13 children + P2 FIFO =
     the §54 resurrection shape. Pause roots or failed_resolve stale
     leaves per the §54 judgment rule. (The new stale-leaf gate also
     catches these at dispatch now — defense in depth, not a reason
     to skip.)
   - `which search_web` — confirm whether the CLI wrappers actually
     exist on ARC (still unverified since §55).
   - confirm no availability override is stuck (it self-expires 9am):
     `sqlite3 $DB "SELECT * FROM system_state WHERE key LIKE '%avail%';"`
9. Seeds if not yet applied on this DB:
   `python3 seed_self_knowledge_v2.py` (dry-run, eyeball) then `--apply`.

## Phase 2 — Boot

10. Foreground smoke — export .env into the shell first (run_cognitive.py
    does NOT read .env itself):
        set -a; source .env; set +a
        python3 run_cognitive.py
    Watch for: migration lines (done_refusal_count on goals,
    dispatch_confirmed_at on tasks), Matrix connect WITHOUT olm noise,
    startup ping, boot structural drain. Clean -> Ctrl-C.
11. `sbatch run_cognitive.sh`; `tail -f logs/cognitive-<jobid>.log`.
12. First-hour health checklist (adds the gate watch):
    - `[DONE_GATE:warn]` lines — each one is a close the gate WOULD have
      refused. Expect a burst from structural cycles touching legacy
      goals; read each: false positives (work legitimately done
      elsewhere) argue for evidence attachment or leaving warn longer;
      true phantoms argue for the flip.
    - `[CREATION_GATE:warn]` lines — set_goal calls without
      kind/done_condition; the prompt should be steering these to near
      zero within a few cycles.
    - `[WRITE_GUARD]` blocks — should be ZERO in normal operation; any
      hit is either an incident prevented or a false positive to review.
    - 🕰️ stale-leaf lines — leaves held at the gate + at most one
      confirmation cycle per 6h per unchanged set.
    - The §53 list still applies: [RateLimit] in_flight <= 10, no 429s,
      no "Section not found", [RetrievalPath] noted for Opus.
13. Within the first hour: `python3 verify_backup.py` (restore drill).
14. Only when healthy: `sbatch watchdog.sh`. NEVER earlier (crash-loop).

## Phase 3 — Flip to enforce

15. After ~24h of warn with the `[DONE_GATE:warn]` stream read and
    understood (false-positive shapes resolved, not just quiet): set
    `LEVIATHAN_DONE_GATE=enforce` in .env (or simply remove the line —
    enforce is the default) and restart via the normal restart path.
    Env vars are read at process start; a hot prompt reload does NOT
    flip the gate.
16. Post-flip watch: the first `⛔ [DONE_GATE] refused` on a live goal,
    then — after a second refusal on the same goal — the
    `🧭 refused-close post-mortem` deliberation opening, and the
    idle-slot deliberation lane advancing it. That chain is the §57
    zombie-goal exit lane working. If refusals accumulate WITHOUT
    deliberations opening, that is a bug — capture the log.

## Follow-up glances (5 min each)

Next morning:

    sqlite3 $DB "SELECT cycle_type, COUNT(*) FROM cycle_summary GROUP BY cycle_type;"
    sqlite3 $DB "SELECT id, title, status FROM deliberations ORDER BY created_at DESC LIMIT 10;"
    sqlite3 $DB "SELECT id, done_refusal_count FROM goals WHERE done_refusal_count > 0;"
    python3 sweep_ungrounded_done.py    # should trend toward clean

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
  refreshed) + the pre-gate DB snapshot from step 3.
- Gate-specific rollback: `LEVIATHAN_DONE_GATE=off` +
  `LEVIATHAN_WRITE_GUARD=off` in .env and restart — the gates are
  knobs precisely so a bad interaction never requires a code rollback.
- Don't hotfix the live checkout by hand; note findings, fix on a branch,
  redeploy. §46's lesson stands.
