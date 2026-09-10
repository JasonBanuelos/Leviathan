"""tasks.status 'stuck' has a writer, and goal detection agrees (#45, #46).

Two halves that must stay in step:

1. run_cognitive.worker_action_outcome maps a worker's terminal action to a
   task status. Before 2026-09-10 'finish' -> done and EVERYTHING else ->
   failed, so tasks.status 'stuck' had no writer anywhere in the tree — a
   state declared in db.py's CHECK, given its own icon, and read by
   run_cognitive.py:1164, that could never occur.

2. goals.detect_goal_failures rule (a) counts a goal failed when all its
   tasks are terminal-failed. 'stuck' had to join that set at the same
   moment, or marking a task stuck would quietly drop it out of goal-failure
   detection — the new status would have *reduced* sensing.

The second half is the one worth a regression test: it is invisible, and it
only breaks in the direction of noticing less.

Run: python3 test_worker_stuck_status.py
"""
import os
import tempfile

import goals
from db import MiniDatabase
from run_cognitive import worker_action_outcome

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


def _seed_goal(db, gid):
    _exec(db, "INSERT INTO goals (id, description, status, kind) "
              "VALUES (?, ?, 'active', 'destination')", (gid, f"goal {gid}"))


def _seed_task(db, tid, gid, status, parent=None):
    _exec(db, "INSERT INTO tasks (id, goal, status, goal_id, parent_id) "
              "VALUES (?, ?, ?, ?, ?)", (tid, f"task {tid}", status, gid, parent))


def test_action_mapping():
    print("worker_action_outcome:")
    check("finish → done, no failure_kind",
          worker_action_outcome("finish") == ("done", ""))
    check("stuck → stuck, worker_stuck",
          worker_action_outcome("stuck") == ("stuck", "worker_stuck"))
    check("anything else → failed, worker_no_finish",
          worker_action_outcome("run_bash") == ("failed", "worker_no_finish"))
    check("unknown action falls back to failed, never done",
          worker_action_outcome("something_new")[0] == "failed")


def test_stuck_status_is_writable():
    print("tasks.status 'stuck' survives a write (CHECK constraint):")
    db, path = make_db()
    try:
        _seed_goal(db, "goal_s")
        _seed_task(db, "task_s", "goal_s", "active")
        db.update_task_status("task_s", "stuck")
        check("status reads back as stuck",
              db.get_task("task_s")["status"] == "stuck")
    finally:
        os.unlink(path)


def test_stuck_counts_toward_goal_failure():
    print("goals.detect_goal_failures rule (a) counts 'stuck':")
    db, path = make_db()
    try:
        # All tasks stuck → the goal is failed. This is the case that broke
        # silently if rule (a) had not been widened alongside the new writer.
        _seed_goal(db, "goal_all_stuck")
        _seed_task(db, "t1", "goal_all_stuck", "stuck")
        _seed_task(db, "t2", "goal_all_stuck", "stuck")

        # Mixed terminal failure kinds still count.
        _seed_goal(db, "goal_mixed")
        _seed_task(db, "t3", "goal_mixed", "stuck")
        _seed_task(db, "t4", "goal_mixed", "failed")
        _seed_task(db, "t5", "goal_mixed", "failed_resolved")

        # One live task means the goal is NOT failed — the guard against
        # over-eager marking.
        _seed_goal(db, "goal_partial")
        _seed_task(db, "t6", "goal_partial", "stuck")
        _seed_task(db, "t7", "goal_partial", "active")

        detected = dict(goals.detect_goal_failures(db))
        check("all-stuck goal detected",
              detected.get("goal_all_stuck") == "all_tasks_failed")
        check("mixed stuck/failed/failed_resolved detected",
              detected.get("goal_mixed") == "all_tasks_failed")
        check("goal with one active task NOT detected",
              "goal_partial" not in detected)
    finally:
        os.unlink(path)


def test_detection_is_a_pure_read():
    print("detect_goal_failures writes nothing:")
    db, path = make_db()
    try:
        _seed_goal(db, "goal_pure")
        _seed_task(db, "t8", "goal_pure", "stuck")
        goals.detect_goal_failures(db)
        stats = db.get_goal_failure_stats("goal_pure")
        check("failure_state still NULL after detection",
              stats.get("failure_state") is None)
    finally:
        os.unlink(path)


if __name__ == "__main__":
    test_action_mapping()
    test_stuck_status_is_writable()
    test_stuck_counts_toward_goal_failure()
    test_detection_is_a_pure_read()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
