# ==============================================================
# SPENT one-off. A rewrite script that edits promotion.py in place;
# its edit has long since landed. Kept only as a record of the change.
# Not imported, not part of any suite. Safe to delete.
# Census: docs/audit/LIVE_DEAD_CENSUS.md
# ==============================================================
import sys

with open('promotion.py', 'r') as f:
    text = f.read()

old_block = '''        is_drift = (
            live_hash is not None
            and live_hash != staged_hash
            and pre_live is not None
            and live_hash != pre_live
        )

        if record.get("status") == STATE_SUPERSEDED:'''

new_block = '''        is_drift = (
            live_hash is not None
            and live_hash != staged_hash
            and pre_live is not None
            and live_hash != pre_live
        )

        human_committed = False
        if is_drift:
            import subprocess
            try:
                # If clean in git, it's a legitimate human commit, not unexplained drift.
                res1 = subprocess.run(
                    ["git", "diff", "--quiet", "HEAD", "--", str(target_path)],
                    cwd=str(self.repo_root),
                    capture_output=True
                )
                if res1.returncode == 0:
                    res2 = subprocess.run(
                        ["git", "ls-files", "--error-unmatch", str(target_path)],
                        cwd=str(self.repo_root),
                        capture_output=True
                    )
                    if res2.returncode == 0:
                        human_committed = True
            except Exception:
                pass

        if record.get("status") == STATE_SUPERSEDED:'''

if old_block in text:
    text = text.replace(old_block, new_block)
    
old_block_2 = '''        elif in_effect:
            state, reason = STATE_IN_EFFECT, None
        elif is_drift:
            state = STATE_DRIFT
            reason = "live file matches neither staged nor pre-promotion hash"'''

new_block_2 = '''        elif in_effect:
            state, reason = STATE_IN_EFFECT, None
        elif human_committed:
            state = STATE_SUPERSEDED_BY_EVOLUTION
            reason = "superseded by a human commit (clean in git)"
        elif is_drift:
            state = STATE_DRIFT
            reason = "live file matches neither staged nor pre-promotion hash"'''

if old_block_2 in text:
    text = text.replace(old_block_2, new_block_2)
    with open('promotion.py', 'w') as f:
        f.write(text)
    print('Patched promotion.py successfully.')
else:
    print('Failed to find block 2 in promotion.py')
