"""Seeded-scenario tests for the goals.py failure-detection module (Gen-2).

Under test (goals.detect_goal_failures / goals.mark_goal_failed /
goals.record_recovery_attempt, with db.get_goal_failure_stats as the read
surface for mutation checks):
  1. all_tasks_failed: a goal whose tasks are all failed/failed_resolved
  2. stuck_threshold_exceeded: a root task with stuck_iterations >= 4
  3. done_gate_refusals_exceeded: done_refusal_count >= DONE_GATE_DELIB_AFTER
  4. a healthy control goal is absent from the results
  5. an already-failed goal (failure_state='failed') is skipped by detect
  6. a recovering goal (failure_state='recovering') is still scanned
  7. mark_goal_failed / record_recovery_attempt mutations are visible via
     db.get_goal_failure_stats

detect_goal_failures is a PURE READ; every scenario seeds its own throwaway
SQLite DB and asserts the EXACT (goal_id, reason) set via sorted() on both
sides.

Run: PYTHONPATH=. python3 .staged/test_goal_failure_detection.py
"""
import os
import sys
import tempfile

import db as dbmod
from db import MiniDatabase
import goals

_passed = 0
_failed = 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  \u2705 {name}")
    else:
        _failed += 1
        print(f"  \u274c {name}")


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


def test_all_tasks_failed():
    print("scenario 1: all_tasks_failed")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_zombie")
        _insert_task(db, "t_z1", "goal_zombie", "failed")
        _insert_task(db, "t_z2", "goal_zombie", "failed_resolved")
        results = goals.detect_goal_failures(db)
        check("detect returns exactly {(goal_zombie, all_tasks_failed)}",
              sorted(results) == sorted([("goal_zombie", "all_tasks_failed")]))
    finally:
        os.remove(path)


def test_stuck_threshold_exceeded():
    print("scenario 2: stuck_threshold_exceeded")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_stuck")
        # root task (parent_id NULL) stays 'active' so rule (a) cannot fire
        _insert_task(db, "t_s1", "goal_stuck", "active")
        _exec(db, "UPDATE tasks SET stuck_iterations=4 WHERE id=?", ("t_s1",))
        results = goals.detect_goal_failures(db)
        check("detect returns exactly {(goal_stuck, stuck_threshold_exceeded)}",
              sorted(results) == sorted([("goal_stuck", "stuck_threshold_exceeded")]))
    finally:
        os.remove(path)


def test_done_gate_refusals_exceeded():
    print("scenario 3: done_gate_refusals_exceeded")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_refused")
        # 'pending' task: rules (a) and (b) cannot fire
        _insert_task(db, "t_r1", "goal_refused", "pending")
        _exec(db, "UPDATE goals SET done_refusal_count=? WHERE id=?",
              (dbmod.DONE_GATE_DELIB_AFTER, "goal_refused"))
        results = goals.detect_goal_failures(db)
        check("detect returns exactly {(goal_refused, done_gate_refusals_exceeded)}",
              sorted(results) == sorted([("goal_refused", "done_gate_refusals_exceeded")]))
    finally:
        os.remove(path)


def test_healthy_goal_absent():
    print("scenario 4: healthy control")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_ok")
        _insert_task(db, "t_o1", "goal_ok", "pending")
        results = goals.detect_goal_failures(db)
        check("healthy goal absent from results",
              "goal_ok" not in [gid for gid, _ in results])
        check("detect returns exactly the empty set",
              sorted(results) == sorted([]))
    finally:
        os.remove(path)


def test_already_failed_goal_skipped():
    print("scenario 5: already-failed goal skipped")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_done_f")
        _insert_task(db, "t_f1", "goal_done_f", "failed")
        _exec(db, "UPDATE goals SET failure_state='failed' WHERE id=?",
              ("goal_done_f",))
        results = goals.detect_goal_failures(db)
        check("already-failed goal absent from results",
              "goal_done_f" not in [gid for gid, _ in results])
        check("detect returns exactly the empty set",
              sorted(results) == sorted([]))
    finally:
        os.remove(path)


def test_recovering_goal_still_scanned():
    print("scenario 6: recovering goal still scanned")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_rec")
        _insert_task(db, "t_rec1", "goal_rec", "failed")
        _exec(db, "UPDATE goals SET failure_state='recovering' WHERE id=?",
              ("goal_rec",))
        results = goals.detect_goal_failures(db)
        check("detect returns exactly {(goal_rec, all_tasks_failed)}",
              sorted(results) == sorted([("goal_rec", "all_tasks_failed")]))
    finally:
        os.remove(path)


def test_mutations():
    print("scenario 7: mark_goal_failed / record_recovery_attempt mutations")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_ok")
        _insert_task(db, "t_m1", "goal_ok", "pending")
        goals.mark_goal_failed(db, "goal_ok", "all_tasks_failed")
        stats = db.get_goal_failure_stats("goal_ok")
        check("failure_state == 'failed' after mark_goal_failed",
              stats.get("failure_state") == "failed")
        check("last_failure_reason == 'all_tasks_failed'",
              stats.get("last_failure_reason") == "all_tasks_failed")
        goals.record_recovery_attempt(db, "goal_ok")
        goals.record_recovery_attempt(db, "goal_ok")
        stats = db.get_goal_failure_stats("goal_ok")
        check("failure_state == 'recovering' after two recovery attempts",
              stats.get("failure_state") == "recovering")
        check("recovery_attempt_count == 2",
              stats.get("recovery_attempt_count") == 2)
        check("last_recovery_at is not NULL",
              stats.get("last_recovery_at") is not None)
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_all_tasks_failed()
    test_stuck_threshold_exceeded()
    test_done_gate_refusals_exceeded()
    test_healthy_goal_absent()
    test_already_failed_goal_skipped()
    test_recovering_goal_still_scanned()
    test_mutations()
    print(f"{_passed} passed, {_failed} failed")
    sys.exit(1 if _failed else 0)
