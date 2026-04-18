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

# --- Pipeline config (non-secret, safe to keep in-repo) ---
export MINI_DB_PATH="${MINI_DB_PATH:-$SLURM_SUBMIT_DIR/data/cognitive_run.db}"
export MINI_PROMPTS_DIR="${MINI_PROMPTS_DIR:-$SLURM_SUBMIT_DIR/prompts}"
export MINI_ENABLE_MATRIX="${MINI_ENABLE_MATRIX:-true}"
export MINI_SLURM_WALLTIME="${MINI_SLURM_WALLTIME:-172800}"  # 48h in seconds
export MINI_SLURM_SCRIPT="${MINI_SLURM_SCRIPT:-$SLURM_SUBMIT_DIR/run_cognitive.sh}"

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
