# Stage 1 Failure-Mode Audit

*Written 2026-05-01 by Claude (Opus 4.7) on branch
`claude/review-stage-1-briefing-wLMEi`. Code-only audit; log review
deferred so we know what to look for first.*

This catalog exists because the goal is **3 weeks of unattended
operation under K2.6 without Jason logging into ARC to fix things**.
Each entry: trigger / current detection / current response / what Jason
has to do today / proposed Stage 1 handling / 1a.5 mitigation status.

The order is roughly by severity for the unattended-bring-up scenario.

---

## Section A — Lost Stage 0 fixes (regressions from the 1a.5 rewrite)

**What happened:** Stage 0 work landed in `.staged/agents.py`,
`.staged/run_cognitive.py`, `.staged/consolidation.py` awaiting
watchdog promotion. The watchdog hadn't run in production since the
2026-04-09 corruption incident, so promotion never happened. Sub-stage
1a.5 rewrote the live `agents.py` and `run_cognitive.py` for
streaming/walltime/pruning, picking up some Stage 0 features
(`_prune_brainstormer_messages` is a redesigned version of Stage 0's
`_prune_messages`) but **dropping others**. The `.staged/` directory
no longer exists; the staged files have been retrieved as
`staged_*.py` on this branch for re-porting reference.

The briefing's §14 "Stage 0 ... shipped" claim is therefore **wrong
for these items**. They are not in live code.

### A1 — F1 JSON control-character crashes (REGRESSION)

| | |
|---|---|
| Trigger | Model emits raw 0x00–0x1F bytes (especially literal `\n`, `\t`, `\r`) inside JSON string fields like `thought_process` |
| Current detection | `pydantic.ValidationError` during `model_validate_json` in `_parse_response` |
| Current response | One model-level retry with `FORMAT_ERROR_TEMPLATE` recovery message → returns None on second failure → brainstormer cycle returns None → iteration loop sleeps 5s and continues |
| Jason intervention today | None automatic; cycle's plan is silently lost |
| Proposed handling | Re-port `_sanitize_json_string` from `staged_agents.py:55-89`. Wire into live `_parse_response` (line 899) and the 2 direct `BrainstormerOutput.model_validate_json` call sites in `run_brainstormer` (live lines 524, 559). **Do this before re-attempting parse, not as a recovery step** — same as Stage 0's design. |
| 1a.5 mitigation | None. The streaming path's `response_format={"type":"json_object"}` constrains structure but not output bytes. Stage 0's audit measured ~3.7% of brainstormer steps dying to this on K2.5; rate under K2.6 is unknown but plausibly higher (longer outputs, more reasoning content potentially leaking into string fields). |

### A2 — Watchdog false-positive rollback during long brainstormer cycles (REGRESSION)

| | |
|---|---|
| Trigger | Brainstormer cycle takes longer than `WATCHDOG_HEARTBEAT_TIMEOUT` (default 300s) without an iteration boundary. Under K2.6, normal cycles run 60-90 min. |
| Current detection | Watchdog reads `system_heartbeats.last_beat`, sees stale, returns 1 |
| Current response | After 3 consecutive 120s checks (~6 min after staleness starts, ~11 min into the cycle), watchdog returns 2 → `kill_pipeline` (`scancel`) → `rollback_to_stable` → `resubmit_pipeline` |
| Jason intervention today | Has to (a) check Matrix for the rollback alert, (b) realize the rollback restored stale code from `~/leviathan_stable`, (c) manually re-deploy the post-1a.5 code |
| Proposed handling | Re-port `heartbeat_callback` + `_beat` from `staged_agents.py:358-381` and `_agent_heartbeat` closure from `staged_run_cognitive.py:538-551`. Call `self._beat(step)` at top of every iteration in `run_brainstormer`, `run_multi_step` (worker), and `run_single_turn` (reviewer). Per-step heartbeats every API call cadence will reset the 300s timer. **Additionally bump `WATCHDOG_HEARTBEAT_TIMEOUT` to ~900s** as a belt-and-suspenders against single API calls that exceed 300s (Stage 0 observed 608s on K2.5; K2.6 will be longer). |
| 1a.5 mitigation | None. The 30s streaming heartbeats in `_call_api_streaming` are `print()` statements only, not DB writes — watchdog cannot see them. |

