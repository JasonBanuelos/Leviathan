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


def test_clears_when_the_goal_recovers():
    print("scan clears failure_state once a goal stops matching:")
    db, path = make_db()
    try:
        gid = _seed_failed_goal(db)
        _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        check("marked first",
              db.get_goal_failure_stats(gid).get("failure_state") == "failed")

        # Recovery: a new live task means rule (a) no longer holds.
        _exec(db, "INSERT INTO tasks (id, goal, status, goal_id) "
                  "VALUES ('recovered_t', 'retry', 'active', ?)", (gid,))
        changed = _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        check("reports the clear as work", changed == 1)
        stats = db.get_goal_failure_stats(gid)
        check("failure_state back to NULL", stats.get("failure_state") is None)
        check("last_failure_reason cleared",
              stats.get("last_failure_reason") is None)
    finally:
        os.unlink(path)


def test_does_not_oscillate():
    print("a still-failing goal is not cleared and re-marked forever:")
    db, path = make_db()
    try:
        gid = _seed_failed_goal(db)
        first = _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        # Nothing about the goal changed, so passes 2 and 3 must be no-ops.
        second = _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        third = _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        check("pass 1 marks", first == 1)
        check("pass 2 does nothing", second == 0)
        check("pass 3 does nothing", third == 0)
        check("still marked failed",
              db.get_goal_failure_stats(gid).get("failure_state") == "failed")
    finally:
        os.unlink(path)


def test_clears_regardless_of_goal_status():
    print("a paused goal's stale failure_state still clears:")
    db, path = make_db()
    try:
        gid = _seed_failed_goal(db)
        _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        # Goal gets paused AND recovers. detect_goal_failures only looks at
        # active goals; if clearing copied that filter, this goal would keep
        # failure_state forever — the same ratchet one level down.
        _exec(db, "INSERT INTO tasks (id, goal, status, goal_id) "
                  "VALUES ('paused_t', 'retry', 'active', ?)", (gid,))
        _exec(db, "UPDATE goals SET status = 'paused' WHERE id = ?", (gid,))
        _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        check("cleared despite not being active",
              db.get_goal_failure_stats(gid).get("failure_state") is None)
    finally:
        os.unlink(path)


def test_detect_mode_reports_clears_without_writing():
    print("'detect' mode previews clears too:")
    db, path = make_db()
    try:
        gid = _seed_failed_goal(db)
        _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        _exec(db, "INSERT INTO tasks (id, goal, status, goal_id) "
                  "VALUES ('d_t', 'retry', 'active', ?)", (gid,))
        changed = _with_mode("detect", lambda: _engine(db)._scan_goal_failures())
        check("returns 0", changed == 0)
        check("failure_state untouched by detect mode",
              db.get_goal_failure_stats(gid).get("failure_state") == "failed")
    finally:
        os.unlink(path)


def test_mark_and_clear_are_disjoint():
    print("no goal is ever in both lists:")
    db, path = make_db()
    try:
        # One goal that should be marked, one already-marked that recovered.
        _seed_failed_goal(db, "goal_new_fail")
        recovered = _seed_failed_goal(db, "goal_recovered")
        _with_mode("on", lambda: _engine(db)._scan_goal_failures())
        _exec(db, "INSERT INTO tasks (id, goal, status, goal_id) "
                  "VALUES ('rt', 'retry', 'active', ?)", (recovered,))
        _exec(db, "UPDATE goals SET failure_state = NULL, "
                  "last_failure_reason = NULL WHERE id = 'goal_new_fail'")

        import goals as goals_mod
        to_mark, to_clear = goals_mod.scan_failure_state(db)
        mark_ids = {gid for gid, _ in to_mark}
        check("goal_new_fail is marked", "goal_new_fail" in mark_ids)
        check("goal_recovered is cleared", recovered in to_clear)
        check("the two sets do not intersect",
              not (mark_ids & set(to_clear)))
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
    test_clears_when_the_goal_recovers()
    test_does_not_oscillate()
    test_clears_regardless_of_goal_status()
    test_detect_mode_reports_clears_without_writing()
    test_mark_and_clear_are_disjoint()
    test_wired_into_the_pass()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
