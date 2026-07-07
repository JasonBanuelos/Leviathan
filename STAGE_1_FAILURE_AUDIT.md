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
| Status | **SHIPPED (briefing §56)** as a consolidator pass rather than a watchdog check: one-time `[REACTIVATION_CAP]` message + a post-mortem deliberation per capped root, and `stalled_subtree` suppression for cap-frozen subtrees. Run 618459 showed the un-surfaced state was worse than silence — it livelocked the idle loop through the drift-flag lane. Tests: `test_reactivation_cap_drift.py`. |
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

---

## Section G — First-boot robustness review (2026-05-18)

*Cross-cutting synthesis added late, after the briefing's §1g construction
slice (§19 item 2) and consolidator self-data extension (§31) shipped.
Where Sections A–F enumerate failure modes per-topic, this section
maps known modes against the layered defenses as a coverage matrix
and adds a blast-radius view for data preservation specifically.
Trigger for adding it: Jason's expectation of "considerable self-
modification when [the system] first starts" — that posture stresses
recovery and preservation harder than the §15 "smoke-test happens once
at the end of Stage 1" framing originally assumed. This review surfaced
five concrete pre-boot concerns; two shipped in commit `e862de4`, one
falls into `seed_meta_goals.py`, A3 is restated as the dominant
remaining risk, and the WAL-checkpoint concern was retracted on review
(see "Corrections" below).*

### G.1 Failure-coverage matrix

Rows: known failure modes. Columns: layered defenses, innermost to
outermost. Cell marks: ✅ caught, ⚠️ gap or unverified, blank = not
applicable to this mode.

- **L1** — sanitizer / inline guards (`_sanitize_json_string`,
  pydantic, recovery retries)
- **L2** — per-step `_beat` writing `system_heartbeats` (A2, §34)
- **L3** — `claim_heartbeat` + 2h `reset_stale_decompositions` sweep
  (§25, §27)
- **L4** — `_run_brainstormer_cycle` try/except/finally + pre-cycle
  walltime check (§14 1a.5 item 3, §27)
- **L5** — Slurm iteration-loop self-resubmit (RESUBMIT_BUFFER,
  BRAINSTORMER_CYCLE_WALLTIME_BUFFER)
- **L6** — `watchdog.sh` 900s heartbeat-stale restart (§34 A2 bump)
- **L7** — `watchdog.sh` 3x-consecutive-crash rollback to
  `~/leviathan_stable` (currently broken per A3)
- **L8** — §32.2 strict-end boundary: Jason commits substrate
  changes; ARC operator as last resort
- **D** — data-preservation primitives (FK constraints, WAL +
  `busy_timeout=5000`, idempotent `_run_migrations`, soft gate on
  destructive DAG ops [design only, ops not exposed in construction
  slice], `cognitive_run.db.pre-boot.<ts>` snapshot per `e862de4`,
  **periodic snapshot loop `backup_db.py` with 24h/30d/365d wall-
  clock retention per §32.7 (`96e4fad`)**, **restore-drill
  verification via `verify_backup.py`**)

