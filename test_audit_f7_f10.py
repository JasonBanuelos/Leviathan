"""Tests for GROUNDING_AUDIT F7 + F10 (OPEN_ITEMS #2c, first slice).

F7 — switch_project target validation: the old handler paused the CURRENT
project before validating the target, so a bogus or terminal target id
left NO active project while reporting SWITCHED. Now the target is
validated first (must exist, status ∈ active/paused/pending); a done /
failed_resolved root is refused toward the reactivation path.

F10 — weight-bump cap: the duplicate path bumped +0.5 per re-emission,
so a false fact re-derived by the consolidator climbed the retrieval
ranking by repetition alone (repetition is not evidence — Law 1). Bumps
now cap at 3.0; deliberately-high weights are left alone, never reduced.

Run: python3 test_audit_f7_f10.py
"""
import contextlib
import io
import os
import tempfile

from db import MiniDatabase
from agents import HandlerResult
from handler import _handle_switch_project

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


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return MiniDatabase(path), path


def _task(db, tid, status):
    with db._get_connection() as conn:
        conn.execute(
            "INSERT INTO tasks (id, goal, status) VALUES (?, ?, ?)",
            (tid, f"project {tid}", status))
        conn.commit()


class StubOutput:
    def __init__(self, target):
        self.target_project_id = target


def _switch(db, target, active_root):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res = _handle_switch_project(
            StubOutput(target), db, None, None, None, None, active_root)
    return res, buf.getvalue()


def _status(db, tid):
    return db.get_task(tid)["status"]


# ---------------------------------------------------------------------------
print("\n[F7-1] Bogus target id: refused, current project untouched")
db, path = make_db()
_task(db, "task_current", "active")
res, out = _switch(db, "task_nonexistent", {"id": "task_current"})
check("returns NO_ACTION", res == HandlerResult.NO_ACTION)
check("refusal is loud", "[SWITCH_REFUSED]" in out)
check("current project NOT stranded paused",
      _status(db, "task_current") == "active")
os.unlink(path)

# ---------------------------------------------------------------------------
print("\n[F7-2] Terminal target: refused toward the reactivation path")
db, path = make_db()
_task(db, "task_current", "active")
_task(db, "task_done", "done")
_task(db, "task_resolved", "failed_resolved")
for tgt in ("task_done", "task_resolved"):
    res, out = _switch(db, tgt, {"id": "task_current"})
    check(f"{tgt}: NO_ACTION + hint",
          res == HandlerResult.NO_ACTION and "reactivation" in out)
    check(f"{tgt}: not re-activated (cap machinery not bypassed)",
          _status(db, tgt) != "active")
check("current project still active after refusals",
      _status(db, "task_current") == "active")
os.unlink(path)

# ---------------------------------------------------------------------------
print("\n[F7-3] Valid paused target: switch proceeds")
db, path = make_db()
_task(db, "task_current", "active")
_task(db, "task_other", "paused")
res, out = _switch(db, "task_other", {"id": "task_current"})
check("returns SWITCHED", res == HandlerResult.SWITCHED)
check("target activated", _status(db, "task_other") == "active")
check("previous root paused", _status(db, "task_current") == "paused")
os.unlink(path)

# ---------------------------------------------------------------------------
print("\n[F10] Duplicate weight-bumps cap; deliberate high weights untouched")
db, path = make_db()
m = db.create_memory_entry(content="repeated claim.", category="fact",
                           tags="", check_duplicates=False)["id"]
for _ in range(10):
    db.bump_memory_weight(m, amount=0.5)
w = db.get_memory_entry(m)["weight"]
check("ten bumps cap at 3.0 (not 6.0)", w == 3.0)

hi = db.create_memory_entry(content="seeded important memory.",
                            category="fact", tags="", weight=9.0,
                            check_duplicates=False)["id"]
db.bump_memory_weight(hi, amount=0.5)
check("weight already above cap: unchanged, never reduced",
      db.get_memory_entry(hi)["weight"] == 9.0)
os.unlink(path)

# ---------------------------------------------------------------------------
print(f"\n{'='*50}")
print(f"PASSED: {_passed}  FAILED: {_failed}")
if _failed:
    raise SystemExit(1)
print("All F7+F10 tests passed.")