### A3 — Stale stable checkpoint at `~/leviathan_stable` (CONFIRMED, not a regression but a deployment hazard)

| | |
|---|---|
| Trigger | Watchdog rollback fires (any of: 3 consecutive crashes, restart loop, syntax error in live code after crash). Per Jason: stable dir is "definitely not recent." |
| Current detection | n/a — rollback assumes `~/leviathan_stable` is good |
| Current response | Restores pre-Stage-0 code into `LEVIATHAN_DIR`. Pre-Stage-0 code is incompatible with the post-1a DB schema (NOT NULL goal_id on tasks, `scratchpads` table, possibly more). After rollback, the restored pipeline will crash on schema mismatch → resubmit → crash → eventually MAX_CONSECUTIVE_ERRORS (10) trips → exit. |
| Jason intervention today | Required: re-deploy post-1a.5 code from git. |
| Proposed handling | **Refresh `~/leviathan_stable` before bring-up** to current branch HEAD post-Stage-1 work. Document the refresh procedure so future Stage 1 sub-stages refresh it after each verified stable point. Optionally add a sanity check to `rollback_to_stable` that records the schema version of stable dir and refuses to rollback to a version older than the live DB's schema. |
| 1a.5 mitigation | None. The risk grows with every schema migration. |

### A4 — Consolidation None-coerce crash (REGRESSION)

| | |
|---|---|
| Trigger | A `messages` row has `content=NULL` (system messages without content) or a `tasks` row has `goal=NULL`, then consolidation's `_format_batch` calls `.split()` on the None default. |
| Current detection | `AttributeError: 'NoneType' object has no attribute 'split'` raised inside `_format_batch` |
| Current response | Caught by `run_consolidation_pass`'s top-level except → returns False → cursor not advanced → **same batch retried every iteration forever** → consolidation effectively halted. Iteration loop continues normally otherwise (consolidation error is "non-fatal"). |
| Jason intervention today | Eventually notices memory layer not growing; manual SQL fix to delete the offending NULL row. |
| Proposed handling | Re-port the `or ""` idiom from `staged_consolidation.py`. Change live `consolidation.py:164` `msg.get("content", "")` → `msg.get("content") or ""`, and `:170` `task.get("goal", "")` → `task.get("goal") or ""`. Also worth adding to other `.get(..., "")` patterns repo-wide. |
| 1a.5 mitigation | None. |

---

## Section B — K2.6 timing accommodations (1a.5 partial coverage)

### B1 — Single API call exceeds proxy timeout

| | |
|---|---|
| Trigger | K2.6 thinks for >17-20 min (the openresty proxy ceiling) without emitting visible tokens. ARC ops confirmed up to 24-min generations work under streaming. |
| Current detection | Streaming connection drops, `_call_api_streaming` raises (no retry); cycle returns None |
| Current response | iteration loop continues; cycle's plan lost |
| Jason intervention today | None automatic; possibly manual restart if recurring |
| Proposed handling | Streaming default is correct (per 1a.5 item 1) — keepalives prevent proxy timeout for typical cases. Add explicit retry-with-backoff in `_call_api_streaming` for `(EOFError, ConnectionError, openai.APIError)` with 1-2 retries before raising. |
| 1a.5 mitigation | Streaming default keeps proxy alive during reasoning phases (item 1). 30s keepalive prints (item 4) verify the connection is alive. **No retry on stream failure.** |

### B2 — Brainstormer cycle pre-walltime check is fine but iteration walltime check has a verification gap