| Failure mode | L1 | L2 | L3 | L4 | L5 | L6 | L7 | L8 | D | Gaps / notes |
|---|---|---|---|---|---|---|---|---|---|---|
| F1 control-byte API response | ✅ A1 | | | ✅ retry | | | | | | K2.6 base rate unmeasured; widen sanitizer if new byte shapes appear |
| Pydantic parse failure (non-F1) | | | | ✅ recovery retry → `'failed'` release | | | | | | `last_reasoning` carries the trace |
| Brainstormer step exceeds walltime | | | ✅ sweep recovers claim | ✅ pre-cycle bail → `'needed'` | ✅ | | | | | Boundary handoff covered |
| Pipeline crashes mid-step | | ✅ stale within one step | | | | ✅ restart | | | atomic per-statement writes | In-flight reasoning lost; structural claim ages to sweep |
| Structural-cycle crash (claim held) | | | ✅ 2h sweep → `'needed'` | | | ✅ | | | | Cycle ID synthesized per `_attempt_structural_cycle` (§27) |
| Watchdog itself dies | | | | | | | | ⚠️ Jason | | **No automated recovery.** Stage-2+ peer-supervisor (§22) is the design fix |
| Walltime exhausted mid-cycle (no buffer) | | | ✅ sweep recovers claim | | ✅ resubmit | | | | | Self-resubmit lands on next boot |
| 3 consecutive crashes | | | | | | | ⚠️ **A3 broken** | | | **Currently dangerous.** A3 is the dominant gating risk |
| Schema mismatch on rollback | | | | | | | ⚠️ **A3 broken** | | | Same as above |
| Partial `_run_migrations` failure | | | | | ✅ resubmit re-runs migration | ✅ restart re-runs | ⚠️ rollback fires after 3x (A3 again) | ✅ Jason commits | ✅ pre-boot snapshot (`e862de4`) + idempotent migrations + hourly snapshot loop (§32.7) | Pre-boot snapshot is primary insurance against the asymmetric-cost case DP v2 names; hourly loop adds steady-state cover from prior boot |
| Bad DAG mutation (semantic, non-crashing) | | | | | | | | | ✅ soft gate (design only) + hourly snapshot rollback floor (§32.7) | **Soft gate not implemented yet.** Construction slice excludes `delete_goal` / `merge_goals` entirely. Hourly snapshot bounds worst-case state-loss window to backup interval |
| DB corruption mid-run (page corruption, FK orphan from buggy code path) | | | | | | | | | ✅ hourly snapshot + `verify_backup.py` `PRAGMA integrity_check` (§32.7) | Snapshot loop's online `.backup` API copies are independent of the live file; corruption surfaces in `integrity_check` rather than silently propagating |
| Bad self-modification damages durable state | | | | | | | | ✅ §32.2 substrate boundary | ✅ hourly snapshot rollback floor (§32.7) | Substrate-out-of-scope keeps most of this away; backup is the floor for whatever slips through. Worst-case loss = backup interval |
| ARC filesystem catastrophe | | | | | | | | ⚠️ ARC operator | ⚠️ **NOT covered** — backups co-located on same FS | **Offsite leg deferred per §32.7.** ARC backing storage is the failure-domain assumption Jason 2026-05-24 |
| Backup loop dies silently mid-job | | | | | | | | | ⚠️ **NOT covered** — no liveness signal | Cleanup trap handles graceful teardown; mid-job crash invisible to cognitive loop. Follow-up: `inspect_state.py` last-snapshot-age check |
| Drift-flag false-positive | | | | | | | | | ✅ auto-clear on next pass | §31 `iteration_at_creation` backfill prevents fresh-boot false-flag |
| Scout-fanout heartbeat gap | | ✅ scout `_beat` keeps `cognitive_pipeline` row fresh | ✅ 2h claim absorbs | | | | | | | First-boot log confirmation added in `e862de4` |
| Goal-id race (future 1f) | | | ⚠️ JIT `'needed'` set on drift-flagged goal then claim — read-then-write gap | | | | | | | Stage-1 is serial so currently OK; flag for 1f |
| FK constraint blocks legitimate op | | | | | | | | | ✅ DP working as intended (§23) | Not a failure mode |
| WAL file unbounded growth | | | | | | | | | ✅ `wal_autocheckpoint=1000` (`db.py:115`) | Initial draft missed this; passive bounding handles it. Explicit periodic `TRUNCATE` is belt-and-suspenders only |
| `_beat` callback exception | ✅ swallowed at call site | | | ✅ release at cycle end logs | | | | | | §27 already designed for this |
| Lost claim mid-cycle (stolen by sweep) | | | | ✅ release raises → caught + logged | | | | | | Cycle exits clean per §27 |
| Bad allowlist addition | | | | | | | | ✅ reviewed code change | | §32.5 asymmetric write/read holds |
| `seed_meta_goals.py` reruns | | | | | | | | | ✅ INSERT-OR-IGNORE | §24 explicitly idempotent |
| Structural cycle has no trigger at boot | | | | | | | | | ⚠️ no `'needed'` stamped, drift flags need 5+ iters to age | **Cold-start mismatch with Jason's expectation.** Resolve in `seed_meta_goals.py` by pre-stamping `'needed'` on selected existing goals |

