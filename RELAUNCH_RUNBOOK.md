# Relaunch Runbook — branch claude/leviathan-fable5-review-qnbbad

*2026-07-03. Consolidates §44 (post-boot verification), §51 (launch
sequence), §52 (watchlist), §53 (seeds, deliberation validation). For this
deploy, this file supersedes §51's sequence. ~1 hour active, then glances.*

## Phase 0 — Prep (before anything opens the DB)

1. `squeue -u j23` — scancel any lingering cognitive/watchdog job
   (especially the watchdog: it would resubmit OLD code).
2. In the live checkout: `git fetch origin claude/leviathan-fable5-review-qnbbad
   && git checkout claude/leviathan-fable5-review-qnbbad && git pull`
3. Pre-deploy snapshot BEFORE any script opens the DB (migrations fire on
   open): `cp data/cognitive_run.db data/cognitive_run.db.pre-v25.$(date +%s)`
4. Leave `~/leviathan_stable` as-is (rollback target = last-known-boots).
   Refresh it only after ~48h clean running.
5. Host sanity: `python3 -c "import run_cognitive"` then
   `python3 test_deliberation.py && python3 test_locutus.py &&
   python3 test_nio_log_filter.py && python3 test_rate_limiter.py`
   Any failure here: stop and fix before booting.

## Phase 1 — Seeds

6. `python3 seed_self_knowledge_v2.py` (dry-run, eyeball) then `--apply`.
   Additive + idempotent; safe on the live DB.

## Phase 2 — Boot

7. Foreground smoke — export .env into the shell first (run_cognitive.py
   does NOT read .env itself; only the run_cognitive.sh wrapper sources
   it, and the foreground smoke bypasses the wrapper):
       set -a; source .env; set +a
       python3 run_cognitive.py
   Watch for: migration
   lines (deliberations/journal tables), Matrix connect WITHOUT olm noise,
   startup ping on phone, boot structural drain starting. Clean -> Ctrl-C
   (an interrupted claim times out and recovers).
8. `sbatch run_cognitive.sh`; `tail -f logs/cognitive-<jobid>.log`.
9. First-hour health checklist:
   - [RateLimit] shows in_flight <= 10; NO 429s during boot drain
     (§46's decisive datum — the pacer's first live test)
   - brainstormer calls sub-minute under thinking-high; classifier fast
   - structural cycles complete with terminal statuses; mark_goal_done
     logs already_done no-ops instead of sprees
   - ZERO "Section '...' not found" lines (§49 fix)
   - [RetrievalPath]: any in_lineage>0 is good; still-100%-global_fallback
     is the known §46 investigation — note for Opus, NOT a launch blocker
10. Within the first hour: `python3 verify_backup.py` (restore drill).
11. Only when healthy: `sbatch watchdog.sh`. NEVER earlier (crash-loop).

## Phase 3 — Kick off signal

12. One Matrix message, double duty (unsticks the stale awaiting_human
    root from 539740 AND starts the first deliberation):
    "Take the next day or so and think through what our goals for the
    rest of the summer should be. Start a deliberation for it, journal
    as you go, and send me a short report when you conclude. Don't wait
    on me — I'll mostly be unavailable this week."
13. Walk away. Quiet hours hold routine messages 20:00-09:00; only the
    crash alert should interrupt you.

## Follow-up glances (5 min each)

Next morning — report arrived after 09:00? Then:

    sqlite3 $DB "SELECT cycle_type, COUNT(*) FROM cycle_summary GROUP BY cycle_type;"
    sqlite3 $DB "SELECT delta_kind, COUNT(*) FROM journal_entries GROUP BY delta_kind;"
    sqlite3 $DB "SELECT id, title, phase, status FROM deliberations;"

Good signal: 'deliberation' cycles at ~15-min pace over idle stretches;
varied delta_kinds (all-synthesis = performing progress; some no_delta =
honesty). Read the report critically — decision-first? rejected framings
named? React candidly on Matrix: your reaction is the outcome-sense
ground truth (OUTCOME_SENSE_SPEC) even before that spec is built.

24h / 72h (§44 cadence): `python3 inspect_state.py gaps` and
`python3 dump_baseline.py` — read, don't act; input for Opus sessions.

Optional (10 min): one-time `rclone config` for a drive.file-scoped
Google Drive remote + one manual
`rclone copy data/backups/ <remote>:leviathan-backups/` — bounds the
worst case today; the automated leg is an Opus session (briefing §53).

## If it goes sideways

- A crash alert = the safety net working. Capture the log first.
- Rollback path: watchdog -> ~/leviathan_stable (deliberately NOT yet
  refreshed) + the pre-v25 DB snapshot from step 3.
- Don't hotfix the live checkout by hand; note findings, fix on a branch
  (Opus session), redeploy. §46's lesson: unverified drift between repo
  and live checkout is how diagnosis gets impossible.
