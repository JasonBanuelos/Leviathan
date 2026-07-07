"""Tests for the reactivation-cap awareness layer (618459 idle-livelock fix).

Run 618459: three roots hit MAX_REACTIVATIONS → get_active_root_task returns
None → the no-project idle path dispatches a structural cycle every iteration
for the chronically re-firing stalled_subtree flag on goal_argmax_jason_r →
each cycle correctly concludes structural_done/idle_ack → the flag re-fires
next consolidation pass → livelock. Three coordinated pieces under test:

  1. stalled_subtree suppression — a subtree whose ONLY incomplete tasks
     sit under reactivation-capped roots is frozen by design, not stalled
     (consolidation._emit_drift_flags + db.get_goal_subtree_incomplete_breakdown)
  2. capped-root surfacing — one [REACTIVATION_CAP] message + one
     post-mortem deliberation per capped root, ever
     (consolidation._surface_capped_roots)
  3. flag-driven structural dispatch damper — one inspection per goal per
     STRUCTURAL_FLAG_COOLDOWN_S while the flag set is unchanged (§55
     drift-flag flywheel; run_cognitive._should_damp_flag_structural)

Run: python3 test_reactivation_cap_drift.py
"""
import os
import tempfile

from db import MiniDatabase, MAX_REACTIVATIONS
from consolidation import ConsolidationEngine

_passed = 0
_failed = 0

OLD_TS = "2020-01-01 00:00:00"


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


def _insert_goal(db, gid, iteration_at_creation=0):
    _exec(db,
          "INSERT INTO goals (id, description, status, iteration_at_creation)"
          " VALUES (?, ?, 'active', ?)",
          (gid, f"desc {gid}", iteration_at_creation))


def _insert_task(db, tid, parent_id, goal_id, status, reactivations=None):
    _exec(db,
          "INSERT INTO tasks (id, parent_id, goal_id, status, goal,"
          " reactivation_count, created_at, updated_at)"
          " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
          (tid, parent_id, goal_id, status, f"goal text {tid}",
           reactivations, OLD_TS, OLD_TS))


def _engine(db):
    # _emit_drift_flags / _surface_capped_roots never touch the LLM runner
    # or prompt loader, so the engine can run headless in tests.
    return ConsolidationEngine(db, None, None)


def test_breakdown():
    print("get_goal_subtree_incomplete_breakdown:")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_g1")
        _insert_goal(db, "goal_g2")
        _exec(db, "INSERT INTO goal_edges (from_goal, to_goal, relation)"
                  " VALUES ('goal_g2', 'goal_g1', 'contributes_to')")

        # Capped root with two incomplete descendants (one tagged to the
        # child goal — exercises the contributes_to subtree walk).
        _insert_task(db, "task_r1", None, "goal_g1", "done",
                     reactivations=MAX_REACTIVATIONS)
        _insert_task(db, "task_c1", "task_r1", "goal_g1", "pending")
        _insert_task(db, "task_c2", "task_r1", "goal_g2", "failed")

        bd = db.get_goal_subtree_incomplete_breakdown("goal_g1")
        check("all incomplete under capped root",
              bd == {"incomplete_total": 2, "incomplete_capped": 2})
        check("child-goal scope sees only its own task",
              db.get_goal_subtree_incomplete_breakdown("goal_g2")
              == {"incomplete_total": 1, "incomplete_capped": 1})

        # A live (uncapped) incomplete root breaks the all-capped condition.
        _insert_task(db, "task_r2", None, "goal_g1", "active")
        bd = db.get_goal_subtree_incomplete_breakdown("goal_g1")
        check("live root makes it mixed",
              bd == {"incomplete_total": 3, "incomplete_capped": 2})

        # Below-cap reactivation count does not count as capped.
        _exec(db, "UPDATE tasks SET reactivation_count = ? WHERE id = 'task_r1'",
              (MAX_REACTIVATIONS - 1,))
        bd = db.get_goal_subtree_incomplete_breakdown("goal_g1")
        check("below-cap root is not capped",
              bd == {"incomplete_total": 3, "incomplete_capped": 0})

        check("empty subtree → zeros",
              db.get_goal_subtree_incomplete_breakdown("goal_missing")
              == {"incomplete_total": 0, "incomplete_capped": 0})
    finally:
        os.unlink(path)


def test_stalled_suppression():
    print("stalled_subtree suppression in _emit_drift_flags:")
    db, path = make_db()
    engine = _engine(db)
    try:
        _insert_goal(db, "goal_g1", iteration_at_creation=0)
        _insert_task(db, "task_r1", None, "goal_g1", "done",
                     reactivations=MAX_REACTIVATIONS)
        _insert_task(db, "task_c1", "task_r1", "goal_g1", "pending")

        # Pass 1 at iteration 5: records descendant activity, nothing stalled.
        db._set_system_state("main_loop_iteration", 5)
        engine._emit_drift_flags()
        check("fresh activity → no flag",
              db.get_drift_flags("goal_g1") == [])

        # Pass 2 at iteration 20: 15 quiet cycles → stalled condition holds,
        # but every incomplete task is frozen under the capped root →
        # suppressed.
        db._set_system_state("main_loop_iteration", 20)
        engine._emit_drift_flags()
        check("frozen-by-cap subtree → flag suppressed",
              db.get_drift_flags("goal_g1") == [])

        # A live incomplete root (old timestamp so the activity anchor does
        # not refresh) makes the subtree mixed → the flag fires normally.
        _insert_task(db, "task_r2", None, "goal_g1", "active")
        engine._emit_drift_flags()
        flags = db.get_drift_flags("goal_g1")
        check("mixed subtree → stalled_subtree fires",
              [f["flag_type"] for f in flags] == ["stalled_subtree"])

        # The live work completes → back to all-frozen → the standing flag
        # is cleared on the next pass (the clearing-transition branch).
        _exec(db, "UPDATE tasks SET status = 'done', updated_at = ?"
                  " WHERE id = 'task_r2'", (OLD_TS,))
        engine._emit_drift_flags()
        check("re-frozen subtree → standing flag cleared",
              db.get_drift_flags("goal_g1") == [])
    finally:
        os.unlink(path)