⚠️ clusters as of `96e4fad`:
- A3 (rows "3 consecutive crashes" + "schema mismatch on rollback") —
  Jason-side fix, sequenced before smoke-test boot. Still dominant.
- ARC filesystem catastrophe — out of Stage-1 coverage; backups are
  co-located. Offsite leg is the §32.7 deferred follow-up; lands
  when a clean destination exists.
- Backup loop dies silently mid-job — no liveness signal in the
  cognitive pipeline today. Follow-up: extend `inspect_state.py
  status` to flag latest-snapshot age against `LEVIATHAN_BACKUP_INTERVAL`.
- Goal-id race (future 1f) — flagged for the 1f design, not Stage-1.
- Watchdog-itself-dies — §22 peer-supervisor territory, deliberately
  out of Stage-1 scope.

Resolved since the original drafting (`e862de4`):
- Cold-start structural-cycle trigger — addressed in
  `seed_meta_goals.py` (`566c4b1`) via pre-stamping of top-level
  orphans + high-task-count leaves. Resolves the original §35 G.1
  cold-start row.
- Periodic backup coverage — added via `backup_db.py` (`96e4fad`,
  §32.7). Strengthens DB-loss coverage from boot-only-snapshot to
  hourly steady-state, with a documented `verify_backup.py`
  restore-drill primitive.

### G.2 Blast-radius rings (data preservation)

Concentric view of the substrate. Inner rings hold the durable record;
each outer ring is a defense or recovery surface. Annotations call out
what's currently in scope for autonomous modification (per §32.2) and
what isn't.

```
                  ┌─────────────────────────────────────────────────┐
                  │ L8: ARC operator (last resort; OS v2 names this)│
                  │     ⚠️ explicitly the failure mode to avoid     │
                  └─────────────────────────────────────────────────┘
                  ┌─────────────────────────────────────────────────┐
                  │ L7: Watchdog 3x rollback → ~/leviathan_stable   │
                  │     ⚠️ A3: stable target pre-Stage-0 — fix      │
                  │         before smoke-test boot                  │
                  └─────────────────────────────────────────────────┘
                  ┌─────────────────────────────────────────────────┐
                  │ L6: Watchdog 900s restart (heartbeat stale)     │
                  │     reads system_heartbeats.cognitive_pipeline  │
                  └─────────────────────────────────────────────────┘
              ┌───────────────────────────────────────────────────────┐
              │ L5: Slurm iteration-loop self-resubmit                │
              │     RESUBMIT_BUFFER 30m, BRAINSTORMER_BUFFER 105m     │
              └───────────────────────────────────────────────────────┘
          ┌─────────────────────────────────────────────────────────────┐
          │ L4: _run_brainstormer_cycle try/except/finally              │
          │     release_decomposition('satisfied'|'failed'|'needed')    │
          └─────────────────────────────────────────────────────────────┘
      ┌─────────────────────────────────────────────────────────────────────┐
      │ L3: claim_heartbeat (per step) + 2h reset_stale_decompositions sweep│
      │     covers structural-cycle crash recovery + voluntary relinquish   │
      └─────────────────────────────────────────────────────────────────────┘
   ┌───────────────────────────────────────────────────────────────────────────┐
   │ L2: per-step _beat → system_heartbeats (A2)                               │
   │     brainstormer / worker / scout / reviewer all beat into the same row   │
   │     first-boot log confirms scout beats reach cognitive_pipeline row      │
   └───────────────────────────────────────────────────────────────────────────┘
┌────────────────────────────────────────────────────────────────────────────────┐
│ L1: F1 sanitizer (A1) + pydantic validation + recovery retries                 │
└────────────────────────────────────────────────────────────────────────────────┘
                ┌─────────────────────────────────────────────────┐
                │ THE DURABLE RECORD                              │
                │ ┌─────────────────────────────────────────────┐ │
                │ │ Substrate (out of autonomous scope per §32) │ │
                │ │ • schema (db.py CREATE TABLE + migrations)  │ │
                │ │ • recovery chain (watchdog.sh, ctos_setup)  │ │
                │ │ • READONLY_COMMANDS allowlist (env_adapter) │ │
                │ │     ↑ planner-read / worker-write gate      │ │
                │ │ • pre-boot DB snapshot (run_cognitive.sh)   │ │
                │ │ • periodic backup loop (backup_db.py →      │ │
                │ │   data/backups/, 24h/30d/365d retention)    │ │
                │ │ • restore-drill verify (verify_backup.py)   │ │
                │ │     ↑ backups co-located on ARC FS;         │ │
                │ │       offsite leg deferred (§32.7)          │ │
                │ └─────────────────────────────────────────────┘ │
                │ ┌─────────────────────────────────────────────┐ │
                │ │ Durable interface (forward-compat per §32.3)│ │
                │ │ • DAG: goals + goal_edges + decomp_status   │ │
                │ │ • tasks (+ goal_id NOT NULL post-1a)        │ │
                │ │ • memory_entries (FTS5)                     │ │
                │ │ • scratchpads (per goal_id)                 │ │
                │ │ • messages + messages_fts                   │ │
                │ │ • system_heartbeats, system_state, drift    │ │
                │ │ ↑ FK constraints, WAL, busy_timeout=5000,   │ │
                │ │   wal_autocheckpoint=1000                   │ │
                │ └─────────────────────────────────────────────┘ │
                │ ┌─────────────────────────────────────────────┐ │
                │ │ Mutable surface (everyday-end per §32.2)    │ │
                │ │ • prompts/*.yaml, agents.py, context.py,    │ │
                │ │   run_cognitive.py, consolidation.py,       │ │
                │ │   handler.py, env_adapter.py (allowlist     │ │
                │ │   data is strict; rest is everyday)         │ │
                │ └─────────────────────────────────────────────┘ │
                └─────────────────────────────────────────────────┘
                       ↑                       ↑
                   Worker tier            Planner tier
                   (full bash,            (brainstormer + scouts,
                   authors files)         restricted to allowlist;
                                          structural mode adds
                                          mutation tools gated by
                                          claim, no delete/merge yet)
```

