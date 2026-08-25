#!/usr/bin/env bash
# ============================================================================
# ctOS Watchdog — Leviathan v2.3
# ============================================================================
# "Sometimes you need a vigilante to watch the vigilantes." — Claude's confabulated yet thematically accurate summarizing quote of watch_dogs (2014)
# "I don't look back anymore. I don't regret. I look forward. Everything is connected, and I'll use that to expose, to protect, and if necessary... to punish. Haven't you heard? I'm the Vigilante." — watch_dogs (2014)
#
# A standalone monitor that runs as a separate Slurm job (or cron).
# Watches the cognitive pipeline for crash loops and self-modification
# failures, rolls back to a known-good checkpoint when things go wrong,
# and notifies Jason via Matrix.
#
# This script should NEVER be modified by the agent. Store it outside
# the agent's working directory or make it read-only.
#
# Usage:
#   sbatch watchdog.sh                    # Run as Slurm job
#   bash watchdog.sh                      # Run interactively
#   WATCHDOG_ONCE=1 bash watchdog.sh      # Single health check (for cron)
#
# Credentials come from $LEVIATHAN_DIR/.env (same file the pipeline uses;
# sourced below) or the inherited environment — NEVER hardcoded here:
#   MINI_DB_PATH              — path to cognitive_run.db
#   MINI_MATRIX_HOMESERVER    — Matrix server URL
#   MINI_MATRIX_USERNAME      — Matrix bot username
#   MINI_MATRIX_PASSWORD      — Matrix bot password
#   MINI_MATRIX_ROOM_ID       — Matrix room ID
# Without them the watchdog still runs — Matrix notifications degrade to
# a logged warning; DB-side alerts and restarts are unaffected.
#
# Optional env vars:
#   WATCHDOG_INTERVAL         — seconds between checks (default: 120)
#   WATCHDOG_CRASH_THRESHOLD  — consecutive crashes before rollback (default: 3)
#   WATCHDOG_BOOT_GRACE       — seconds to wait after boot before checking (default: 180)
#   LEVIATHAN_DIR             — agent working directory (default: ~/leviathan_v2.3)
#   LEVIATHAN_STABLE_DIR      — stable checkpoint directory (default: ~/leviathan_stable)
#   LEVIATHAN_QUARANTINE_DIR  — where broken code goes (default: ~/leviathan_quarantine)
#   LEVIATHAN_SLURM_SCRIPT    — script to resubmit the pipeline (default: run_cognitive.sh)
#   WATCHDOG_ONCE             — if set, run one check and exit
#
# ============================================================================
# SLURM DIRECTIVES (uncomment and adjust for your cluster)
# ============================================================================
#SBATCH --job-name=ctOS-watchdog
#SBATCH --account=jason
#SBATCH --time=48:00:00
#SBATCH --partition=normal_q
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --output=logs/watchdog_%j.log
#SBATCH --error=logs/watchdog_%j.log
# ============================================================================

set -euo pipefail

# ── Configuration ──────────────────────────────────────────────────────────

WATCHDOG_INTERVAL="${WATCHDOG_INTERVAL:-120}"
CRASH_THRESHOLD="${WATCHDOG_CRASH_THRESHOLD:-3}"
BOOT_GRACE="${WATCHDOG_BOOT_GRACE:-180}"
WATCHDOG_HEARTBEAT_TIMEOUT="${WATCHDOG_HEARTBEAT_TIMEOUT:-900}"
# Resolve the agent dir the same way run_cognitive.sh resolves its launcher:
# prefer an explicit LEVIATHAN_DIR, else the Slurm submit dir (where
# `sbatch watchdog.sh` was run from = the checkout), else the legacy default.
# Hard-defaulting to ~/leviathan_v2.3 made the watchdog look for the pipeline
# (and its DB) in the wrong place when the checkout lives elsewhere.
LEVIATHAN_DIR="${LEVIATHAN_DIR:-${SLURM_SUBMIT_DIR:-$HOME/leviathan_v2.3}}"
STABLE_DIR="${LEVIATHAN_STABLE_DIR:-$HOME/leviathan_stable}"
QUARANTINE_DIR="${LEVIATHAN_QUARANTINE_DIR:-$HOME/leviathan_quarantine}"
SLURM_SCRIPT="${LEVIATHAN_SLURM_SCRIPT:-run_cognitive.sh}"

# ── Credentials: sourced from .env, NEVER hardcoded ────────────────────────
# Hardcoded Matrix credentials lived right here until 2026-07-13; they are
# still in git history until the password is rotated (OPEN_ITEMS). The
# watchdog reads the same gitignored .env the pipeline reads
# (run_cognitive.sh pattern), and stays functional without it — Matrix
# notifications degrade to a logged warning inside notify_matrix; DB
# alerts, health checks, and restarts don't need credentials.
if [[ -f "$LEVIATHAN_DIR/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source "$LEVIATHAN_DIR/.env"
    set +a
else
    echo "[ctOS] ⚠️  No .env at $LEVIATHAN_DIR/.env — Matrix notifications will be unavailable" >&2
fi

DB_PATH="${MINI_DB_PATH:-$LEVIATHAN_DIR/data/cognitive_run.db}"

# Internal state
CONSECUTIVE_CRASHES=0
LAST_KNOWN_JOB_ID=""
WATCHDOG_START=$(date +%s)
SILENCE_NOTIFIED_AT=0        # epoch-seconds when we last sent a silence alert
SILENCE_NOTIFY_INTERVAL=7200 # don't re-alert until this many MORE seconds of silence

# ── Logging ────────────────────────────────────────────────────────────────

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [ctOS] $*"
}

log_warn() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [ctOS] ⚠️  $*" >&2
}

