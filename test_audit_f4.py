"""Tests for GROUNDING_AUDIT F4 — resolved_task_ids gated + all modes.

The old shape: honored ONLY in worker_prompt mode while the prompt said
"works with any mode" (phantom actuator elsewhere), unscoped (any task,
any project), no reason recorded, and failed_resolved drops tasks out of
every incompleteness sensor at once — a quieter mass-silencer than
mark_goal_done. Now: hoisted into handle_brainstormer_output (every
mode), requires resolved_reason (stored to result_summary), scoped to
strict descendants of the active root, terminal tasks refused, one
chronicle line per batch.

Run: python3 test_audit_f4.py
"""
import contextlib
import io
import os
import tempfile

from db import MiniDatabase
from handler import _resolve_tasks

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


def _task(db, tid, status, parent_id=None):
    with db._get_connection() as conn:
        conn.execute(
            "INSERT INTO tasks (id, goal, status, parent_id)"
            " VALUES (?, ?, ?, ?)",
            (tid, f"task {tid}", status, parent_id))
        conn.commit()


class StubOutput:
    def __init__(self, ids, reason=None):
        self.resolved_task_ids = ids
        self.resolved_reason = reason


def _run(db, output, active_root):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        _resolve_tasks(output, db, active_root)
    return buf.getvalue()


def _status(db, tid):
    return db.get_task(tid)["status"]


def _system_messages(db):
    with db._get_connection() as conn:
        return [r["content"] for r in conn.execute(
            "SELECT content FROM messages WHERE sender='system'"
            " ORDER BY created_at")]


# Graph: root_a (active) → child_a1 (failed) → grand_a2 (stuck)
#        root_b (paused) → child_b1 (failed)         [other project]
def build(db):
    _task(db, "task_root_a", "active")
    _task(db, "task_child_a1", "failed", parent_id="task_root_a")
    _task(db, "task_grand_a2", "stuck", parent_id="task_child_a1")
    _task(db, "task_root_b", "paused")
    _task(db, "task_child_b1", "failed", parent_id="task_root_b")
    _task(db, "task_done_a", "done", parent_id="task_root_a")


ROOT = {"id": "task_root_a"}

# ---------------------------------------------------------------------------
print("\n[1] No reason → whole batch refused, nothing written")
db, path = make_db()
build(db)
out = _run(db, StubOutput(["task_child_a1"]), ROOT)
check("refusal is loud", "[RESOLVE_REFUSED]" in out and "resolved_reason" in out)
check("task untouched", _status(db, "task_child_a1") == "failed")
check("refusal chronicled",
      any("[RESOLVE_REFUSED]" in m for m in _system_messages(db)))
os.unlink(path)

# ---------------------------------------------------------------------------
print("\n[2] Scoping: in-project descendants resolve; everything else refused")
db, path = make_db()
build(db)
out = _run(db, StubOutput(
    ["task_child_a1", "task_grand_a2",     # in scope (1 and 2 hops)
     "task_child_b1",                       # other project
     "task_root_a",                         # the active root itself
     "task_done_a",                         # terminal
     "task_ghost"],                         # nonexistent
    reason="superseded by the v2 decomposition"), ROOT)
check("direct child resolved", _status(db, "task_child_a1") == "failed_resolved")
check("grandchild resolved", _status(db, "task_grand_a2") == "failed_resolved")
check("other project's task refused",
      _status(db, "task_child_b1") == "failed" and "outside the active project" in out)
check("active root refused", _status(db, "task_root_a") == "active")
check("done task refused (no history falsification)",
      _status(db, "task_done_a") == "done" and "terminal" in out)
check("ghost id refused without crash", "not found" in out)
reason_rows = [db.get_task(t)["result_summary"]
               for t in ("task_child_a1", "task_grand_a2")]
check("reason stored to result_summary on each",
      all(r and "[RESOLVED] superseded by the v2 decomposition" in r
          for r in reason_rows))
msgs = _system_messages(db)
check("ONE chronicle line for the batch, naming both outcomes",
      len(msgs) == 1 and "[RESOLVED] 2 task(s)" in msgs[0]
      and "[RESOLVE_REFUSED] 4" in msgs[0])
os.unlink(path)

# ---------------------------------------------------------------------------
print("\n[3] No active project → refused toward retire_task")
db, path = make_db()
build(db)
out = _run(db, StubOutput(["task_child_a1"], reason="cleanup"), None)
check("refused with retire_task hint",
      "[RESOLVE_REFUSED]" in out and "retire_task" in out)
check("task untouched", _status(db, "task_child_a1") == "failed")
os.unlink(path)

# ---------------------------------------------------------------------------
print("\n[4] Empty list is a silent no-op")
db, path = make_db()
build(db)
out = _run(db, StubOutput([], reason=None), ROOT)
check("no output, no chronicle", out == "" and _system_messages(db) == [])
os.unlink(path)

# ---------------------------------------------------------------------------
print(f"\n{'='*50}")
print(f"PASSED: {_passed}  FAILED: {_failed}")
if _failed:
    raise SystemExit(1)
print("All F4 tests passed.")
