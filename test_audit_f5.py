"""Tests for GROUNDING_AUDIT F5 — supersession requires overlap evidence.

create_memory_entry(supersedes=X) flipped X retrieval-invisible with zero
relatedness check; the consolidator (documented false-fact record, §49)
could silence any true memory with an unrelated new one — the
corruption-worse-than-loss case. Now: silencing requires Jaccard ≥ 0.3
over significant words; below threshold (or old missing/inactive) the
new entry stores WITHOUT silencing, loudly, and the contradiction stays
visible.

Run: python3 test_audit_f5.py
"""
import contextlib
import io
import os
import tempfile

from db import MiniDatabase

_passed = 0
_failed = 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ✅ {name}")
    else:
        _failed += 1
        print(f"  ❌ {name}")


fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
db = MiniDatabase(path)


def _mem(content, supersedes=None):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = db.create_memory_entry(content=content, category="fact", tags="",
                                   supersedes=supersedes,
                                   check_duplicates=False)
    return r["id"], buf.getvalue()


print("\n[1] Related revision still supersedes")
old, _ = _mem("Jason prefers terse morning reports delivered before nine.")
new, out = _mem("Jason prefers terse morning reports delivered before ten.",
                supersedes=old)
check("old entry silenced", db.get_memory_entry(old)["status"] == "superseded")
check("superseded_by stamped", db.get_memory_entry(old)["superseded_by"] == new)

print("\n[2] Unrelated content refuses to silence")
truth, _ = _mem("The watchdog resubmit guard lives inside watchdog.sh itself.")
liar, out = _mem("Purple elephants enjoy quantum badminton on Tuesdays always.",
                 supersedes=truth)
check("true memory stays active", db.get_memory_entry(truth)["status"] == "active")
check("refusal is loud", "[SUPERSEDE_REFUSED]" in out and "overlap" in out)
check("new entry still stored (contradiction visible)",
      db.get_memory_entry(liar) is not None)

print("\n[3] Missing / already-superseded targets refuse safely")
n1, out = _mem("A note about deployment order and snapshots.", supersedes="mem_nope")
check("missing target: no crash, loud refusal", "[SUPERSEDE_REFUSED]" in out)
n2, out = _mem("Jason prefers terse morning reports delivered before nine sharp.",
               supersedes=old)  # old is already superseded
check("inactive target: refused", "[SUPERSEDE_REFUSED]" in out
      and db.get_memory_entry(old)["superseded_by"] == new)

os.unlink(path)
print(f"\nPASSED: {_passed}  FAILED: {_failed}")
if _failed:
    raise SystemExit(1)
print("All F5 tests passed.")