log_crit() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [ctOS] 🚨 $*" >&2
}

# ── Matrix Notification ────────────────────────────────────────────────────
# Uses curl directly — no dependency on the agent's Python code.
# This is intentional: the watchdog must work even if the agent's code is broken.

notify_matrix() {
    local message="$1"
    local homeserver="${MINI_MATRIX_HOMESERVER:-}"
    local room_id="${MINI_MATRIX_ROOM_ID:-}"
    local username="${MINI_MATRIX_USERNAME:-}"
    local password="${MINI_MATRIX_PASSWORD:-}"

    if [[ -z "$homeserver" || -z "$room_id" || -z "$username" || -z "$password" ]]; then
        log_warn "Matrix credentials not set — cannot notify Jason"
        return 1
    fi

    # Login to get access token
    local login_response
    login_response=$(curl -s -X POST "${homeserver}/_matrix/client/r0/login" \
        -H "Content-Type: application/json" \
        -d "{\"type\":\"m.login.password\",\"user\":\"${username}\",\"password\":\"${password}\"}" \
        2>/dev/null) || {
        log_warn "Matrix login request failed"
        return 1
    }

    local access_token
    access_token=$(echo "$login_response" | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null)

    if [[ -z "$access_token" ]]; then
        log_warn "Matrix login failed — no access token"
        return 1
    fi

    # URL-encode room_id (replace ! and : with percent-encoding)
    local encoded_room
    encoded_room=$(python3 -c "import urllib.parse; print(urllib.parse.quote('${room_id}'))" 2>/dev/null)

    # Send message (plain text — no E2EE from the watchdog, keeps it simple)
    local txn_id
    txn_id="watchdog_$(date +%s%N)"

    curl -s -X PUT \
        "${homeserver}/_matrix/client/r0/rooms/${encoded_room}/send/m.room.message/${txn_id}" \
        -H "Authorization: Bearer ${access_token}" \
        -H "Content-Type: application/json" \
        -d "{\"msgtype\":\"m.text\",\"body\":\"${message}\"}" \
        >/dev/null 2>&1 || {
        log_warn "Matrix message send failed"
        return 1
    }

    log "Matrix notification sent"
    return 0
}

# ── Database Queries ───────────────────────────────────────────────────────
# Direct SQLite queries — no dependency on agent's db.py

_sqlite_py() {
    # Stand-in for the sqlite3 CLI, which is NOT installed on ARC's compute
    # nodes. Verified absent on owl068 (2026-08-21); it WAS present on
    # owl038, where this watchdog last ran successfully in July — so this is
    # a node-to-node portability failure, not a regression in the script.
    #
    # The failure mode it caused is the dangerous kind: every DB read
    # returned "command not found", check_heartbeat scored every pass as
    # INDETERMINATE, and the watchdog then logged "✅ Pipeline healthy"
    # unconditionally. It could not have detected a dead pipeline. It
    # defaulted to "healthy" rather than "dead", so it never spawned a
    # duplicate (the job-627308 guard held) — it was inert, not harmful.
    #
    # python3 is guaranteed present (the pipeline is written in it), and its
    # bundled sqlite3 is 3.51.1 with FTS5. Emits '|'-separated rows on
    # stdout and exits non-zero on error, matching the CLI contract the
    # callers below were written against.
    local db="$1"; local query="$2"
    python3 - "$db" "$query" <<'PY_SQLITE_EOF'
import sys, sqlite3
db, query = sys.argv[1], sys.argv[2]
try:
    con = sqlite3.connect(db, timeout=5.0)
    cur = con.execute(query)
    rows = cur.fetchall()
    con.commit()
    con.close()
except Exception as e:
    print(f"sqlite error: {e}", file=sys.stderr)
    sys.exit(1)
for row in rows:
    print("|".join("" if v is None else str(v) for v in row))
PY_SQLITE_EOF
}

db_query() {
    # NOTE: always "succeeds" — errors collapse into empty output. Fine for
    # informational reads; NEVER use it for a query whose empty result
    # triggers an actuator (use db_query_strict below). The .timeout makes
    # sqlite wait out a write lock instead of failing instantly with
    # SQLITE_BUSY — the pipeline writes to this DB constantly.
    local query="$1"
    if [[ ! -f "$DB_PATH" ]]; then
        echo ""
        return 1
    fi
    _sqlite_py "$DB_PATH" "$query" 2>/dev/null || echo ""
}

db_query_strict() {
    # Like db_query, but fails loudly: non-zero exit when the query could not
    # run (DB missing, locked past the busy timeout, corrupt), so callers can
    # tell "no rows" (rc 0, empty output) from "couldn't ask" (rc != 0).
    # db_query's error-collapse is how a transient SQLITE_BUSY read became
    # "No heartbeat found" on a HEALTHY pipeline and a duplicate job got
    # submitted alongside it (job 627308, 2026-07-13).
    local query="$1"
    if [[ ! -f "$DB_PATH" ]]; then
        return 1
    fi
    _sqlite_py "$DB_PATH" "$query" 2>/dev/null
}

get_recent_errors() {
    # Count system messages containing error indicators in the last N minutes
    local minutes="${1:-5}"
    db_query "SELECT COUNT(*) FROM messages
              WHERE sender = 'system'
              AND created_at > datetime('now', '-${minutes} minutes')
              AND (content LIKE '%consecutive errors%'
                   OR content LIKE '%Shutting down%'
                   OR content LIKE '%RESTART_EXECUTED%'
                   OR content LIKE '%Unhandled startup exception%');"
}

