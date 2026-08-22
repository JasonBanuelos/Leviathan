# Incident — arming the watchdog promoted stale staged code (2026-08-21)

**Read this first tomorrow. It is the most consequential thing that
happened tonight, it regressed the qdndo1 deploy in the working tree, and
it was my fault.**

Nothing is lost. Recovery is two commands (§Recovery). No action was taken
overnight beyond diagnosis — the tree is exactly as the incident left it,
so you can see it yourself before deciding.

## What happened

At 21:13 I ran `sbatch watchdog.sh` as DEPLOY_NEXT §11 instructs. Fourteen
seconds into its first pass:

```
[21:13:14] Found staged changes, validating...
[21:13:14]   Validating: db.py
[21:13:32]   ✅ db.py passed
[21:13:32] All staged changes passed validation
[21:13:32]   Backed up current files to .backup/20260821_211332
[21:13:33]   ✅ Staged changes promoted to live
```

It found `.staged/db.py` — left there by **job 631401 in July** — promoted
it over the live `db.py`, deleted `.staged/`, and committed the result as
`94823f8 [ctOS] promoted staged changes`, preceded by `0d801ee` (a
pre-promotion backup that also swept up unrelated untracked files).

DEPLOY_NEXT explicitly flagged that directory: *"Keep `.staged/` … they're
review/salvage material."* I read that line, preserved the directory as
instructed, and then armed a daemon whose first action is to promote
`.staged/` on sight. I did not read what the watchdog does before running
it. That is the error.

## Why the validation did not catch it

The watchdog's "validation" is an import/compile check
(`python3 -c "import py_compile; py_compile.compile(...)"`). A file can be
a month stale, missing a dozen functions its callers need, and still
import perfectly. **There is no test-suite gate and no diff review on the
promotion path.**

## The damage

The promoted `db.py` is July-era: it carries the traps/failure-memory work
(`write_trap`, `get_traps`, `record_failure_event`,
`search_failure_events`, `increment_goal_failure_count`, …) but is missing
everything the qdndo1 stack added:

| Deleted function | Breaks |
|---|---|
| `parse_done_condition` | the done-gate you flipped to enforce tonight |
| `get_last_ingested_sha` / `set_last_ingested_sha` | git_ingest (#24.3) |
| `memory_source_ref_exists` | git_ingest dedup |
| `rewrite_pending_draft` / `set_draft_hold_until` | Locutus salience (#6/#17) |
| `reclassify_goal_kind` / `get_goal_kind_transitions` / `kind_reclass_enabled` | #20 kind reclassification |
| `get_tasks_finished_since` / `get_goals_touched_since` | report generator (#7) |

Offline suite went **40/40 → 33/40**. The seven failures are precisely
those subsystems:

```
test_conclude_delivery   test_direction_drift   test_git_ingest
test_grounding_fixes     test_kind_reclassification
test_locutus_salience    test_report_digest
```

## What is NOT damaged

- **The running pipeline (job 719115) is fine.** It imported the good
  `db.py` at boot 21:11 and holds `MiniDatabase` in memory. The regression
  is latent, not live. Its heartbeat was 10s fresh at 21:35.
- **Nothing is lost.** The good `db.py` is in git at `55c58f4`, and the
  watchdog also wrote `.backup/20260821_211332/`.
- **No duplicate pipeline.** The job-627308 guard held.

## The irony worth knowing

The watchdog cannot restart the pipeline, because its heartbeat query
shells out to `sqlite3`, which is not installed on owl068 (see
`EMPTY_STREAM_FAULT.md` and patch 02). Every pass scores INDETERMINATE and
falls through to "✅ Pipeline healthy", so `maybe_restart_pipeline` is
unreachable.

That broken-ness is currently load-bearing. `maybe_restart_pipeline`
validates with `py_compile` only — which the regressed `db.py` passes — so
a *working* watchdog would cheerfully resubmit the pipeline onto broken
code. **Do not fix the sqlite3 dependency (patch 02) before fixing the
promotion gate.** Fixing the watchdog first makes things worse, not better.

## Live risk while you slept

The pipeline is actively working the traps build, and its two open
subtasks are literally "implement in staged copy" and "smoke-test against
temp DB". If it writes a new `.staged/`, the watchdog will promote it on
its next 120s pass after an import check and nothing else. Each such
promotion is git-committed with a pre-promotion backup, so each is
individually recoverable — but they stack, and unpicking five of them is
worse than unpicking one.

I did not cancel the watchdog: `scancel` requires approval and you were
asleep. Check `git log --oneline` for further `[ctOS]` commits before
doing anything else.

## Recovery

Restore the good `db.py` without rewriting history:

```bash
git checkout 55c58f4 -- db.py
for t in test_*.py; do timeout 300 python3 "$t" >/dev/null 2>&1 \
  && echo "PASS $t" || echo "FAIL $t"; done      # expect 40/40
```

Then decide what to do with `94823f8` / `0d801ee` — they are still in
history and the branch is ahead of origin, so nothing is published yet.

## Recommendations

1. **`scancel 719116`** until the promotion path has a real gate. My
   recommendation, and the reason I left it running is only that I could
   not ask.
2. **Gate promotion on the offline suite, not `py_compile`.** A one-line
   change in principle: run `test_*.py` and refuse promotion on any
   failure. This incident is exactly what that gate is for.
3. **Age out stale `.staged/`.** Promoting a month-old staged copy over a
   month of newer work should be refused on the timestamp alone.
4. Only then apply patch 02 (the sqlite3 fix), per the ordering above.
