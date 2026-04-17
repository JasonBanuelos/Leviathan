#!/usr/bin/env bash
# ============================================================================
# ctOS Setup — Initialize watchdog infrastructure
# ============================================================================
# Run this once to set up:
#   - Git repo in the leviathan directory (if not already present)
#   - Stable checkpoint from current (verified working) code
#   - Staging directory structure
#   - Quarantine directory
#
# Usage:
#   bash ctos_setup.sh [leviathan_dir]
#
# ============================================================================

set -euo pipefail

LEVIATHAN_DIR="${1:-$HOME/leviathan_v2.3}"
STABLE_DIR="${LEVIATHAN_STABLE_DIR:-$HOME/leviathan_stable}"
QUARANTINE_DIR="${LEVIATHAN_QUARANTINE_DIR:-$HOME/leviathan_quarantine}"

echo "============================================"
echo "ctOS Setup"
echo "  Leviathan dir:  $LEVIATHAN_DIR"
echo "  Stable dir:     $STABLE_DIR"
echo "  Quarantine dir: $QUARANTINE_DIR"
echo "============================================"

# ── Verify leviathan dir exists ──

if [[ ! -d "$LEVIATHAN_DIR" ]]; then
    echo "❌ Leviathan directory not found: $LEVIATHAN_DIR"
    exit 1
fi

if [[ ! -f "$LEVIATHAN_DIR/run_cognitive.py" ]]; then
    echo "❌ run_cognitive.py not found in $LEVIATHAN_DIR — is this the right directory?"
    exit 1
fi

# ── Initialize git if needed ──

if [[ ! -d "$LEVIATHAN_DIR/.git" ]]; then
    echo "📦 Initializing git repo..."
    cd "$LEVIATHAN_DIR"
    git init
    
    # Create .gitignore
    cat > .gitignore << 'EOF'
__pycache__/
*.pyc
*.pyo
*.db
*.db-wal
*.db-shm
*.log
.staged/
.backup/
matrix_store/
slurm-*.out
*.egg-info/
.env
EOF
    
    git add -A
    git commit -m "Initial commit — Leviathan v2.3"
    echo "  ✅ Git repo initialized"
else
    echo "✅ Git repo already exists"
    # Make sure current state is committed
    cd "$LEVIATHAN_DIR"
    if [[ -n "$(git status --porcelain 2>/dev/null)" ]]; then
        git add -A
        git commit -m "[ctOS setup] Snapshot current state"
        echo "  📦 Committed current state"
    fi
fi

# ── Create stable tag ──

cd "$LEVIATHAN_DIR"
git tag -f "stable-checkpoint" -m "ctOS stable checkpoint $(date +%Y%m%d_%H%M%S)"
echo "✅ Git tag 'stable-checkpoint' created"

# ── Create stable checkpoint directory ──

echo "📦 Creating stable checkpoint..."
mkdir -p "$STABLE_DIR/prompts"
cp "$LEVIATHAN_DIR"/*.py "$STABLE_DIR/"
cp "$LEVIATHAN_DIR"/prompts/*.yaml "$STABLE_DIR/prompts/" 2>/dev/null || true

# Copy watchdog too (so it's in the stable checkpoint but won't be overwritten)
cp "$LEVIATHAN_DIR/watchdog.sh" "$STABLE_DIR/" 2>/dev/null || true

echo "  ✅ Stable checkpoint created at $STABLE_DIR"

# ── Create staging directory ──

mkdir -p "$LEVIATHAN_DIR/.staged"
echo "✅ Staging directory created: $LEVIATHAN_DIR/.staged"

# ── Create backup directory ──

mkdir -p "$LEVIATHAN_DIR/.backup"
echo "✅ Backup directory created: $LEVIATHAN_DIR/.backup"

# ── Create quarantine directory ──

mkdir -p "$QUARANTINE_DIR"
echo "✅ Quarantine directory created: $QUARANTINE_DIR"

# ── Validate current code ──

echo ""
echo "🔍 Validating current code..."
all_valid=true
for f in "$LEVIATHAN_DIR"/*.py; do
    basename=$(basename "$f")
    if python3 -c "import py_compile; py_compile.compile('$f', doraise=True)" 2>/dev/null; then
        echo "  ✅ $basename"
    else
        echo "  ❌ $basename — SYNTAX ERROR"
        all_valid=false
    fi
done

if $all_valid; then
    echo ""
    echo "✅ All files pass syntax check"
else
    echo ""
    echo "⚠️  Some files have syntax errors — fix before relying on this as stable checkpoint!"
fi

# ── Summary ──

echo ""
echo "============================================"
echo "ctOS Setup complete"
echo ""
echo "To run the watchdog:"
echo "  sbatch watchdog.sh"
echo "  # or: bash watchdog.sh"
echo "  # or: WATCHDOG_ONCE=1 bash watchdog.sh  (single check)"
echo ""
echo "To update the stable checkpoint after verifying a new version:"
echo "  cp $LEVIATHAN_DIR/*.py $STABLE_DIR/"
echo "  cp $LEVIATHAN_DIR/prompts/*.yaml $STABLE_DIR/prompts/"
echo "  cd $LEVIATHAN_DIR && git tag -f stable-checkpoint"
echo ""
echo "The agent should write self-modifications to:"
echo "  $LEVIATHAN_DIR/.staged/"
echo "  The watchdog validates and promotes them automatically."
echo "============================================"