get_last_message_age_seconds() {
    # How many seconds since the last message of any kind
    local last_ts
    last_ts=$(db_query "SELECT strftime('%s', created_at) FROM messages ORDER BY created_at DESC LIMIT 1;")
    if [[ -z "$last_ts" ]]; then
        echo "999999"
        return
    fi
    local now_ts
    now_ts=$(date +%s)
    echo $(( now_ts - last_ts ))
}

get_restart_loop_count() {
    # DEPRECATED: Use check_heartbeat() instead for reliable pipeline health detection
    # This function scrapes logs for RESTART_EXECUTED messages which is unreliable
    # Kept for backward compatibility during transition to heartbeat-based detection
    # Count [RESTART_EXECUTED] messages in the last 10 minutes
    db_query "SELECT COUNT(*) FROM messages
              WHERE sender = 'system'
              AND content LIKE '%RESTART_EXECUTED%'
              AND created_at > datetime('now', '-10 minutes');"
}

# ── Heartbeat-based Detection (new in v2.3) ───────────────────────────────────

check_heartbeat() {
    # Check if the cognitive pipeline heartbeat is fresh
    # Returns: 0 if heartbeat is fresh, 1 if stale/missing, 2 if table doesnt
    # exist, 3 if the DB could not be queried (locked/busy). 3 is evidence
    # about the DB, not the pipeline — it must never count as a crash: on
    # 2026-07-13 a single failed read was scored as "no heartbeat" and a
    # second pipeline (job 627308) was submitted next to a healthy one.
    local component="${1:-cognitive_pipeline}"
    local timeout="${2:-$WATCHDOG_HEARTBEAT_TIMEOUT}"

    if [[ ! -f "$DB_PATH" ]]; then
        log_warn "  DB not found, cannot check heartbeat"
        return 2
    fi

    # Check if heartbeat table exists
    local table_exists
    if ! table_exists=$(db_query_strict "SELECT name FROM sqlite_master WHERE type='table' AND name='system_heartbeats';"); then
        log_warn "  Heartbeat query failed (DB locked/busy?) — indeterminate, not a verdict"
        return 3
    fi
    if [[ -z "$table_exists" ]]; then
        log "  Heartbeat table not found (backward compatibility mode)"
        return 2
    fi

    # Get seconds since last heartbeat
    local last_beat_ts
    if ! last_beat_ts=$(db_query_strict "SELECT strftime('%s', last_beat) FROM system_heartbeats WHERE id='"$component"';"); then
        log_warn "  Heartbeat query failed (DB locked/busy?) — indeterminate, not a verdict"
        return 3
    fi

    if [[ -z "$last_beat_ts" ]]; then
        log_warn "  No heartbeat found for $component"
        return 1
    fi
    
    local now_ts
    now_ts=$(date +%s)
    local age=$(( now_ts - last_beat_ts ))
    
    if [[ $age -gt $timeout ]]; then
        log_crit "  STALE HEARTBEAT: $component is $age seconds old (threshold: $timeout)"
        return 1
    fi
    
    log "  Heartbeat fresh: $component is $age seconds old"
    return 0
}

get_heartbeat_age() {
    # Get the age of the last heartbeat in seconds
    local component="${1:-cognitive_pipeline}"
    
    if [[ ! -f "$DB_PATH" ]]; then
        echo "999999"
        return
    fi
    
    local last_beat_ts
    last_beat_ts=$(db_query "SELECT strftime('%s', last_beat) FROM system_heartbeats WHERE id='"$component"';")
    
    if [[ -z "$last_beat_ts" ]]; then
        echo "999999"
        return
    fi
    
    local now_ts
    now_ts=$(date +%s)
    echo $(( now_ts - last_beat_ts ))
}

notify_db() {
    local content="$1"
    if [[ -f "$DB_PATH" ]]; then
        # Escape single quotes by replacing each ' with two ''
        local escaped_content
        escaped_content=$(echo "$content" | sed "s/'/''/g")
        _sqlite_py "$DB_PATH" "INSERT INTO messages (sender, content) VALUES ('system', '[ctOS] ${escaped_content}');" >/dev/null 2>&1 || true
    fi
}

write_watchdog_heartbeat() {
    # Watchdog liveness signal (PROMOTE_CONFIRM_MVP_SPEC §5.4). The agent's
    # restart_watchdog tool reads this 'watchdog' row's age (via the DB) to
    # decide whether the promoter is down. Upserted once per pass.
    if [[ -f "$DB_PATH" ]]; then
        _sqlite_py "$DB_PATH" "INSERT INTO system_heartbeats (id, component, last_beat, metadata)
            VALUES ('watchdog', 'watchdog', CURRENT_TIMESTAMP, NULL)
            ON CONFLICT(id) DO UPDATE SET last_beat = CURRENT_TIMESTAMP;" 2>/dev/null || true
    fi
}

# ── Pipeline Job Detection ─────────────────────────────────────────────────

find_pipeline_job() {
    # Find the running cognitive pipeline Slurm job
    # Looks for jobs with the expected name pattern
    local job_id
    job_id=$(squeue -u "$USER" -h -o "%i %j" 2>/dev/null | grep -i "cognitive\|leviathan\|pipeline" | head -1 | awk '{print $1}')
    if [[ -n "$job_id" ]]; then
        echo "$job_id"
        return 0
    fi
    # Fallback: check if run_cognitive.py is running as a process
    if pgrep -f "python.*run_cognitive.py" >/dev/null 2>&1; then
        echo "local"
        return 0
    fi
    echo ""
    return 1
}

is_pipeline_running() {
    local job_id
    job_id=$(find_pipeline_job)
    [[ -n "$job_id" ]]
}