| | |
|---|---|
| Trigger | Walltime approaches; `_handle_walltime` calls `sbatch --begin=now+1800s` and verifies the new job in queue with 60s timeout (12 attempts × 5s) |
| Current detection | If verification times out, prints "Job verification timed out. Shutting down anyway." and continues to exit |
| Current response | Pipeline shuts down; if sbatch silently succeeded but verification timed out, the new job is queued and will eventually start. If sbatch silently failed somehow (e.g. queue full, QOS limit), pipeline shuts down with no successor. |
| Jason intervention today | Watchdog catches "pipeline not running" and tries to resubmit. If queue is full, watchdog also fails. Eventually surfaces "Pipeline is down and resubmit failed" via Matrix. |
| Proposed handling | (a) Capture sbatch return code explicitly; if non-zero, alert Matrix with stderr before exiting. (b) Don't shut down on verification timeout — log a warning and trust the sbatch return code instead. (c) Add `--requeue` or similar Slurm directive if available so the OS handles recovery on certain failures. |
| 1a.5 mitigation | The pre-cycle walltime check (item 3) prevents starting a cycle that won't finish; that's correct. The iteration-level walltime check is older. |

### B3 — `MAX_CONSECUTIVE_ERRORS=10` exits on 10 sequential failures

| | |
|---|---|
| Trigger | Any 10 consecutive iteration-loop exceptions (could be Matrix poll, DB lock, brainstormer crash, etc.) |
| Current detection | Counter incremented in `except Exception` of main loop |
| Current response | `sys.exit(1)` → wrapper catches, sends Matrix alert, exits |
| Jason intervention today | Watchdog catches "pipeline not running" via heartbeat staleness or process check, attempts resubmit |
| Proposed handling | Acceptable as-is **provided** watchdog resubmit works. Verify watchdog's resubmit path (uses `LEVIATHAN_SLURM_SCRIPT` env var, defaults to `run_cognitive_w_credentials.sh` which Jason confirmed exists on his machine). |
| 1a.5 mitigation | n/a |

---

## Section C — Self-recovery chain integrity

### C1 — Watchdog `LEVIATHAN_SLURM_SCRIPT` reference

| | |
|---|---|
| Trigger | Watchdog needs to resubmit |
| Current detection | n/a |
| Current response | `cd "$LEVIATHAN_DIR" && sbatch "$SLURM_SCRIPT"` where `SLURM_SCRIPT="${LEVIATHAN_SLURM_SCRIPT:-run_cognitive_w_credentials.sh}"`. Jason confirmed `run_cognitive_w_credentials.sh` exists on his machine. |
| Jason intervention today | None as long as the script exists |
| Proposed handling | (a) Add the script to the repo (currently gitignored or just absent). Even if it has credentials, a `.example` version + clear refresh instructions removes the cliff between "git clone" and "ready to run." (b) Confirm watchdog uses the same env-var pattern as the wrapper — i.e., the wrapper sources `.env` and the watchdog-resubmitted script must do the same. |
| 1a.5 mitigation | n/a |

### C2 — `_handle_restart` script reference (separate path from walltime)

| | |
|---|---|
| Trigger | Brainstormer emits `mode=restart_system` → handler writes `[RESTART_REQUEST]` system message → main loop's `_check_restart_request` finds it → calls `_handle_restart` |
| Current detection | n/a |
| Current response | `subprocess.run(['sbatch', 'run_cognitive_w_credentials.sh'], ...)` — hardcoded, not env var |
| Jason intervention today | None as long as script exists |
| Proposed handling | Change the hardcoded `'run_cognitive_w_credentials.sh'` (run_cognitive.py:920) to use the same `MINI_SLURM_SCRIPT` env var that `_handle_walltime` uses. Consistency reduces surprise during ops changes. |
| 1a.5 mitigation | n/a |

---

## Section D — Stuck states the system can't currently surface

### D1 — Brainstormer returns None silently

| | |
|---|---|
| Trigger | F1 parse failure (after sanitizer fix lands, this should be rare), or step-limit hit, or other internal failure |
| Current detection | `bs_output is None` check at run_cognitive.py:734 |
| Current response | Print warning, sleep 5s, return None to caller |
| Jason intervention today | Eventually watchdog's 2-hour silence detector surfaces if pattern repeats indefinitely |
| Proposed handling | Track consecutive None-returns from brainstormer in run_cognitive.py. After N (e.g. 3) in a row, emit a Matrix alert with the last reasoning trace if available. Don't auto-recover (we don't know the underlying cause), just surface. |
| 1a.5 mitigation | Reasoning trace capture (item 4) means there IS something useful to surface when this happens. |

