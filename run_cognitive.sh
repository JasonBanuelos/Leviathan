#!/bin/bash
#SBATCH --job-name=cognitive-loop
#SBATCH --account=jason
#SBATCH --partition=normal_q
#SBATCH --constraint=avx512
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --time=48:00:00
#SBATCH --output=logs/cognitive-%j.log
#SBATCH --error=logs/cognitive-%j.err
#SBATCH --open-mode=append
# TEMP (2026-07-06): owl074 cannot build user envs or write to /home —
# every launch there dies "(user env retrieval failed, requeued held)".
# Baked in (not just CLI) so SELF-RESUBMITS inherit it: the 617775
# restart_system relaunch landed on owl074 and went held — a silent
# outage the §46 fix can't prevent. Remove when ARC drains/fixes owl074
# (4Help ticket filed).
#SBATCH --exclude=owl074

# =====================================================================
# Cognitive Pipeline v2 — Slurm Job Script
#
# This script:
#   1. Loads credentials from ./.env (gitignored, never committed)
#   2. Runs pre-flight checks (Python, dependencies, DB path, Matrix)
#   3. Launches the pipeline
#   4. On exit, sends a Matrix notification with the reason
#   5. Logs everything to logs/ directory
#
# Setup: copy .env.example to .env and fill in real values before
# submitting this job. The .env file is gitignored.
#
# To monitor: check Matrix, or `tail -f logs/cognitive-<jobid>.log`
# =====================================================================

cd "$SLURM_SUBMIT_DIR"

# --- Load credentials from .env ---
# Refuse to run if .env is missing — better to fail fast here than
# discover it halfway through a 48-hour job. Credentials must never
# be hardcoded in this script (see git history purge, 2026-04-18).
if [ ! -f "$SLURM_SUBMIT_DIR/.env" ]; then
    echo "FAIL: .env not found at $SLURM_SUBMIT_DIR/.env"
    echo "      Copy .env.example to .env and fill in real values."
    exit 1
fi
set -a
# shellcheck disable=SC1091
source "$SLURM_SUBMIT_DIR/.env"
set +a

# ~/bin holds the search_web / fetch_doc CLI wrappers the agents' bash
# allowlist advertises. Login shells get it from .bashrc; the job's
# non-interactive subprocesses do not — pin it so agent bash sees the
# same tools Jason's shell does (2026-07-07: tools verified working on
# the login node; the May "broken tools" belief was an investigation
# task failing, not the tools).
export PATH="$HOME/bin:$PATH"

# --- Pipeline config (non-secret, safe to keep in-repo) ---
export MINI_DB_PATH="${MINI_DB_PATH:-$SLURM_SUBMIT_DIR/data/cognitive_run.db}"
export MINI_PROMPTS_DIR="${MINI_PROMPTS_DIR:-$SLURM_SUBMIT_DIR/prompts}"
export MINI_ENABLE_MATRIX="${MINI_ENABLE_MATRIX:-true}"
export MINI_SLURM_WALLTIME="${MINI_SLURM_WALLTIME:-172800}"  # 48h in seconds
export MINI_SLURM_SCRIPT="${MINI_SLURM_SCRIPT:-$SLURM_SUBMIT_DIR/run_cognitive.sh}"
export LEVIATHAN_BACKUP_DIR="${LEVIATHAN_BACKUP_DIR:-$SLURM_SUBMIT_DIR/data/backups}"
export LEVIATHAN_BACKUP_INTERVAL="${LEVIATHAN_BACKUP_INTERVAL:-3600}"  # 1h default

# =====================================================================
# Setup
# =====================================================================
mkdir -p logs

echo "============================================"
echo "Cognitive Pipeline v2"
echo "============================================"
echo "Job ID:    $SLURM_JOB_ID"
echo "Node:      $SLURM_NODELIST"
echo "Started:   $(date)"
echo "Submit dir: $SLURM_SUBMIT_DIR"
echo "DB path:   $MINI_DB_PATH"
echo "============================================"