def test_surfacing():
    print("_surface_capped_roots (D2 message + post-mortem deliberation):")
    db, path = make_db()
    engine = _engine(db)
    try:
        _insert_goal(db, "goal_g1")
        _insert_task(db, "task_r1", None, "goal_g1", "done",
                     reactivations=MAX_REACTIVATIONS)
        _insert_task(db, "task_c1", "task_r1", "goal_g1", "pending")
        # Capped but fully complete → nothing to post-mortem.
        _insert_task(db, "task_r3", None, "goal_g1", "done",
                     reactivations=MAX_REACTIVATIONS + 2)

        check("first pass surfaces one root",
              engine._surface_capped_roots() == 1)
        delibs = db.get_active_deliberations()
        check("post-mortem deliberation created",
              len(delibs) == 1
              and delibs[0]["title"] == "Reactivation-cap post-mortem: task_r1"
              and delibs[0]["goal_id"] == "goal_g1")
        with db._get_connection() as conn:
            n_msgs = conn.execute(
                "SELECT COUNT(*) AS n FROM messages"
                " WHERE sender = 'system'"
                "   AND content LIKE '[REACTIVATION_CAP]%'").fetchone()["n"]
        check("[REACTIVATION_CAP] system message written", n_msgs == 1)

        check("second pass is a no-op", engine._surface_capped_roots() == 0)

        # Concluding the post-mortem must NOT reopen it: dedup anchors on
        # the deterministic title across any status.
        db.conclude_deliberation(delibs[0]["id"], "retired the remainder")
        check("concluded post-mortem stays closed",
              engine._surface_capped_roots() == 0)

        # A second root capping later gets its own surfacing.
        _insert_task(db, "task_r4", None, "goal_g1", "done",
                     reactivations=MAX_REACTIVATIONS)
        _insert_task(db, "task_c4", "task_r4", "goal_g1", "stuck")
        check("newly capped root surfaces independently",
              engine._surface_capped_roots() == 1)
    finally:
        os.unlink(path)


def test_flag_damper_markers():
    print("DB flag-structural marker roundtrip:")
    db, path = make_db()
    try:
        check("empty DB → None", db.last_flag_structural("goal_x") is None)
        db.note_flag_structural("goal_x", "stalled_subtree", epoch=1000)
        check("roundtrip",
              db.last_flag_structural("goal_x") == (1000, "stalled_subtree"))
        check("per-goal isolation",
              db.last_flag_structural("goal_y") is None)
        db.note_flag_structural("goal_x", "aspirational_orphan,stalled_subtree",
                                epoch=2000)
        check("overwrite",
              db.last_flag_structural("goal_x")
              == (2000, "aspirational_orphan,stalled_subtree"))
    finally:
        os.unlink(path)


def test_flag_damper_decision():
    print("_should_damp_flag_structural decision logic:")
    from run_cognitive import (
        _should_damp_flag_structural, STRUCTURAL_FLAG_COOLDOWN_S)
    db, path = make_db()
    try:
        g_stalled = {"id": "goal_x", "flag_types": "stalled_subtree"}
        g_both = {"id": "goal_x",
                  "flag_types": "stalled_subtree,aspirational_orphan"}
        g_both_reordered = {"id": "goal_x",
                            "flag_types": "aspirational_orphan,stalled_subtree"}
        g_other = {"id": "goal_y", "flag_types": "stalled_subtree"}

        check("first sighting not damped",
              _should_damp_flag_structural(db, g_stalled, now=1000) is False)
        check("same goal+flags inside window damped",
              _should_damp_flag_structural(db, g_stalled, now=1360) is True)
        check("damped check does not refresh the clock",
              db.last_flag_structural("goal_x") == (1000, "stalled_subtree"))
        check("different goal not damped",
              _should_damp_flag_structural(db, g_other, now=1360) is False)

        check("changed flag set dispatches immediately",
              _should_damp_flag_structural(db, g_both, now=1500) is False)
        check("flag-set signature is order-insensitive",
              _should_damp_flag_structural(db, g_both_reordered, now=1600)
              is True)

        after = 1500 + STRUCTURAL_FLAG_COOLDOWN_S + 1
        check("same set after window dispatches again",
              _should_damp_flag_structural(db, g_both, now=after) is False)
    finally:
        os.unlink(path)


if __name__ == "__main__":
    test_breakdown()
    test_stalled_suppression()
    test_surfacing()
    test_flag_damper_markers()
    test_flag_damper_decision()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