# ── Staged Changes Validation ──────────────────────────────────────────────

validate_staged_changes() {
    local staged_dir="$LEVIATHAN_DIR/.staged"

    local have_py have_yaml
    # NOTE: append '|| true' — a bare `var=$(ls ...)` whose ls finds nothing
    # returns non-zero, and under `set -euo pipefail` (top of file) that aborts
    # the whole watchdog on the first loop pass (the .staged dir is empty in the
    # common case). The original code hid the ls inside an `if` condition, where
    # set -e is suppressed; this assignment form is not, so it must not fail.
    have_py="$(ls "$staged_dir"/*.py 2>/dev/null || true)"
    have_yaml="$(ls "$staged_dir"/*.yaml 2>/dev/null || true)"
    if [[ ! -d "$staged_dir" ]] || { [[ -z "$have_py" ]] && [[ -z "$have_yaml" ]]; }; then
        # No staged changes — nothing to do. NOTE: must check BOTH .py and
        # .yaml — a prompt-only self-mod stages only .yaml, and skipping it
        # here meant prompt changes were never promoted (PROMOTE_CONFIRM_MVP).
        return 0
    fi

    log "Found staged changes, validating..."

    local all_valid=true

    # Age check: refuse if staged file is older than the live file
    for f in "$staged_dir"/*.py "$staged_dir"/*.yaml; do
        [[ -e "$f" ]] || continue
        local basename=$(basename "$f")
        local live_file=""
        [[ "$f" == *.py ]] && live_file="$LEVIATHAN_DIR/$basename"
        [[ "$f" == *.yaml ]] && live_file="$LEVIATHAN_DIR/prompts/$basename"
        
        if [[ -f "$live_file" ]]; then
            if [[ "$live_file" -nt "$f" ]]; then
                log_crit "  STALE STAGED FILE: live $basename is newer than staged copy"
                all_valid=false
            fi
        fi
    done

    for f in "$staged_dir"/*.py; do
        [[ -e "$f" ]] || continue  # nullglob-safe: no .py staged
        local basename
        basename=$(basename "$f")
        log "  Validating: $basename"

        # Syntax check
        if ! python3 -c "import py_compile; py_compile.compile('$f', doraise=True)" 2>/dev/null; then
            log_crit "  SYNTAX ERROR in $basename"
            all_valid=false
            continue
        fi

        # Import check — try importing in isolation
        # This catches missing dependencies and top-level errors
        if ! python3 -c "
import sys, importlib.util
spec = importlib.util.spec_from_file_location('_check', '$f')
mod = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(mod)
except SystemExit:
    pass  # Some modules call sys.exit in __main__ guards
except Exception as e:
    print(f'Import error: {e}', file=sys.stderr)
    sys.exit(1)
" 2>/dev/null; then
            log_crit "  IMPORT ERROR in $basename"
            all_valid=false
            continue
        fi
        # Cross-module import check - verify exports exist and modules can import each other
        if ! PYTHONPATH="$staged_dir:${PYTHONPATH:-}" python3 -c "
import sys
errors = []

# Test agents exports
try:
    from agents import BrainstormerOutput, WorkerAction, ReviewerOutput, HandlerResult
except ImportError as e:
    errors.append(f\"agents: {e}\")

# Test db exports
try:
    from db import MiniDatabase, make_id
except ImportError as e:
    errors.append(f\"db: {e}\")

# Test prompt_loader exports
try:
    from prompt_loader import PromptLoader
except ImportError as e:
    errors.append(f\"prompt_loader: {e}\")

# Test matrix_client exports
try:
    from matrix_client import SimpleMatrixClient, MockMatrixClient
except ImportError as e:
    errors.append(f\"matrix_client: {e}\")

# Test context exports
try:
    from context import ContextBuilder, ContextManifest, ContextTools
except ImportError as e:
    errors.append(f\"context: {e}\")

# Test consolidation exports
try:
    from consolidation import ConsolidationEngine
except ImportError as e:
    errors.append(f\"consolidation: {e}\")

# Test handler exports
try:
    from handler import safe_matrix_send, safe_matrix_send_file
except ImportError as e:
    errors.append(f\"handler: {e}\")

if errors:
    for err in errors:
        print(f\"CROSS-MODULE IMPORT ERROR: {err}\", file=sys.stderr)
    sys.exit(1)
" 2>/dev/null; then
            log_crit "  CROSS-MODULE IMPORT ERROR in $basename - missing exports or broken inter-module dependencies"
            all_valid=false
            continue
        fi

        log "  ✅ $basename passed"
    done

    # ── Validate staged prompt YAML (PROMOTE_CONFIRM_MVP) ──
    # Prompts hot-reload into the live process, so a malformed prompt must
    # never be promoted. Check it parses and carries the required fields the
    # PromptLoader enforces (role, system_prompt).
    for f in "$staged_dir"/*.yaml; do
        [[ -e "$f" ]] || continue  # nullglob-safe: no .yaml staged
        local ybase
        ybase=$(basename "$f")
        log "  Validating prompt: $ybase"
        if ! python3 -c "
import sys, yaml
try:
    d = yaml.safe_load(open('$f'))
except Exception as e:
    print(f'YAML parse error: {e}', file=sys.stderr); sys.exit(1)
if not isinstance(d, dict):
    print('YAML is not a mapping', file=sys.stderr); sys.exit(1)
for field in ('role', 'system_prompt'):
    if field not in d:
        print(f'missing required field: {field}', file=sys.stderr); sys.exit(1)
" 2>/dev/null; then
            log_crit "  INVALID PROMPT YAML in $ybase"
            all_valid=false
            continue
        fi
        log "  ✅ $ybase passed"
    done

    if $all_valid; then
        log "  Running offline test suite on staged changes..."
        local test_dir=$(mktemp -d)
        cp "$LEVIATHAN_DIR"/*.py "$test_dir/"
        cp -r "$LEVIATHAN_DIR"/prompts "$test_dir/"
        cp -r "$LEVIATHAN_DIR"/.git "$test_dir/" 2>/dev/null || true
        cp "$LEVIATHAN_DIR"/.env "$test_dir/" 2>/dev/null || true
        
        if [[ -n "$have_py" ]]; then
            cp "$staged_dir"/*.py "$test_dir/"
        fi
        if [[ -n "$have_yaml" ]]; then
            cp "$staged_dir"/*.yaml "$test_dir/prompts/" 2>/dev/null || true
        fi

        local suite_failed=false
        (
            cd "$test_dir"
            for t in test_*.py; do
                if ! timeout 300 python3 "$t" >/dev/null 2>&1; then
                    suite_failed=true
                    break
                fi
            done
            if $suite_failed; then exit 1; else exit 0; fi
        )
        if [ $? -ne 0 ]; then
            log_crit "  TEST SUITE FAILED on staged changes"
            all_valid=false
        fi
        rm -rf "$test_dir"
    fi

    if $all_valid; then
        log "All staged changes passed validation"

        # Backup current files before promoting
        local backup_dir="$LEVIATHAN_DIR/.backup/$(date +%Y%m%d_%H%M%S)"
        mkdir -p "$backup_dir" "$backup_dir/prompts"
        for f in "$staged_dir"/*.py; do
            [[ -e "$f" ]] || continue
            local basename
            basename=$(basename "$f")
            if [[ -f "$LEVIATHAN_DIR/$basename" ]]; then
                cp "$LEVIATHAN_DIR/$basename" "$backup_dir/$basename"
            fi
        done
        for f in "$staged_dir"/*.yaml; do
            [[ -e "$f" ]] || continue
            local basename
            basename=$(basename "$f")
            if [[ -f "$LEVIATHAN_DIR/prompts/$basename" ]]; then
                cp "$LEVIATHAN_DIR/prompts/$basename" "$backup_dir/prompts/$basename"
            fi
        done
        log "  Backed up current files to $backup_dir"

        # Also commit to git if available
        if [[ -d "$LEVIATHAN_DIR/.git" ]]; then
            (cd "$LEVIATHAN_DIR" && git add -A && git commit -m "[ctOS] pre-promotion backup $(date +%Y%m%d_%H%M%S)" 2>/dev/null) || true
        fi

        # Promote staged files (glob-safe: a prompt-only change has no .py).
        if [[ -n "$have_py" ]]; then
            cp "$staged_dir"/*.py "$LEVIATHAN_DIR/"
        fi
        if [[ -n "$have_yaml" ]]; then
            cp "$staged_dir"/*.yaml "$LEVIATHAN_DIR/prompts/" 2>/dev/null || true
        fi
        rm -rf "$staged_dir"
        log "  ✅ Staged changes promoted to live"

        # Git commit the promotion
        if [[ -d "$LEVIATHAN_DIR/.git" ]]; then
            (cd "$LEVIATHAN_DIR" && git add -A && git commit -m "[ctOS] promoted staged changes $(date +%Y%m%d_%H%M%S)" 2>/dev/null) || true
        fi

        notify_db "Validated and promoted staged code changes"
        return 0
    else
        log_crit "Staged changes FAILED validation — quarantining"

        # Move to quarantine instead of deleting
        local q_dir="$QUARANTINE_DIR/$(date +%Y%m%d_%H%M%S)"
        mkdir -p "$q_dir"
        cp -r "$staged_dir"/* "$q_dir/"
        rm -rf "$staged_dir"

        local msg="🚨 Staged code changes failed validation and were quarantined. Check $q_dir"
        notify_matrix "$msg"
        notify_db "$msg"
        notify_db "Staged changes failed validation — quarantined to $q_dir"
        return 1
    fi
}

# ── Rollback to Stable Checkpoint ──────────────────────────────────────────

rollback_to_stable() {
    local reason="$1"

    log_crit "ROLLING BACK TO STABLE CHECKPOINT"
    log_crit "Reason: $reason"

    if [[ ! -d "$STABLE_DIR" ]]; then
        log_crit "No stable checkpoint at $STABLE_DIR — cannot rollback!"
        notify_matrix "🚨 [ctOS] Crash loop detected but NO STABLE CHECKPOINT exists at $STABLE_DIR. Manual intervention required. Reason: $reason"
        notify_db "🚨 Crash loop detected but NO STABLE CHECKPOINT exists. Manual intervention required."
        return 1
    fi

    # Quarantine the broken code
    local q_dir="$QUARANTINE_DIR/$(date +%Y%m%d_%H%M%S)_crashloop"
    mkdir -p "$q_dir"

    # Save the broken Python files
    cp "$LEVIATHAN_DIR"/*.py "$q_dir/" 2>/dev/null || true
    cp -r "$LEVIATHAN_DIR/prompts" "$q_dir/prompts" 2>/dev/null || true

    # Save recent logs
    local recent_log
    recent_log=$(ls -t "$LEVIATHAN_DIR"/*.log 2>/dev/null | head -1)
    if [[ -n "$recent_log" ]]; then
        tail -200 "$recent_log" > "$q_dir/last_200_log_lines.txt" 2>/dev/null || true
    fi

    # Save recent Slurm output
    ls -t ~/slurm-*.out 2>/dev/null | head -1 | xargs -I{} tail -200 {} > "$q_dir/last_slurm_output.txt" 2>/dev/null || true

    # Git commit the broken state before overwriting
    if [[ -d "$LEVIATHAN_DIR/.git" ]]; then
        (cd "$LEVIATHAN_DIR" && git add -A && git commit -m "[ctOS] QUARANTINE — pre-rollback snapshot: $reason" 2>/dev/null) || true
    fi

    log "  Quarantined broken code to $q_dir"

    # Restore from stable checkpoint
    cp "$STABLE_DIR"/*.py "$LEVIATHAN_DIR/" 2>/dev/null || true
    if [[ -d "$STABLE_DIR/prompts" ]]; then
        cp "$STABLE_DIR"/prompts/*.yaml "$LEVIATHAN_DIR/prompts/" 2>/dev/null || true
    fi

    # Git commit the rollback
    if [[ -d "$LEVIATHAN_DIR/.git" ]]; then
        (cd "$LEVIATHAN_DIR" && git add -A && git commit -m "[ctOS] ROLLBACK to stable checkpoint: $reason" 2>/dev/null) || true
    fi

    log "  ✅ Restored from $STABLE_DIR"

    # Save a post-mortem message to DB so the brainstormer sees it on next boot
    notify_db "ROLLBACK EXECUTED. Reason: $reason. Broken code quarantined to $q_dir. Diagnose before attempting further self-modification."

    # Notify Jason
    notify_matrix "🚨 [ctOS] Rolled back to stable checkpoint. Reason: $reason. Broken code saved to $q_dir for post-mortem."
    notify_db "🚨 Rolled back to stable checkpoint. Reason: $reason. Broken code saved to $q_dir for post-mortem."

    return 0
}

# ── Kill Pipeline ──────────────────────────────────────────────────────────

kill_pipeline() {
    local job_id
    job_id=$(find_pipeline_job)

    if [[ -z "$job_id" ]]; then
        log "No pipeline job found to kill"
        return
    fi

    if [[ "$job_id" == "local" ]]; then
        log "Killing local pipeline process..."
        pkill -f "python.*run_cognitive.py" 2>/dev/null || true
    else
        log "Cancelling Slurm job $job_id..."
        scancel "$job_id" 2>/dev/null || true
    fi

    # Wait for it to actually die
    sleep 5
}

# ── Resubmit Pipeline ─────────────────────────────────────────────────────

resubmit_pipeline() {
    log "Resubmitting pipeline..."

    if [[ ! -f "$LEVIATHAN_DIR/$SLURM_SCRIPT" ]]; then
        log_crit "Slurm script not found: $LEVIATHAN_DIR/$SLURM_SCRIPT"
        return 1
    fi

    local result
    result=$(cd "$LEVIATHAN_DIR" && sbatch "$SLURM_SCRIPT" 2>&1)
    local rc=$?

    if [[ $rc -eq 0 ]]; then
        local new_job
        new_job=$(echo "$result" | grep -oP 'Submitted batch job \K\d+')
        LAST_KNOWN_JOB_ID="$new_job"
        log "  ✅ Submitted new job: $new_job"
        notify_db "Pipeline resubmitted as job $new_job"
        return 0
    else
        log_crit "  sbatch failed: $result"
        return 1
    fi
}

maybe_restart_pipeline() {
    # Health check said "may need restart" (status 1). GUARD (2026-07-13,
    # job 627308): never submit while a pipeline job is still present — a
    # stale-heartbeat verdict with a live job means a hung pipeline or a
    # wrong verdict upstream, and a blind sbatch here creates a SECOND
    # pipeline fighting the first over one DB. The crash-threshold path
    # (status 2) kills before it resubmits; this path only fills a
    # genuinely empty slot.
    local existing_job
    existing_job=$(find_pipeline_job) || true
    if [[ -n "$existing_job" ]]; then
        log_warn "Pipeline job $existing_job still present — NOT resubmitting alongside it (crash count: $CONSECUTIVE_CRASHES/$CRASH_THRESHOLD)"
        return 0
    fi

    log "Attempting to restart pipeline..."

    # Validate code before restarting
    local code_ok=true
    local f
    for f in "$LEVIATHAN_DIR"/*.py; do
        if ! python3 -c "import py_compile; py_compile.compile('$f', doraise=True)" 2>/dev/null; then
            log_crit "Syntax error in $(basename "$f") — cannot restart with broken code"
            code_ok=false
            break
        fi
    done

    if $code_ok; then
        resubmit_pipeline || {
            log_crit "Failed to resubmit pipeline"
            notify_matrix "⚠️ [ctOS] Pipeline is down and resubmit failed. Manual intervention may be needed."
            notify_db "⚠️ Pipeline is down and resubmit failed. Manual intervention may be needed."
        }
    else
        CONSECUTIVE_CRASHES=$((CONSECUTIVE_CRASHES + 1))
        if [[ $CONSECUTIVE_CRASHES -ge $CRASH_THRESHOLD ]]; then
            rollback_to_stable "Code syntax errors detected after crash (crash #$CONSECUTIVE_CRASHES)"
            CONSECUTIVE_CRASHES=0
            sleep 10
            resubmit_pipeline
        else
            notify_matrix "⚠️ [ctOS] Pipeline has broken code but hasn't hit crash threshold yet ($CONSECUTIVE_CRASHES/$CRASH_THRESHOLD)"
            notify_db "⚠️ Pipeline has broken code but hasn't hit crash threshold yet ($CONSECUTIVE_CRASHES/$CRASH_THRESHOLD)"
        fi
    fi
}

# ── Health Check ───────────────────────────────────────────────────────────
# "Everything is under control." — Blume Corporation
#
# Returns:
#   0 = healthy
#   1 = pipeline not running (may need restart)
#   2 = crash loop detected (needs rollback)
#   3 = restart loop detected (needs intervention)

# ── Handler Import Check ────────────────────────────────────────────────────
# Verifies that handler.py can be imported without errors.
# This catches logic errors that would prevent the pipeline from starting.

check_handler_imports() {
    log "  Checking handler.py imports..."

    # Change to LEVIATHAN_DIR and verify handler.py can be imported
    if ! python3 -c "
import sys, importlib.util, os
os.chdir('$LEVIATHAN_DIR')
spec = importlib.util.spec_from_file_location('handler', '$LEVIATHAN_DIR/handler.py')
mod = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(mod)
except SystemExit:
    pass  # Some modules call sys.exit in __main__ guards
except Exception as e:
    print(f'Import error: {e}', file=sys.stderr)
    sys.exit(1)
" 2>/dev/null; then
        log_crit "  HANDLER IMPORT FAILED - handler.py has errors that prevent import"
        return 1
    fi

    log "  ✅ handler.py imports successfully"
    return 0
}

health_check() {
    log "Running health check..."

    # ── Check 1: Is the pipeline running? ──
    if ! is_pipeline_running; then
        log_warn "Pipeline is not running"

        # Check if it died recently (look for shutdown messages)
        local error_count
        error_count=$(get_recent_errors 5)

        if [[ "$error_count" -gt 0 ]]; then
            CONSECUTIVE_CRASHES=$((CONSECUTIVE_CRASHES + 1))
            log_warn "Pipeline died with errors (crash #$CONSECUTIVE_CRASHES of $CRASH_THRESHOLD)"

            if [[ $CONSECUTIVE_CRASHES -ge $CRASH_THRESHOLD ]]; then
                log_crit "CRASH THRESHOLD REACHED ($CONSECUTIVE_CRASHES consecutive crashes)"
                return 2
            fi
        fi

        return 1
    fi

    # ── Check 1.5: Handler import validation ──
    if ! check_handler_imports; then
        CONSECUTIVE_CRASHES=$((CONSECUTIVE_CRASHES + 1))
        log_crit "Handler import check failed (crash #$CONSECUTIVE_CRASHES of $CRASH_THRESHOLD)"

        if [[ $CONSECUTIVE_CRASHES -ge $CRASH_THRESHOLD ]]; then
            log_crit "CRASH THRESHOLD REACHED ($CONSECUTIVE_CRASHES consecutive crashes)"
            return 2
        fi

        return 1
    fi

    # ── Check 1.6: Heartbeat validation (primary health check) ──
    local heartbeat_status=0
    check_heartbeat "cognitive_pipeline" || heartbeat_status=$?
    
    if [[ $heartbeat_status -eq 1 ]]; then
        # Stale heartbeat - pipeline is stuck/dead
        CONSECUTIVE_CRASHES=$((CONSECUTIVE_CRASHES + 1))
        log_crit "Stale heartbeat detected (crash #$CONSECUTIVE_CRASHES of $CRASH_THRESHOLD)"
        
        if [[ $CONSECUTIVE_CRASHES -ge $CRASH_THRESHOLD ]]; then
            log_crit "CRASH THRESHOLD REACHED ($CONSECUTIVE_CRASHES consecutive crashes)"
            return 2
        fi
        return 1
    elif [[ $heartbeat_status -eq 2 ]]; then
        # Heartbeat table doesnt exist - fall back to old method
        log "  Heartbeat table not available - using legacy detection"
    elif [[ $heartbeat_status -eq 3 ]]; then
        # DB couldn't be queried this pass (locked/busy). A failed READ is
        # not evidence the pipeline is down — do not touch the crash
        # counter; the next pass (WATCHDOG_INTERVAL away) re-checks.
        log_warn "  Heartbeat indeterminate this pass — no verdict, will re-check"
    fi

    # ── Check 2: Is the pipeline responsive? ──
    # Message recency stopped being a liveness signal once no-work-means-
    # no-cycles became the intended state (the 617798/618459/627421 fixes):
    # an idle pipeline writes no messages indefinitely while its heartbeat
    # stays fresh. OPEN_ITEMS #21 (job 631343, first idle-by-design boot):
    # alerting "may be stuck" on that shape is a false alarm that trains
    # alert-deafness. The silence alert is therefore gated on the heartbeat
    # verdict already in hand from Check 1.6 — fresh heartbeat + old
    # messages = idle, not stuck (log only, no alert); indeterminate
    # (locked DB) = no verdict either way this pass; the alert still fires
    # when there is NO heartbeat to vouch for the process (legacy DBs,
    # status 2). A STALE heartbeat never reaches this check — it took the
    # status-1 exit above.
    local msg_age
    msg_age=$(get_last_message_age_seconds)

    local watchdog_uptime=$(( $(date +%s) - WATCHDOG_START ))
    # Check for empty database (sentinel value)
    if [[ "$msg_age" -eq 999999 ]]; then
        log "  No message history in database - skipping staleness check"

    # Grace period after watchdog start (pipeline might be booting)
    elif [[ $watchdog_uptime -lt $BOOT_GRACE ]]; then
        log "  Within boot grace period ($watchdog_uptime/${BOOT_GRACE}s) — skipping staleness check"
    elif [[ "$msg_age" -gt 3600 ]]; then
        if [[ $heartbeat_status -eq 0 ]]; then
            log "  Last message ${msg_age}s ago but heartbeat is fresh — idle by design (no work → no messages), not stuck"
        elif [[ $heartbeat_status -eq 3 ]]; then
            log_warn "  Last message ${msg_age}s ago, heartbeat indeterminate this pass — no silence verdict, will re-check"
        else
            log_warn "Pipeline appears stale — last message was ${msg_age}s ago (no heartbeat to vouch for it)"
            # Don't increment crash counter for staleness — it might just be idle
            # But notify if it's been a very long time (with dedup / backoff)
            if [[ "$msg_age" -gt 7200 ]]; then
                if [[ $SILENCE_NOTIFIED_AT -eq 0 ]]; then
                    # First silence alert
                    notify_matrix "⚠️ [ctOS] Pipeline has been silent for $(( msg_age / 3600 )) hours. It may be stuck."
                    SILENCE_NOTIFIED_AT=$msg_age
                    notify_db "⚠️ Pipeline has been silent for $(( msg_age / 3600 )) hours. It may be stuck."
                elif [[ $msg_age -ge $(( SILENCE_NOTIFIED_AT + SILENCE_NOTIFY_INTERVAL )) ]]; then
                    # Silence has grown substantially — escalate
                    notify_matrix "⚠️ [ctOS] Pipeline still silent ($(( msg_age / 3600 )) hours now). Previous alert was at $(( SILENCE_NOTIFIED_AT / 3600 ))h."
                    SILENCE_NOTIFIED_AT=$msg_age
                    notify_db "⚠️ Pipeline still silent ($(( msg_age / 3600 )) hours now). Previous alert was at $(( SILENCE_NOTIFIED_AT / 3600 ))h."
                    # Double the interval so alerts taper off (2h → 4h → 8h …)
                    SILENCE_NOTIFY_INTERVAL=$(( SILENCE_NOTIFY_INTERVAL * 2 ))
                fi
            fi
        fi
    else
        # Pipeline is active — reset silence tracking
        if [[ $SILENCE_NOTIFIED_AT -gt 0 ]]; then
            log "  Pipeline activity resumed — clearing silence alert state"
            SILENCE_NOTIFIED_AT=0
            SILENCE_NOTIFY_INTERVAL=7200
        fi
    fi

    # ── Check 3: Restart loop detection ──
    local restart_count
    restart_count=$(get_restart_loop_count)

    if [[ "$restart_count" -gt 2 ]]; then
        log_crit "RESTART LOOP DETECTED ($restart_count restarts in 10 minutes)"
        return 3
    fi

    # ── All checks passed ──
    if [[ $CONSECUTIVE_CRASHES -gt 0 ]]; then
        log "  Pipeline recovered (was at $CONSECUTIVE_CRASHES consecutive crashes)"
        CONSECUTIVE_CRASHES=0
    fi

    log "  ✅ Pipeline healthy"
    return 0
}

# ── Main Loop ──────────────────────────────────────────────────────────────
# "I don't look back anymore. I don't regret. I look forward." — Aiden Pearce

main() {
    log "============================================"
    log "ctOS Watchdog online"
    log "  Monitoring: $LEVIATHAN_DIR"
    log "  Stable checkpoint: $STABLE_DIR"
    log "  Check interval: ${WATCHDOG_INTERVAL}s"
    log "  Crash threshold: $CRASH_THRESHOLD"
    log "  DB: $DB_PATH"
    log "============================================"

    # Verify stable checkpoint exists
    if [[ ! -d "$STABLE_DIR" ]]; then
        log_warn "No stable checkpoint at $STABLE_DIR"
        log_warn "Creating initial checkpoint from current code..."
        mkdir -p "$STABLE_DIR/prompts"
        cp "$LEVIATHAN_DIR"/*.py "$STABLE_DIR/" 2>/dev/null || true
        cp "$LEVIATHAN_DIR"/prompts/*.yaml "$STABLE_DIR/prompts/" 2>/dev/null || true
        log "  ✅ Initial stable checkpoint created"
        log "  ⚠️  Verify this is actually stable before relying on it!"
    fi

    # Ensure quarantine dir exists
    mkdir -p "$QUARANTINE_DIR"

    while true; do
        # ── Emit liveness heartbeat (agent's restart_watchdog reads this) ──
        write_watchdog_heartbeat

        # ── Validate any staged changes first ──
        validate_staged_changes

        # ── Run health check ──
        local status=0
        health_check || status=$?

        case $status in
            0)
                # Healthy — nothing to do
                ;;
            1)
                # Not running (or heartbeat stale) — restart only if the
                # slot is genuinely empty; see maybe_restart_pipeline.
                maybe_restart_pipeline
                ;;
            2)
                # Crash loop — rollback and restart
                kill_pipeline
                rollback_to_stable "Crash loop detected ($CONSECUTIVE_CRASHES consecutive crashes)"
                CONSECUTIVE_CRASHES=0
                sleep 10
                resubmit_pipeline
                ;;
            3)
                # Restart loop — kill, rollback, and restart
                kill_pipeline
                rollback_to_stable "Restart loop detected (multiple restarts within 10 minutes)"
                CONSECUTIVE_CRASHES=0
                sleep 10
                resubmit_pipeline
                ;;
        esac

        # Single-check mode (for cron)
        if [[ -n "${WATCHDOG_ONCE:-}" ]]; then
            log "Single-check mode — exiting"
            exit $status
        fi

        sleep "$WATCHDOG_INTERVAL"
    done
}

# ── Entry Point ────────────────────────────────────────────────────────────
# WATCHDOG_NO_MAIN=1 lets the offline test suite source the functions above
# without starting the monitor loop (test_watchdog_heartbeat.py).

if [[ "${WATCHDOG_NO_MAIN:-0}" != "1" ]]; then
    main "$@"
fi