### D2 — `MAX_REACTIVATIONS` cap hit

| | |
|---|---|
| Trigger | Project root reactivated 5 times after going `done` with incomplete children. Hard cap applied in `db.get_active_root_task` line 583. |
| Current detection | Print to stdout: `Root X has hit MAX_REACTIVATIONS (5); leaving it 'done' despite incomplete children.` |
| Current response | Stops reactivating; root stays `done` forever; iteration loop sees no active root, idles. |
| Jason intervention today | Eventually 2-hour silence alert surfaces; Jason inspects the root and decides whether to reset reactivation counter, recreate, or abandon. |
| Proposed handling | When MAX_REACTIVATIONS is hit for a root, write a `messages` row tagged `[REACTIVATION_CAP]` with the root id and incomplete-children count. The watchdog or a brainstormer prompt-level check could surface this to Matrix on first occurrence rather than waiting for silence. |
| 1a.5 mitigation | n/a |

### D3 — Plan-not-changing detection (no current implementation)

| | |
|---|---|
| Trigger | Brainstormer emits the same plan/scratchpad content cycle after cycle without creating tasks or making progress |
| Current detection | None at the application level. `stuck_iterations` counter increments when a P4-no-pending-tasks cycle returns NO_ACTION, but resets when CREATED_WORK fires. Doesn't catch "creates the same task repeatedly" or "writes to scratchpad without acting on it." |
| Current response | n/a |
| Jason intervention today | 2-hour silence alert (only if literally silent) |
| Proposed handling | After Stage 1 §1b finishes, scratchpad content can be hashed. If the same scratchpad content + same task list persists for N cycles, emit a Matrix alert. This is cheap to implement and would catch a lot of "the system has tunnel vision" failure modes. Punt to after 1b lands. |
| 1a.5 mitigation | n/a |

### D4 — Consolidation cursor stuck on bad batch (RELATED to A4)

| | |
|---|---|
| Trigger | Consolidation pass fails repeatedly on the same batch (e.g. NULL content, malformed memory entry) |
| Current detection | None — the cursor just doesn't advance |
| Current response | Pipeline keeps running; memory layer stops accepting new entries silently |
| Jason intervention today | Eventually notices the lag in memory growth |
| Proposed handling | Track consecutive consolidation failures on the same cursor position. After 3 retries on the same batch boundary, log to Matrix and either skip the batch or move it to a quarantine table. **A4 fix probably eliminates the immediate symptom but the structural risk remains.** |
| 1a.5 mitigation | n/a |

---

## Section E — Concurrent-writer corruption risk (incident root cause)

### E1 — Worker bash actions can write to the live DB

| | |
|---|---|
| Trigger | Worker emits a bash action that includes `sqlite3 data/cognitive_run.db "..."` or any binary that opens the DB. Real example from 2026-04-09: the worker added watchdog code via `cat <<'EOF' >> db.py` and then ran sqlite3 CLI commands to create tables and insert rows on the live DB. |
| Current detection | None |
| Current response | Concurrent writers → WAL corruption → pipeline crashes with `database disk image is malformed` → stays down until `recover_cognitive_db.py` is run manually |
| Jason intervention today | Run recovery script, restart pipeline |
| Proposed handling | Two layers: (a) prompt-level prohibition in worker.yaml — explicit "NEVER write to data/cognitive_run.db directly. Use the API or stop." (b) Tool-level: filter bash commands for `sqlite3.*\.db` patterns and refuse them. (c) Stage 2: env_adapter sandbox should make data/ read-only to the worker. **The Stage 0 db.py fix made the WAL connection-safe FROM THE PYTHON SIDE; it does not protect against concurrent CLI writers.** |
| 1a.5 mitigation | n/a |