# --- Activate environment ---
module load Miniforge3/25.11.0-1

# =====================================================================
# Pre-flight checks
# =====================================================================
PREFLIGHT_OK=true

echo ""
echo "--- Pre-flight checks ---"

# Python
if ! python3 --version >/dev/null 2>&1; then
    echo "FAIL: python3 not found"
    PREFLIGHT_OK=false
else
    echo "OK:   python3 $(python3 --version 2>&1)"
fi

# Critical dependencies
for pkg in yaml pydantic openai; do
    if python3 -c "import $pkg" 2>/dev/null; then
        echo "OK:   import $pkg"
    else
        echo "FAIL: import $pkg — not installed"
        PREFLIGHT_OK=false
    fi
done

# mini-swe-agent
if python3 -c "from minisweagent.environments.local import LocalEnvironment" 2>/dev/null; then
    echo "OK:   mini-swe-agent importable"
else
    echo "FAIL: mini-swe-agent not importable"
    PREFLIGHT_OK=false
fi

# Prompt files
for role in brainstormer worker reviewer consolidator; do
    if [ -f "$MINI_PROMPTS_DIR/$role.yaml" ]; then
        echo "OK:   $role.yaml exists"
    else
        echo "FAIL: $role.yaml missing from $MINI_PROMPTS_DIR"
        PREFLIGHT_OK=false
    fi
done

# DB path writable
DB_DIR=$(dirname "$MINI_DB_PATH")
if [ -d "$DB_DIR" ] && [ -w "$DB_DIR" ]; then
    echo "OK:   DB directory writable ($DB_DIR)"
else
    echo "FAIL: DB directory not writable ($DB_DIR)"
    PREFLIGHT_OK=false
fi

# Env vars set (check for placeholders, don't print actual values)
for var in MINI_VT_API_KEY MINI_MATRIX_USERNAME MINI_MATRIX_PASSWORD MINI_MATRIX_ROOM_ID; do
    VAL="${!var}"
    if [ -n "$VAL" ] && [[ "$VAL" != your-* ]] && [[ "$VAL" != CHANGEME* ]]; then
        echo "OK:   $var is set"
    else
        echo "WARN: $var not set or still has placeholder value"
        PREFLIGHT_OK=false
    fi
done

echo ""

if [ "$PREFLIGHT_OK" = false ]; then
    echo "❌ Pre-flight checks FAILED. Aborting."
    echo "   Fix the issues above and resubmit."
    exit 1
fi

echo "✅ All pre-flight checks passed."
echo ""

# =====================================================================
# Pre-boot DB snapshot
# =====================================================================
# §32.3 names "forced backups before structural changes" as Stage-2+, but
# the first boot after Stage-1 schema additions is the biggest single
# structural change the DB sees pre-Stage-2 — _run_migrations chains
# multiple ALTER TABLE / CREATE INDEX / backfill statements on every
# boot, and a partial-failure mid-chain (transient lock, OOM, signal)
# is the asymmetric-cost case DP v2 calls out. Cheap insurance.
#
# sqlite3 .backup produces a consistent single-file snapshot; cp on a
# WAL-mode DB is unsafe in general but acceptable as a fallback here
# because no other process is writing yet at this point in boot.
if [ -f "$MINI_DB_PATH" ]; then
    SNAP_TS=$(date +%s)
    SNAP_PATH="${MINI_DB_PATH}.pre-boot.${SNAP_TS}"
    if command -v sqlite3 >/dev/null 2>&1 && \
       sqlite3 "$MINI_DB_PATH" ".backup '$SNAP_PATH'" 2>/dev/null; then
        echo "OK:   pre-boot DB snapshot → $(basename "$SNAP_PATH")"
    else
        cp "$MINI_DB_PATH" "$SNAP_PATH" 2>/dev/null
        [ -f "${MINI_DB_PATH}-wal" ] && cp "${MINI_DB_PATH}-wal" "${SNAP_PATH}-wal" 2>/dev/null
        [ -f "${MINI_DB_PATH}-shm" ] && cp "${MINI_DB_PATH}-shm" "${SNAP_PATH}-shm" 2>/dev/null
        if [ -f "$SNAP_PATH" ]; then
            echo "OK:   pre-boot DB snapshot (file copy fallback) → $(basename "$SNAP_PATH")"
        else
            echo "WARN: pre-boot DB snapshot failed (proceeding anyway)"
        fi
    fi