The boundary §32.2's strict-end keeps autonomous-modification out of:
the **inner two boxes** (substrate + durable interface). The everyday-
end (outer box) is in scope. The asymmetric write/read line cuts
across the substrate's allowlist: workers can author scripts, planners
can only read them. Both the pre-boot snapshot and the periodic
backup loop land in the substrate ring because they are recovery
primitives on the durable record, not writable runtime surfaces;
the cognitive loop has no tool that mutates `data/backups/` or
invokes `backup_db.py`. The local-only backup destination protects
against software-fault DB loss (bad migration, errant DELETE,
cognitive-loop bug) but not against ARC filesystem catastrophe; that
gap is explicit in the matrix and §32.7 names the offsite leg as
the deferred follow-up.

### G.3 Pre-boot checklist (7 items, status as of `96e4fad`)

1. **A3** — refresh `~/leviathan_stable` (Jason-side). **Open.**
   Without it, the rollback layer is worse than absent. Sequence
   before any smoke-test boot. Largest single robustness lever.
2. **Pre-stamp `decomposition_status='needed'`** on selected existing
   goals inside `seed_meta_goals.py`. **Shipped (`566c4b1`).** Top-
   level orphans + leaves with ≥30 direct tasks (threshold matches
   §14's four 40+ task SWE-Bench leaves) get the stamp, resolving
   the cold-start mismatch with "considerable self-modification when
   it first starts."
3. **Pre-boot DB snapshot.** **Shipped (`e862de4`).** Cheap insurance
   against partial `_run_migrations` failure.
4. **Scout heartbeat empirical confirmation.** **Shipped (`e862de4`).**
   First-boot log line confirms scouts beat into the watchdog-
   readable `cognitive_pipeline` row, verifying §30's parent-gap-
   during-fanout design rather than assuming it.
5. **Periodic `PRAGMA wal_checkpoint(TRUNCATE)`.** **Retracted.**
   `db.py:115` already sets `wal_autocheckpoint=1000`; growth is
   bounded passively. Belt-and-suspenders only if a long-running
   reader holds checkpoint progress back for extended periods.
6. **Periodic backup loop with verify-restore drill.** **Shipped
   (`96e4fad`, §32.7).** `backup_db.py` launched as background process
   by `run_cognitive.sh`; `verify_backup.py` for ad-hoc restore-drill
   verification. **Pre-launch action**: run `verify_backup.py` once
   within the first hour to confirm the loop is producing usable
   snapshots before assuming the steady-state coverage holds.
7. **Apply `seed_meta_goals.py` + `seed_self_knowledge.py`** against
   the production DB before launch. **Open (sequenced after A3).**
   Both ship as idempotent dry-run-default scripts (`566c4b1`,
   `d4e0a8a`); the live `--apply` step is the operator action that
   actually lands the meta-goal layer + self-knowledge memory
   entries + cold-start stamps.

### G.4 Corrections to the initial drafting

- Item 5 (periodic WAL checkpoint) was initially proposed as a real
  gap. Audit-during-implementation surfaced `wal_autocheckpoint=1000`
  in `_get_connection`; the auto-checkpoint handles bounded growth
  passively. Retracted; mode added to the matrix as covered rather
  than gapped.
- Item 1 (A3) is restated as the **largest** remaining robustness
  lever, not just one of five. A bad rollback during first-hours
  self-modification is the case that converts a recoverable error
  into a forced cliff. §34 already calls A3 out; this section
  underlines it.

### G.5 What this review did NOT cover

- Per-failure-mode probability estimates. The matrix marks coverage
  but does not weight cells by likelihood. Empirical signal from
  the smoke-test boot will inform the first real prioritization
  beyond "A3 is the dominant lever."
- Stage-2+ peer-supervisor coverage (§22) — out of Stage-1 scope by
  design, but worth re-running this matrix once the supervisor
  shape lands so the watchdog-itself-dies row is no longer
  ⚠️ Jason.
- Cross-cutting interactions where two layers both fire (e.g.
  watchdog restart during a structural cycle whose claim ages out
  during the restart window). Worth tracing once empirical traces
  exist; speculation pre-boot risks designing against scenarios
  that don't happen.
- ARC-side infrastructure failure modes (filesystem catastrophe,
  Slurm controller crash, node hardware failure mid-job). The
  periodic backup loop's local-only destination is honest about
  not covering these; the matrix and rings reflect that as ⚠️
  rather than papered-over with assumed coverage. The offsite
  backup leg (§32.7 deferred follow-up) is the response if/when
  a clean destination exists. Stage-2+ peer-supervisor (§22)
  also helps with the Slurm-controller and node-hardware sub-
  cases by giving the system a sibling pipeline to fall over to.
- Backup-loop liveness monitoring. The cleanup trap handles
  Slurm-job teardown, but a backup process crashing mid-job is
  currently invisible to the cognitive pipeline. Cheapest fix:
  `inspect_state.py status` extension that flags latest-snapshot
  age against `LEVIATHAN_BACKUP_INTERVAL` — surfaces "loop has
  not fired in N intervals" without adding a heartbeat protocol.

This review is a Stage-1-boot artifact, not a durable invariant. The
file pointers and layer counts will go stale as the architecture
evolves; the discipline (enumerate failures, map to layers, look for
empty cells) regenerates the artifact when the substrate moves.

---

## Section H — First live bring-up: log analysis + fixes (2026-05-29)

*Written after reviewing the runtime log from the first real K2.6 bring-up
(Slurm job 536614, owl055, started 2026-05-28 21:03 EDT). This is the log
review Sections A–G deferred ("log review deferred so we know what to look
for first"). The run was halted manually after ~54 iterations on Gemini's
recommendation — not a crash; the log just ends mid-cycle. The pipeline
stayed up the whole time and did real work (12 tasks marked done, 4 v2.3
memories, structural decomposition of the SWE-Bench goal), so the headline
is a productivity collapse, not a failure to boot.*

### H.1 The falsified premise (root of most findings)

The entire 1a.5 accommodation package assumed *"K2.6 internal deliberation
is ~5–15 min per call."* The log flatly contradicts it. Across 1,266 calls:

| Metric | Value |
|---|---|
| Median call latency | **2.0 s** |
| Mean | ~5.7 s |
| Max (slowest single call in the run) | **66.4 s** |
| Total API wall-clock | 120 min |

K2.6 still reasons heavily — it just does it fast. **0 of 1,266 calls had
zero reasoning**; the model emitted **2.3× more reasoning than output**
(2.12M reasoning chars vs 936K content chars), up to 20,587 reasoning chars
(~5.1K tokens) in a single 42 s call. Reasoning scales with step difficulty:
mechanical retrieval steps (~49% of calls, <2 s) emit ~175 reasoning chars;
the ~5% of calls that are genuine decisions emit ~15K. The 69 slowest calls
spent their entire first 30 s emitting pure reasoning before any output —
"think first, answer second," just at seconds-scale, not minutes.

The speed is **not** an artifact of disabling thinking: the `thinking:false`
config is commented out everywhere and 1,257/1,266 calls produced >50 chars
reasoning. If earlier K2.6 sessions genuinely ran multi-minute (Jason
observed this), the change is on ARC/Moonshot's side. Note: no earlier run
has reasoning-token data — that instrumentation (1a.5 item 4) first shipped
on this branch, so the May-28 log is the first dataset with reasoning
visibility. The only measured prior baseline is K2.5 (§3): ~10 s/call avg,
decisions 22–34 s, one 608 s outlier. K2.6-now is in the same ballpark as
K2.5, not 30–90× slower as the premise assumed.

**Implication:** the binding constraint flipped from *walltime-per-cycle* to
*request rate*. The 105-min cycle buffer and 900 s watchdog timeout are now
oversized belt-and-suspenders (keep them; cost ~0) rather than load-bearing.

### H.2 Findings, by severity

1. **Step-budget starvation (dominant).** The 1a.5 `max_steps` 30→12 cut was
   justified by the false latency premise. Worse, only the config + agents.py
   nudges were cut to 12 — the brainstormer prompt body still documented a
   30-step / 4-phase rhythm and told the model "you have 30 steps total." The
   model planned for a decision phase it never reached: **~40% of cycles
   (21/54) hit the step ceiling**, and **~8% (4) returned None** (fully wasted
   cycles). FIXED — see H.3.1.

2. **Structural mode never started.** The §7 construction-quality slice's
   stated first capability ("recognize the DAG is bad and work on it") never
   ran at boot. Root cause: structural cycles were dispatched only as a
   last-resort idle fallback (P5 + no-project branch), reached only with zero
   pending/failed tasks and `stuck_iterations < 2`. The system booted onto an
   active project with pending+failed work and ground through P2/P3/P4 for
   ~50 of 54 iterations. `"No active project"` appears **once** in the whole
   log. This inverts §16.6's own ordering (`structural > worker_dispatch`).
   When structural cycles *did* fire (4×), they worked correctly (decomposed
   the SWE-Bench goal into well-formed children) — so the gap was dispatch
   priority, not capability. FIXED — see H.3.2.

3. **Scratchpad usage: zero.** `scratchpad_write`/`scratchpad_append` called
   **0 times**. The pad rendered in context only 5× and read ~27 tokens (empty
   placeholder) every time. Downstream of #1 and #2: cycles were cut off before
   reaching a checkpoint-worthy state, and the strongest pad-write trigger (the
   structural wind-down nudge) never fired because structural cycles were rare
   and short. Tools *are* documented in the prompt (manifest line 53 + the
   addendum), so this is behavioral, not a missing affordance. Expected to
   improve with #1/#2 fixes; VERIFY next run (H.4).

4. **Burst rate-limit hit.** A worker tripped the 30 req/min burst ceiling
   ("made 30 requests to Kimi-K2.6"). In the fast-call regime the per-minute
   burst — not the loose 1000/hr — is the real constraint, and 1d (rate-aware
   scheduler) isn't built. Not fixed; see H.5.

5. **`active_root` UnboundLocalError (regression).** Heartbeat read
   `active_root` on iteration 1 before its first assignment; non-fatal but a
   re-appearance of a Stage-0-fixed bug class. FIXED — H.3.1.

6. **FTS5 memory-write data loss.** `_find_similar_memories` built an OR-joined
   MATCH query from raw content words; a word like `NOT`/`AND`/`NEAR` parsed as
   an operator → "fts5: syntax error near NOT" → memory silently dropped (2×).
   FIXED — H.3.1.

7. **Drift flags re-fire forever.** Every consolidation logs `↻38 re-fired,
   +0 emitted, -0 cleared` — nothing consumes them (full 1g not wired). Benign
   now; will mislead later. Not fixed.

8. **Thin task handoffs.** Many subtasks created with "insufficient context
   (found 1/5 required elements)"; handler only warns. Partly downstream of #1.
   Mitigated (prompt-only) — H.3.3.

9. **Environment drift.** Preflight reports Python 3.12.12; project target was
   3.10.12 (§11). No crashes resulted. Confirm whether prod moved to 3.12 (if
   so, the "no 3.12-only syntax" rule is moot).

### H.3 Fixes shipped this session (branch `claude/review-stage-1-briefing-wLMEi`)

**H.3.1 — Step budget + two bugs (`8955f65`)**
- `max_steps` 12→30 in brainstormer.yaml, re-aligning the cap with the prompt
  body's documented phases; agents.py phase nudges moved to 5/18/26/29.
- `active_root` initialized to `None` before the main loop.
- `_find_similar_memories` strips FTS5 boolean keywords (matches
  `sanitize_fts_query`).

**H.3.2 — Structural prioritization (`ffadb8f`)**
- Boot-time structural drain (`_boot_structural_drain`): before the main loop,
  run structural cycles until DAG debt clears or `BOOT_STRUCTURAL_MAX_CYCLES`
  (8). Polls Matrix between cycles; bails if Jason messages.
- In-loop PRIORITY 1.5: structural debt outranks leaf/decompose/re-strategize,
  below message handling. Budgeted via `_structural_budget_allows`
  (`STRUCTURAL_MAX_PER_WINDOW`=3 per `STRUCTURAL_WINDOW_ITERS`=10) so task work
  keeps ~70% of iterations. All thresholds env-overridable.

**H.3.3 — Deep structural thinking + handoff quality (`276c1b5`)**
- Structural cycles token-throttle instead of step-cap (§1g item 9): wind-down
  nudge at pct_80k ≥ 65%, hard force-flush at 100% (80K), safety ceiling 60
  steps. Step-counted 4-phase nudges skipped in structural mode. Normal cycles
  unchanged at 30. This closed the prompt/code mismatch where the addendum
  promised "no step budget" but the loop capped at 30.
- Decomposition + worker_prompt prompt guidance strengthened: a worker sees
  ONLY the context field, so it must carry ≥2 of {file paths, code snippets,
  findings, decisions, rejected approaches}; thin context = explore more before
  handing off.

### H.4 Next-run verification checklist

Bring the system up and confirm the fixes land empirically. The point of each
item is to check the *behavior*, not just that the code runs.

1. **Step budget.** Brainstormer steps print `/30`; cycles self-terminate well
   before 30 (the §3 prior median was ~16). Step-limit-hit rate should fall far
   below the 40% seen here; None-returns toward zero.
2. **Structural-first.** Boot log shows `🧬 Boot structural drain …`; structural
   cycles dispatch via the new PRIORITY 1.5 path during normal operation, not
   just when idle. The four 40+ task SWE-Bench leaves get attention.
3. **Deep structural cycles.** At least some structural cycles run past 30 steps
   and/or trip the `🔻 Structural wind-down nudge` — evidence the token-throttle
   is doing real work rather than the old 30-cap silently binding.
4. **Scratchpad usage (was zero).** `scratchpad_write`/`scratchpad_append` fire;
   pad size grows past the ~27-token empty placeholder; later cycles show the
   pad carrying real content across invocations. If still ~zero after the budget
   fixes, add a base-prompt "checkpoint to the pad before ending mid-deliberation"
   nudge (deliberately deferred — don't add prompt weight until data shows it's
   needed).
5. **Task-handoff context.** "insufficient context (found N/5)" warnings drop.
   If still frequent, escalate Part 2 from prompt-nudge to soft enforcement
   (bounce a thin subtask once for revision) — not done yet to avoid retry loops.
6. **Burst rate limit.** Watch for "Rate limit exceeded … 30 requests". If it
   recurs, 1d (rate-aware scheduler, H.5) moves from deferred to required.
7. **Latent-bug confirms.** No `active_root` heartbeat error at startup; no
   "fts5: syntax error near NOT" on memory writes.

### H.5 Still open after this session

- **1d rate-aware scheduler.** Reclassified from "deferred" to near-term: in the
  fast-call regime the 30 req/min burst is the binding constraint, and nothing
  throttles it. Its thresholds should be designed around per-minute bursts, not
  the loose 1000/hr the briefing assumed.
- **Drift-flag consumption (full 1g).** The 38 perpetually re-firing flags need
  the structural cycle to actually read and clear them.
- **Sections A–G must-fix items** (A1 sanitizer re-port, A2 per-step heartbeats
  + 900 s timeout, A3 refresh `~/leviathan_stable`, A4 consolidation None-coerce)
  were NOT part of this session's scope and remain as triaged there. A3 is still
  the dominant robustness lever.
- **Scratchpad base-prompt nudge** and **task-handoff soft enforcement** — both
  parked behind next-run data (H.4 items 4–5).

### H.6 First post-fix run (537173) — full clean-exit log verification

Full-log re-grade of the H.3 fixes; supersedes §45's partial-snapshot scorecard.
Narrative + design fallout in briefing §46. Job 537173, owl047, 2026-05-29.

| H.4 item | Verdict (full log) | Evidence |
|---|---|---|
| 1 Step budget | **MIXED** | `/12` gone, cap=30; but 6/15 normal cycles still hit 30; 3 None (2 rate-limit-induced) |
| 2 Structural-first | **GREEN** | 11 structural cycles, in-loop (cyc −2…22) |
| 3 Deep structural | **PARTIAL** | one 60/60 cycle but unproductive; 🔻 wind-down never fired (max 38.6% of 80k) |
| 4 Scratchpad | **GREEN** | 12 writes / 7 goals; distill-on-done fired |
| 5 Handoff | **GREEN** | 2 thin-context warnings / 9 dispatches |
| 6 Burst rate limit | **RED** | hit 3× incl. steady-state 02:03/02:11 → 1d required, now built |
| 7 Latent bugs | **GREEN** | no `active_root`, no `fts5` |

New failure modes surfaced:

- **`restart_system` relaunch broken** — run_cognitive.py:1790 hardcoded a
  nonexistent `run_cognitive_w_credentials.sh`; the relaunch sbatch fails and the
  loop `break`s regardless → every restart = a silent exit-0 outage (the actual
  537173 exit). FIXED (`b660cb4`): env-driven launcher default `run_cognitive.sh`
  + existence pre-check + don't break on failed relaunch.
- **`mark_goal_done` feedback gap** confirmed on full data (30 calls / 4
  double-marked, L293-438). FIXED (`b660cb4`), tool-local.
- **Burst rate limit** confirmed steady-state, not boot-only (L3916/4770). 1d
  BUILT (`febdae5`, `rate_limiter.py`) — per-minute pacer at the call chokepoint.
- **Read-only validator** (env_adapter.py:100 redirect regex hits quoted `>`;
  :169 names the wrong token) false-rejects legal commands → ~41 wasted steps.
  Deferred to its own session.
- **Retrieval 100% `global_fallback`** (0/26 lineage) — 1a lineage inert. Open.
- "Recent messages not rendered" — **not a bug** (model misread the manifest TOC;
  content is in `assemble_user_content`).

Net: items 1/2/4/5/7 green, #3 partial, #6 was the build-1d trigger (done). The
self-mod deploy cliff (the broken restart + the model's inability to confirm its
own promotion) motivated the promote-and-confirm + governance design —
`PROMOTE_CONFIRM_MVP_SPEC.md`, `SELF_MOD_GOVERNANCE_SPEC.md`, briefing §46.

