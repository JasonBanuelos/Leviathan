# Environment Variable Configuration

This document specifies all environment variables required for the dual-agent (stable + experimental) Leviathan setup.

## Table of Contents

1. [Environment Variable Reference](#1-environment-variable-reference)
2. [Experimental Agent Discovery of Stable Location](#2-experimental-agent-discovery-of-stable-location)
3. [Validation Checks at Startup](#3-validation-checks-at-startup)
4. [Example .env Files](#4-example-env-files)
5. [Launch Script Behavior](#5-launch-script-behavior)

---

## 1. Environment Variable Reference

### Core Pipeline Variables

| Variable Name | Required/Optional | Default Value | Description | Used By |
|--------------|-------------------|---------------|-------------|---------|
| `MINI_DB_PATH` | Required | `$SLURM_SUBMIT_DIR/data/cognitive_run.db` | Path to SQLite database for task tracking and state persistence | both |
| `MINI_PROMPTS_DIR` | Required | `$SLURM_SUBMIT_DIR/prompts` | Directory containing YAML prompt files (brainstormer, worker, reviewer, consolidator) | both |
| `MINI_ENABLE_MATRIX` | Required | `true` (stable), `false` (experimental) | **CRITICAL**: Controls whether agent sends/receives Matrix messages. Must be `false` for experimental to prevent duplicate responses | both |
| `MINI_SLURM_WALLTIME` | Required | `172800` (48 hours) | Walltime in seconds for Slurm job scheduling and self-resubmission | both |
| `MINI_SLURM_SCRIPT` | Required | `$SLURM_SUBMIT_DIR/run_cognitive_stable.sh` | Path to Slurm script for job resubmission on restart | both |

### LLM API Configuration

| Variable Name | Required/Optional | Default Value | Description | Used By |
|--------------|-------------------|---------------|-------------|---------|
| `MINI_VT_API_KEY` | Required | None | API key for VT LLM service (Kimi-K2.5) | both |
| `MINI_VT_BASE_URL` | Required | `https://llm-api.arc.vt.edu/api/v1` | Base URL for VT LLM API endpoint | both |
| `MINI_VT_MODEL` | Required | `Kimi-K2.5` | Model identifier for API calls | both |

### Matrix Communication

| Variable Name | Required/Optional | Default Value | Description | Used By |
|--------------|-------------------|---------------|-------------|---------|
| `MINI_MATRIX_HOMESERVER` | Required | `https://matrix.org` | Matrix homeserver URL | both |
| `MINI_MATRIX_USERNAME` | Required | None | Matrix bot username | both |
| `MINI_MATRIX_PASSWORD` | Required | None | Matrix bot password | both |
| `MINI_MATRIX_ROOM_ID` | Required | None | Matrix room ID for notifications (e.g., `!vgpvLMuucBdKoYALBY:matrix.org`) | both |

### Directory Structure

| Variable Name | Required/Optional | Default Value | Description | Used By |
|--------------|-------------------|---------------|-------------|---------|
| `LEVIATHAN_DIR` | Required | `$SLURM_SUBMIT_DIR` | Root installation directory of the agent | both |
| `LEVIATHAN_STABLE_DIR` | Optional | `$HOME/leviathan_stable` | Reference path to stable agent installation (used by experimental for rollback/comparison) | experimental |
| `LEVIATHAN_QUARANTINE_DIR` | Optional | `$HOME/leviathan_quarantine` | Directory where broken code is moved during rollback operations | both |
| `LEVIATHAN_SLURM_SCRIPT` | Optional | `run_cognitive_w_credentials.sh` | Script used by watchdog to resubmit pipeline jobs | both |

### Watchdog Settings

| Variable Name | Required/Optional | Default Value | Description | Used By |
|--------------|-------------------|---------------|-------------|---------|
| `WATCHDOG_INTERVAL` | Optional | `120` | Seconds between health checks | both |
| `WATCHDOG_CRASH_THRESHOLD` | Optional | `3` | Consecutive crashes before triggering rollback | both |
| `WATCHDOG_BOOT_GRACE` | Optional | `180` | Seconds to wait after boot before checking health | both |
| `WATCHDOG_NAME` | Optional | `ctOS-watchdog` | Display name for watchdog in logs/notifications | both |
| `WATCHDOG_ONCE` | Optional | unset | If set, run single health check and exit (for cron) | both |

### Agent Identity (Recommended)

| Variable Name | Required/Optional | Default Value | Description | Used By |
|--------------|-------------------|---------------|-------------|---------|
| `AGENT_MODE` | Recommended | `stable` or `experimental` | Mode identifier for scripts to determine behavior | both |
| `AGENT_NAME` | Recommended | `cognitive-stable` or `cognitive-experimental` | Display name in logs and notifications | both |
| `LOG_PREFIX` | Recommended | `[STABLE]` or `[EXPERIMENTAL]` | Prefix for log messages to distinguish agents | both |

---

## 2. Experimental Agent Discovery of Stable Location

The experimental agent must know where to find the stable agent for:
- **Rollback operations**: Copying known-good code from stable when experimental breaks
- **Comparison scripts**: Comparing database states and task progress
- **Health checks**: Verifying stable agent is running correctly

### Discovery Mechanism

The experimental agent uses the `LEVIATHAN_STABLE_DIR` environment variable to locate the stable installation:

```bash
# Default value if not set
LEVIATHAN_STABLE_DIR="${LEVIATHAN_STABLE_DIR:-$HOME/leviathan_stable}"
```

### Usage in Scripts

**rollback_experimental.sh**:
```bash
STABLE_DIR="${HOME}/leviathan_stable"
EXPERIMENTAL_DIR="${HOME}/leviathan_experimental"

# Copy core Python files from stable to experimental
cp "${STABLE_DIR}/run_cognitive.py" "${EXPERIMENTAL_DIR}/"
cp "${STABLE_DIR}/db.py" "${EXPERIMENTAL_DIR}/"
cp "${STABLE_DIR}/agents.py" "${EXPERIMENTAL_DIR}/"
```

**compare_agents.sh**:
```bash
STABLE_DB="$HOME/leviathan_stable/cognitive_run.db"
EXPERIMENTAL_DB="$HOME/leviathan_experimental/data/cognitive_run.db"

# Compare task counts between agents
sqlite3 "$STABLE_DB" "SELECT COUNT(*) FROM tasks;"
sqlite3 "$EXPERIMENTAL_DB" "SELECT COUNT(*) FROM tasks;"
```

### Directory Structure Expectations

Both agents share the same internal structure:

```
leviathan_stable/               leviathan_experimental/
├── run_cognitive.py            ├── run_cognitive.py
├── db.py                       ├── db.py
├── agents.py                   ├── agents.py
├── handler.py                  ├── handler.py
├── matrix_client.py            ├── matrix_client.py
├── prompts/                    ├── prompts/
│   ├── brainstormer.yaml       │   ├── brainstormer.yaml
│   ├── worker.yaml             │   ├── worker.yaml
│   ├── reviewer.yaml           │   ├── reviewer.yaml
│   └── consolidator.yaml       │   └── consolidator.yaml
├── data/                       ├── data/
│   └── cognitive_run.db        │   └── cognitive_run.db
└── logs/                       └── logs/
```

---

## 3. Validation Checks at Startup

Both `run_cognitive_stable.sh` and `run_cognitive_experimental.sh` perform identical pre-flight validation before launching the pipeline.

### Python Environment Check

```bash
# Verify Python 3 is available
python3 --version
```
**Failure**: Script aborts with "FAIL: python3 not found"

### Critical Dependency Imports

```bash
for pkg in yaml pydantic openai; do
    python3 -c "import $pkg"
done
```
**Packages checked**: `yaml`, `pydantic`, `openai`
**Failure**: Script aborts if any package is not installed

### mini-swe-agent Importability

```bash
python3 -c "from minisweagent.environments.local import LocalEnvironment"
```
**Failure**: Script aborts with "FAIL: mini-swe-agent not importable"

### Prompt Files Existence

```bash
for role in brainstormer worker reviewer consolidator; do
    [ -f "$MINI_PROMPTS_DIR/$role.yaml" ]
done
```
**Files checked**: `brainstormer.yaml`, `worker.yaml`, `reviewer.yaml`, `consolidator.yaml`
**Failure**: Script aborts listing which files are missing

### Database Path Writability

```bash
DB_DIR=$(dirname "$MINI_DB_PATH")
[ -d "$DB_DIR" ] && [ -w "$DB_DIR" ]
```
**Failure**: Script aborts if directory doesn't exist or isn't writable

### Matrix Credentials (if enabled)

```bash
for var in MINI_VT_API_KEY MINI_MATRIX_USERNAME MINI_MATRIX_PASSWORD MINI_MATRIX_ROOM_ID; do
    VAL="${!var}"
    [ -n "$VAL" ] && [[ "$VAL" != your-* ]]
done
```
**Warning only**: Issues are logged as WARN but don't abort startup
**Placeholder detection**: Checks for values starting with `your-` (common placeholder pattern)

### Directory Structure Verification

The scripts implicitly verify:
- `$SLURM_SUBMIT_DIR` exists and is accessible
- `logs/` directory can be created
- Current working directory can be changed to submit directory

### Validation Output Example

```
--- Pre-flight checks ---
OK:   python3 Python 3.11.5
OK:   import yaml
OK:   import pydantic
OK:   import openai
OK:   mini-swe-agent importable
OK:   brainstormer.yaml exists
OK:   worker.yaml exists
OK:   reviewer.yaml exists
OK:   consolidator.yaml exists
OK:   DB directory writable (./data)
OK:   MINI_VT_API_KEY is set
OK:   MINI_MATRIX_USERNAME is set
OK:   MINI_MATRIX_PASSWORD is set
OK:   MINI_MATRIX_ROOM_ID is set

✅ All pre-flight checks passed.
```

---

## 4. Example .env Files

### .env.stable

```bash
# =====================================================================
# Leviathan Stable Agent Environment Configuration
# =====================================================================

# --- Agent Identity ---
export AGENT_MODE="stable"
export AGENT_NAME="cognitive-stable"
export LOG_PREFIX="[STABLE]"
export WATCHDOG_NAME="ctOS-watchdog-stable"

# --- VT LLM API ---
export MINI_VT_API_KEY="sk-your-api-key-here"
export MINI_VT_BASE_URL="https://llm-api.arc.vt.edu/api/v1"
export MINI_VT_MODEL="Kimi-K2.5"

# --- Matrix (ENABLED for stable - receives and sends messages) ---
export MINI_MATRIX_HOMESERVER="https://matrix.org"
export MINI_MATRIX_USERNAME="your-bot-username"
export MINI_MATRIX_PASSWORD="your-bot-password"
export MINI_MATRIX_ROOM_ID="!your-room-id:matrix.org"

# --- Pipeline Configuration ---
export MINI_DB_PATH="$HOME/leviathan_v2.3/data/cognitive_run.db"
export MINI_PROMPTS_DIR="$HOME/leviathan_v2.3/prompts"
export MINI_ENABLE_MATRIX="true"  # CRITICAL: true for stable
export MINI_SLURM_WALLTIME="172800"  # 48 hours
export MINI_SLURM_SCRIPT="$HOME/leviathan_v2.3/run_cognitive_stable.sh"

# --- Directory Structure ---
export LEVIATHAN_DIR="$HOME/leviathan_v2.3"
export LEVIATHAN_QUARANTINE_DIR="$HOME/leviathan_quarantine"
export LEVIATHAN_SLURM_SCRIPT="run_cognitive_w_credentials.sh"

# --- Watchdog Settings ---
export WATCHDOG_INTERVAL="120"
export WATCHDOG_CRASH_THRESHOLD="3"
export WATCHDOG_BOOT_GRACE="180"
```

### .env.experimental

```bash
# =====================================================================
# Leviathan Experimental Agent Environment Configuration
# =====================================================================

# --- Agent Identity ---
export AGENT_MODE="experimental"
export AGENT_NAME="cognitive-experimental"
export LOG_PREFIX="[EXPERIMENTAL]"
export WATCHDOG_NAME="ctOS-watchdog-experimental"

# --- VT LLM API (same credentials as stable) ---
export MINI_VT_API_KEY="sk-your-api-key-here"
export MINI_VT_BASE_URL="https://llm-api.arc.vt.edu/api/v1"
export MINI_VT_MODEL="Kimi-K2.5"

# --- Matrix (DISABLED for experimental - sends only, no receive) ---
export MINI_MATRIX_HOMESERVER="https://matrix.org"
export MINI_MATRIX_USERNAME="your-bot-username"
export MINI_MATRIX_PASSWORD="your-bot-password"
export MINI_MATRIX_ROOM_ID="!your-room-id:matrix.org"

# --- Pipeline Configuration ---
export MINI_DB_PATH="$HOME/leviathan_experimental/data/cognitive_run.db"
export MINI_PROMPTS_DIR="$HOME/leviathan_experimental/prompts"
export MINI_ENABLE_MATRIX="false"  # CRITICAL: false for experimental
export MINI_SLURM_WALLTIME="172800"  # 48 hours
export MINI_SLURM_SCRIPT="$HOME/leviathan_experimental/run_cognitive_stable.sh"

# --- Directory Structure ---
export LEVIATHAN_DIR="$HOME/leviathan_experimental"
export LEVIATHAN_STABLE_DIR="$HOME/leviathan_stable"  # Reference to stable for rollback
export LEVIATHAN_QUARANTINE_DIR="$HOME/leviathan_quarantine"
export LEVIATHAN_SLURM_SCRIPT="run_cognitive_w_credentials.sh"

# --- Watchdog Settings ---
export WATCHDOG_INTERVAL="120"
export WATCHDOG_CRASH_THRESHOLD="3"
export WATCHDOG_BOOT_GRACE="180"
```

### Key Differences Summary

| Aspect | Stable | Experimental |
|--------|--------|--------------|
| `AGENT_MODE` | `stable` | `experimental` |
| `AGENT_NAME` | `cognitive-stable` | `cognitive-experimental` |
| `LOG_PREFIX` | `[STABLE]` | `[EXPERIMENTAL]` |
| `MINI_ENABLE_MATRIX` | `true` | `false` |
| `MINI_DB_PATH` | `leviathan_v2.3/data/` | `leviathan_experimental/data/` |
| `LEVIATHAN_STABLE_DIR` | Not needed | Points to stable install |
| Matrix Role | Receives and sends | Sends only (no duplicate responses) |

---

## 5. Launch Script Behavior

### Script Locations

- **Stable**: `~/leviathan_v2.3/run_cognitive_stable.sh`
- **Experimental**: `~/leviathan_experimental/run_cognitive_experimental.sh`

### SBATCH Directive Differences

| Directive | Stable | Experimental |
|-----------|--------|--------------|
| `--job-name` | `cognitive-stable` | `cognitive-experimental` |
| `--output` | `logs/cognitive-stable-%j.log` | `logs/cognitive-experimental-%j.log` |
| `--error` | `logs/cognitive-stable-%j.err` | `logs/cognitive-experimental-%j.err` |

### Environment Variable Differences

| Variable | Stable | Experimental |
|----------|--------|--------------|
| `MINI_ENABLE_MATRIX` | `true` | `false` |
| `MINI_DB_PATH` | `$SLURM_SUBMIT_DIR/data/cognitive_run.db` | `$SLURM_SUBMIT_DIR/data/cognitive_run.db` |
| `MINI_SLURM_SCRIPT` | `run_cognitive_stable.sh` | `run_cognitive_stable.sh` |

Note: Both scripts use `$SLURM_SUBMIT_DIR` which resolves to their respective directories.

### Header Output Differences

**Stable**:
```
============================================
Cognitive Pipeline v2 - STABLE
============================================
Job ID:    $SLURM_JOB_ID
Node:      $SLURM_NODELIST
Started:   $(date)
Submit dir: $SLURM_SUBMIT_DIR
DB path:   $MINI_DB_PATH
============================================
```

**Experimental**:
```
============================================
Cognitive Pipeline v2 - EXPERIMENTAL
============================================
Job ID:    $SLURM_JOB_ID
Node:      $SLURM_NODELIST
Started:   $(date)
Submit dir: $SLURM_SUBMIT_DIR
DB path:   $MINI_DB_PATH
============================================
```

### Runtime Log Naming

| Script | Runtime Log Pattern |
|--------|---------------------|
| Stable | `logs/cognitive-stable-${SLURM_JOB_ID}-runtime.log` |
| Experimental | `logs/cognitive-experimental-${SLURM_JOB_ID}-runtime.log` |

### Matrix Notification Behavior

Both scripts include a `send_matrix_msg()` function that:
1. Imports `SimpleMatrixClient` from `matrix_client.py`
2. Logs into Matrix
3. Sends the provided message

**Critical Difference**: The experimental agent's Matrix notifications are controlled by `MINI_ENABLE_MATRIX=false`, which prevents the main pipeline from responding to Matrix messages. However, the launch script itself may still send post-mortem notifications regardless of this setting.

### Exit Code Handling

Both scripts handle exit codes identically:

| Exit Code | Meaning | Matrix Notification |
|-----------|---------|---------------------|
| `0` | Clean exit | "Pipeline exited cleanly..." |
| `130` | SIGINT (Ctrl-C / scancel) | "Pipeline killed..." |
| `137` | SIGKILL (OOM/walltime) | "Pipeline killed..." |
| Other | Crash | "Pipeline crashed..." + last 5 log lines |

---

## Quick Reference: Critical Variables

### Must Be Different Between Agents

1. `MINI_ENABLE_MATRIX` - `true` (stable) vs `false` (experimental)
2. `MINI_DB_PATH` - Separate database files in respective directories
3. `AGENT_NAME` / `LOG_PREFIX` - For log identification

### Should Be Same Between Agents

1. `MINI_VT_API_KEY`, `MINI_VT_BASE_URL`, `MINI_VT_MODEL` - Same LLM credentials
2. `MINI_MATRIX_*` - Same Matrix credentials (both can send)
3. `MINI_SLURM_WALLTIME` - Same scheduling parameters

### Experimental-Only Variables

1. `LEVIATHAN_STABLE_DIR` - Required for rollback/comparison scripts

---

*Document Version: 1.0*
*Last Updated: 2025-04-06*