else
    echo "OK:   no pre-existing DB at $MINI_DB_PATH — fresh init, no snapshot needed"
fi
echo ""

# =====================================================================
# Matrix notification helper (best-effort, won't fail the script)
# =====================================================================
send_matrix_msg() {
    local MSG="$1"
    python3 - "$MSG" <<'PYEOF' 2>/dev/null
import sys
sys.path.insert(0, '.')
try:
    from matrix_client import SimpleMatrixClient
    m = SimpleMatrixClient()
    m.login()
    m.send_message(sys.argv[1])
except Exception as e:
    print(f"Matrix notification failed: {e}", file=sys.stderr)
PYEOF
}

# =====================================================================
# Periodic backup loop (background)
# =====================================================================
# §32.3 named forced-backups-before-structural-changes as Stage-2+; this
# is the broader piece — wall-clock-periodic snapshots of the live DB
# while the cognitive loop is running, kept in a separate directory under
# wall-clock retention (24h all / 30d daily / 365d monthly). Lives outside
# autonomous-modification scope per §32.2.
BACKUP_LOG="logs/backup_db-${SLURM_JOB_ID}.log"
python3 backup_db.py --loop "$LEVIATHAN_BACKUP_INTERVAL" >> "$BACKUP_LOG" 2>&1 &
BACKUP_PID=$!
echo "OK:   backup loop started (pid $BACKUP_PID, interval ${LEVIATHAN_BACKUP_INTERVAL}s, dir $LEVIATHAN_BACKUP_DIR)"
echo ""

cleanup_backup() {
    if kill -0 "$BACKUP_PID" 2>/dev/null; then
        kill "$BACKUP_PID" 2>/dev/null || true
        wait "$BACKUP_PID" 2>/dev/null || true
    fi
}
trap cleanup_backup EXIT

# =====================================================================
# Run the pipeline
# =====================================================================
RUNTIME_LOG="logs/cognitive-${SLURM_JOB_ID}-runtime.log"

echo "--- Launching pipeline ---"
echo ""

export PYTHONUNBUFFERED=1
python3 run_cognitive.py 2>&1 | tee -a "$RUNTIME_LOG"
EXIT_CODE=${PIPESTATUS[0]}

echo ""
echo "============================================"
echo "Pipeline exited at $(date)"
echo "Exit code: $EXIT_CODE"
echo "============================================"

# =====================================================================
# Post-mortem: tell Jason what happened
# =====================================================================
case $EXIT_CODE in
    0)
        send_matrix_msg "Pipeline exited cleanly (job $SLURM_JOB_ID). Likely self-resubmitted or finished."
        ;;
    130|137)
        # 130 = SIGINT (Ctrl-C / scancel), 137 = SIGKILL (Slurm OOM or walltime)
        send_matrix_msg "Pipeline killed (job $SLURM_JOB_ID, signal $EXIT_CODE). Slurm walltime, OOM, or manual kill."
        ;;
    *)
        TAIL=$(tail -5 "$RUNTIME_LOG" 2>/dev/null | tr '\n' ' ' | head -c 400)
        send_matrix_msg "Pipeline crashed (job $SLURM_JOB_ID, exit $EXIT_CODE). Last output: $TAIL"
        ;;
esac

exit $EXIT_CODE