---

## Section F — Failure surfacing (visibility-over-approval)

### F1 — Matrix alert plumbing exists but is sparse

Already in place:
- Wrapper sends Matrix on every exit (clean, killed, crashed)
- Watchdog sends Matrix on rollback, resubmit, "pipeline down + resubmit failed"
- Watchdog 2-hour silence detector with backoff
- `_handle_walltime` and `_handle_restart` send Matrix on resubmit attempts

Not in place:
- Brainstormer-returns-None pattern detection (D1)
- MAX_REACTIVATIONS notification (D2)
- Plan-not-changing detection (D3)
- Consolidation cursor stuck (D4)
- F1 sanitizer activations (would be useful diagnostic if frequent)

Proposed Stage 1 work: add a thin `safe_matrix_alert(category, message, dedup_key=None)` helper that takes a category for filtering, dedup-keys to prevent spam, and writes to both Matrix and a `system_alerts` DB table for later inspection. Wire from D1-D4 detection points.

---

## Triage

### Must-fix before bring-up

1. **A1** — F1 sanitizer re-port (3-5 sites; small)
2. **A2** — Per-step heartbeats re-port + bump `WATCHDOG_HEARTBEAT_TIMEOUT` to 900s (small)
3. **A3** — Refresh `~/leviathan_stable` to current branch HEAD (small, Jason-side)
4. **A4** — Consolidation None-coerce (one-line fix)

These four are non-negotiable. The system will hit at least A2 within 11 minutes of the first real K2.6 cycle.

### Fix-if-time

5. **C1** — Repo-add `run_cognitive_w_credentials.sh.example` and document; tighten the credential-loading consistency
6. **C2** — `_handle_restart` use env var instead of hardcode (1-line fix)
7. **B1** — Streaming retry-with-backoff (10-line fix; needs care to not double-bill on partial responses)
8. **D1** — Brainstormer-None alert pattern (small; could be Matrix-only without DB table)
9. **B2** — Walltime sbatch verification cleanup

### Accept-and-document for now

10. **D2, D3, D4** — Stuck-state detection beyond N-None pattern. Wait until 1b/1g lands; layer onto the F1 alert helper as those sub-stages produce more state.
11. **E1** — Concurrent-writer prevention. Add prompt-level prohibition immediately; defer real sandboxing to Stage 2.

---

## Log queries to run after this audit (deferred to laptop session)

After the must-fix list is implemented, the log review should focus on:

1. **F1 control-char crash patterns under K2.5** — to estimate K2.6 base rate. Group by which field crashed (thought_process vs. deliverables vs. trajectory_summary).
2. **Watchdog rollback events in past logs** — confirm whether they correlated with long brainstormer cycles (suggests the per-step heartbeat fix is correct) vs. genuine hangs (suggests something else).
3. **`MAX_REACTIVATIONS` hit events** — how often, on which roots, whether Jason intervened.
4. **MAX_CONSECUTIVE_ERRORS exits** — how often, what was the error pattern preceding.
5. **Out-of-band sqlite3 CLI writes** — grep for `sqlite3 data/cognitive_run.db` in worker bash output. Establishes whether E1 is a recurring risk or was a one-time thing.

Items deliberately NOT in the laptop list:
- Walltime self-resubmit behavior — will change with proposed C2 cleanup; pre-change data is misleading.
- Streaming behavior — pre-1a.5 logs predate streaming, so the data is irrelevant.

---

## What this audit did NOT cover

- DB-level concurrency under threading (Stage 1f territory; threading isn't here yet)
- Memory growth / OOM patterns
- Specific worker tool-action failure modes (the worker's `bash` calls fail in many ways; Stage 0 considered the prompt-side patches sufficient)
- Network / ARC partial outages
- The watchdog's `validate_staged_changes` behavior under self-modification — relevant for Stage 2 but the system isn't doing self-modification yet
- Reviewer crash modes — sampled handler.py exception patterns; no obvious cliff-edge but didn't audit deeply

If any of these become a concern during bring-up, audit them on demand.
