"""The consolidation pass turns task failures into goal failure state (#46).

Task-level capture has worked all along — db.record_failure writes the
`failures` table from five sites. Nothing consumed that to set goal-level
state, because goals.py was complete, tested, and imported by nothing but
its own test. Every goal in the live database therefore had failure_state
NULL no matter how many of its tasks died.

ConsolidationEngine._scan_goal_failures closes that. Tested here: that it
marks, that its knob works in all three positions, and — the one that
matters on a live pipeline — that it is idempotent, because a scan that
re-marks every pass would rewrite last_failure_reason forever and make the
column useless as a record of when a goal first failed.

Run: python3 test_goal_failure_scan.py
"""
import os
import tempfile

import consolidation
from consolidation import ConsolidationEngine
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


def _seed_failed_goal(db, gid="goal_f"):
    _exec(db, "INSERT INTO goals (id, description, status, kind) "
              "VALUES (?, ?, 'active', 'destination')", (gid, "a doomed goal"))
    _exec(db, "INSERT INTO tasks (id, goal, status, goal_id) "
              "VALUES (?, ?, 'failed', ?)", (f"{gid}_t1", "t1", gid))
    return gid


def _engine(db):
    # Established idiom (test_consolidation_goal_tagging.py:89): the pure-SQL
    # paths need no prompt loader and no agent runner.
    return ConsolidationEngine(db, None, None)


def _with_mode(mode, fn):
    prior = consolidation.GOAL_FAILURE_SCAN
    consolidation.GOAL_FAILURE_SCAN = mode
    try:
        return fn()
    finally:
        consolidation.GOAL_FAILURE_SCAN = prior


def test_marks_failed_goals():
    print("scan marks a goal whose tasks all failed:")
    db, path = make_db()
    try:
        gid = _seed_failed_goal(db)
        marked = _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        check("reports one goal marked", marked == 1)
        stats = db.get_goal_failure_stats(gid)
        check("failure_state == 'failed'", stats.get("failure_state") == "failed")
        check("reason recorded",
              stats.get("last_failure_reason") == "all_tasks_failed")
    finally:
        os.unlink(path)


def test_idempotent():
    print("a second pass does not re-mark:")
    db, path = make_db()
    try:
        _seed_failed_goal(db)
        first = _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        second = _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        check("first pass marks", first == 1)
        check("second pass marks nothing", second == 0)
    finally:
        os.unlink(path)


def test_detect_mode_writes_nothing():
    print("'detect' mode logs without writing:")
    db, path = make_db()
    try:
        gid = _seed_failed_goal(db)
        marked = _with_mode("detect", lambda: _engine(db)._scan_goal_failures())
        check("returns 0 (nothing marked)", marked == 0)
        check("failure_state untouched",
              db.get_goal_failure_stats(gid).get("failure_state") is None)
    finally:
        os.unlink(path)


def test_off_mode_skips():
    print("'off' skips entirely:")
    db, path = make_db()
    try:
        gid = _seed_failed_goal(db)
        marked = _with_mode("off", lambda: _engine(db)._scan_goal_failures())
        check("returns 0", marked == 0)
        check("failure_state untouched",
              db.get_goal_failure_stats(gid).get("failure_state") is None)
    finally:
        os.unlink(path)


def test_healthy_goal_untouched():
    print("a goal with live tasks is left alone:")
    db, path = make_db()
    try:
        _exec(db, "INSERT INTO goals (id, description, status, kind) "
                  "VALUES ('goal_ok', 'fine', 'active', 'destination')")
        _exec(db, "INSERT INTO tasks (id, goal, status, goal_id) "
                  "VALUES ('ok_t1', 't', 'active', 'goal_ok')")
        marked = _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        check("nothing marked", marked == 0)
        check("failure_state still NULL",
              db.get_goal_failure_stats("goal_ok").get("failure_state") is None)
    finally:
        os.unlink(path)


def test_wired_into_the_pass():
    print("the scan is actually reachable from run_consolidation_pass:")
    # The whole point of #46 was a module nobody called. A test that only
    # exercises the method directly would have passed before this change too.
    import inspect
    src = inspect.getsource(ConsolidationEngine.run_consolidation_pass)
    check("run_consolidation_pass calls _scan_goal_failures",
          "_scan_goal_failures" in src)


if __name__ == "__main__":
    test_marks_failed_goals()
    test_idempotent()
    test_detect_mode_writes_nothing()
    test_off_mode_skips()
    test_healthy_goal_untouched()
    test_wired_into_the_pass()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
