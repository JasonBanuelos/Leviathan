"""Tests for the done-gate (GROUNDING_SPEC Part 1).

The gate grounds a goal's 'done' transition in evidence the agent can't author,
killing the run-618486 phantom-completion shape (a goal marked satisfied → done
over an empty / all-failed task tree, with no artifact in existence).

Under test (db.update_goal_status / db.verify_goal_completion):
  1. a destination with no deliverable is refused
  2. a done descendant task (or done child goal) grounds the close
  3. a direction is never closable
  4. a declared done_condition verifies structurally (tables/files/min_done_tasks)
  5. force=True and the 'off'/'warn' gate modes let a close through but record
     it as ungrounded and never claim verified=1
  6. a refused close does not mutate the goal's status

Run: python3 test_done_gate.py
"""
import json
import os
import tempfile

import db as dbmod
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


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return MiniDatabase(path), path


def _exec(db, sql, params=()):
    with db._get_connection() as conn:
        conn.execute(sql, params)
        conn.commit()


def _insert_goal(db, gid, kind=None, done_condition=None):
    _exec(db,
          "INSERT INTO goals (id, description, status, kind, done_condition)"
          " VALUES (?, ?, 'active', ?, ?)",
          (gid, f"desc {gid}", kind, done_condition))


def _insert_task(db, tid, goal_id, status):
    _exec(db,
          "INSERT INTO tasks (id, parent_id, goal_id, status, goal,"
          " created_at, updated_at)"
          " VALUES (?, NULL, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
          (tid, goal_id, status, f"goal text {tid}"))


def _status(db, gid):
    return db.get_goal(gid)["status"]


def test_destination_needs_deliverable():
    print("destination with no deliverable is refused:")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_empty")  # untyped → destination by default
        res = db.update_goal_status("goal_empty", "done")
        check("blocked", res and res.get("blocked") is True)
        check("reason names phantom shape", "no deliverable" in (res.get("reason") or ""))
        check("status unchanged (still active)", _status(db, "goal_empty") == "active")

        # A merely-failed task is not a deliverable.
        _insert_task(db, "task_fail", "goal_empty", "failed")
        check("failed task is not a deliverable",
              db.update_goal_status("goal_empty", "done").get("blocked") is True)
    finally:
        os.remove(path)


def test_done_task_grounds_close():
    print("a done descendant task grounds the close:")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_g")
        _insert_task(db, "task_done", "goal_g", "done")
        res = db.update_goal_status("goal_g", "done")
        check("allowed", res and res.get("ok") is True and not res.get("blocked"))
        check("verified=0 (baseline, no declared condition)", res.get("verified") == 0)
        check("status is done", _status(db, "goal_g") == "done")
        ev = db.get_goal("goal_g")["completion_evidence"] or ""
        check("evidence recorded", "done_tasks" in ev)
    finally:
        os.remove(path)


def test_done_child_goal_grounds_close():
    print("a done child goal grounds a decomposition-parent close:")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_parent")
        _insert_goal(db, "goal_child")
        _exec(db, "UPDATE goals SET status='done' WHERE id='goal_child'")
        _exec(db, "INSERT INTO goal_edges (from_goal, to_goal, relation)"
                  " VALUES ('goal_child', 'goal_parent', 'contributes_to')")
        res = db.update_goal_status("goal_parent", "done")
        check("parent allowed on done child goal", res.get("ok") is True)
        check("status is done", _status(db, "goal_parent") == "done")
    finally:
        os.remove(path)


def test_direction_never_closable():
    print("a direction is never closable:")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_dir", kind="direction")
        _insert_task(db, "task_done", "goal_dir", "done")  # even with a deliverable
        res = db.update_goal_status("goal_dir", "done")
        check("blocked", res.get("blocked") is True)
        check("reason names direction", "direction" in (res.get("reason") or ""))
        check("status unchanged", _status(db, "goal_dir") == "active")
    finally:
        os.remove(path)


def test_done_condition_structural():
    print("declared done_condition verifies structurally:")
    db, path = make_db()
    try:
        # tables: 'goals' exists → passes → verified=1
        _insert_goal(db, "goal_tbl", done_condition='{"tables": ["goals"]}')
        res = db.update_goal_status("goal_tbl", "done")
        check("existing table passes", res.get("ok") is True)
        check("verified=1 on satisfied done_condition", res.get("verified") == 1)

        # files: a missing path → fails → blocked (even though a done task exists)
        _insert_goal(db, "goal_file",
                     done_condition='{"files": ["/no/such/grounding/file"]}')
        _insert_task(db, "task_done2", "goal_file", "done")
        res = db.update_goal_status("goal_file", "done")
        check("missing declared file blocks", res.get("blocked") is True)
        check("status unchanged", _status(db, "goal_file") == "active")

        # a present file passes
        _insert_goal(db, "goal_file_ok",
                     done_condition=json.dumps({"files": [__file__]}))
        res = db.update_goal_status("goal_file_ok", "done")
        check("present declared file passes", res.get("ok") is True)
    finally:
        os.remove(path)


def test_force_and_modes():
    print("force / warn / off let a close through but never claim verified:")
    db, path = make_db()
    saved_mode = dbmod.DONE_GATE_MODE
    try:
        _insert_goal(db, "goal_force")
        res = db.update_goal_status("goal_force", "done", force=True)
        check("force allows", res.get("ok") is True and _status(db, "goal_force") == "done")
        check("force stays verified=0", res.get("verified") == 0)
        ev = db.get_goal("goal_force")["completion_evidence"] or ""
        check("force recorded as ungrounded", "ungrounded" in ev)

        _insert_goal(db, "goal_warn")
        dbmod.DONE_GATE_MODE = "warn"
        res = db.update_goal_status("goal_warn", "done")
        check("warn allows", res.get("ok") is True and _status(db, "goal_warn") == "done")
        check("warn stays verified=0", res.get("verified") == 0)

        _insert_goal(db, "goal_off")
        dbmod.DONE_GATE_MODE = "off"
        res = db.update_goal_status("goal_off", "done")
        check("off allows", res.get("ok") is True and _status(db, "goal_off") == "done")
    finally:
        dbmod.DONE_GATE_MODE = saved_mode
        os.remove(path)


def test_non_done_transitions_untouched():
    print("non-'done' transitions are unchanged (return None, no gate):")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_x")
        check("paused returns None", db.update_goal_status("goal_x", "paused") is None)
        check("status is paused", _status(db, "goal_x") == "paused")
        check("active returns None", db.update_goal_status("goal_x", "active") is None)
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_destination_needs_deliverable()
    test_done_task_grounds_close()
    test_done_child_goal_grounds_close()
    test_direction_never_closable()
    test_done_condition_structural()
    test_force_and_modes()
    test_non_done_transitions_untouched()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
