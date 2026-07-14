"""Tests for GROUNDING Part 2 — direction handling in the drift lane.

Live evidence designed against (job 627421, 2026-07-13): with no active
project, stalled_subtree flags on the two confirmed direction goals
(goal_argmax_jason_r, goal_dc072e53) re-fired every ~55s iteration; the
§55 damper capped the damage at two no-op structural cycles per hour —
forever. Part 2 eliminates that shape without losing the "this direction
hasn't been served in N days" signal. Five coordinated pieces under test:

  1. goal_drift_flags admits 'direction_unserved' — CHECK rebuild
     migration for legacy DBs + upsert/clear roundtrip
  2. drift-lane split in _emit_drift_flags — directions are exempt from
     stalled_subtree/aspirational_orphan (legacy flags cleared on the
     first pass after typing) and get the served/not-served rule instead
     (wall-clock days since descendant task activity, creation grace)
  3. structural-dispatch exclusion — get_drift_flagged_goals never
     serves direction_unserved (the flag routes to a lane that
     terminates, not the hourly structural flywheel)
  4. unserved-direction surfacing — one post-mortem deliberation +
     [DIRECTION_UNSERVED] message per unserved stretch, dedup on the
     deterministic title, renotify only after DIRECTION_RENOTIFY_DAYS
  5. backfill_goal_kind.py — mechanical classification (confirmed /
     seeded / declared), ambiguous surfaced not guessed, idempotent
     apply, one-off --set-kind refuses to overwrite

Run: python3 test_direction_drift.py
"""
import os
import sqlite3
import tempfile

from db import MiniDatabase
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


def _insert_goal(db, gid, kind=None, status="active", created_at=None,
                 iteration_at_creation=0, done_condition=None):
    _exec(db,
          "INSERT INTO goals (id, description, status, kind, created_at,"
          " iteration_at_creation, done_condition)"
          " VALUES (?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP), ?, ?)",
          (gid, f"desc {gid}", status, kind, created_at,
           iteration_at_creation, done_condition))


def _insert_task(db, tid, parent_id, goal_id, status, updated_at=OLD_TS):
    _exec(db,
          "INSERT INTO tasks (id, parent_id, goal_id, status, goal,"
          " created_at, updated_at)"
          " VALUES (?, ?, ?, ?, ?, ?, ?)",
          (tid, parent_id, goal_id, status, f"goal text {tid}",
           updated_at, updated_at))


def _flag_types(db, gid):
    return sorted(f["flag_type"] for f in db.get_drift_flags(gid))


def _engine(db):
    # The drift/surfacing passes never touch the LLM runner or prompt
    # loader, so the engine runs headless in tests.
    return ConsolidationEngine(db, None, None)


def test_flag_type_migration():
    print("goal_drift_flags CHECK migration:")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_a")
        _insert_goal(db, "goal_b")
        _insert_goal(db, "goal_legacy")
        # Fresh schema already admits the new type.
        check("fresh DB accepts direction_unserved",
              db.upsert_drift_flag("goal_a", "direction_unserved", "r") is True)
        check("invalid type still refused",
              (lambda: [db.upsert_drift_flag("goal_a", "bogus", "r")])
              and _raises(lambda: db.upsert_drift_flag("goal_a", "bogus", "r")))

        # Simulate a legacy DB: rebuild the table with the OLD two-type
        # CHECK, then re-open (migrations run on open) and verify the
        # rebuild fired and preserved rows.
        raw = sqlite3.connect(path)
        raw.executescript("""
            DROP TABLE goal_drift_flags;
            CREATE TABLE goal_drift_flags (
                goal_id TEXT NOT NULL REFERENCES goals(id),
                flag_type TEXT CHECK(
                    flag_type IN ('aspirational_orphan', 'stalled_subtree')
                ) NOT NULL,
                reason TEXT,
                first_flagged_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (goal_id, flag_type)
            );
            INSERT INTO goal_drift_flags (goal_id, flag_type, reason)
            VALUES ('goal_legacy', 'stalled_subtree', 'old row');
        """)
        raw.commit()
        raw.close()

        db2 = MiniDatabase(path)
        with db2._get_connection() as conn:
            sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table'"
                " AND name='goal_drift_flags'").fetchone()["sql"]
        check("legacy table rebuilt with new CHECK",
              "direction_unserved" in sql)
        check("legacy rows survive the rebuild",
              [f["flag_type"] for f in db2.get_drift_flags("goal_legacy")]
              == ["stalled_subtree"])
        check("rebuilt table accepts direction_unserved",
              db2.upsert_drift_flag("goal_b", "direction_unserved", "r") is True)
        check("clear roundtrip",
              db2.clear_drift_flag("goal_b", "direction_unserved") is True)
    finally:
        os.unlink(path)


def _raises(fn):
    try:
        fn()
        return False
    except Exception:
        return True


def test_direction_exemption():
    print("direction exemption from stalled/orphan (§55/§56 by kind):")
    db, path = make_db()
    engine = _engine(db)
    try:
        db._set_system_state("main_loop_iteration", 50)
        # The 627421 shape: a direction with descendants that stopped
        # moving long ago, ALREADY carrying a stalled flag from before it
        # was typed.
        _insert_goal(db, "goal_dir", kind="direction", created_at=OLD_TS)
        _insert_task(db, "task_r1", None, "goal_dir", "done")
        db.upsert_drift_flag("goal_dir", "stalled_subtree", "legacy")
        db.upsert_drift_flag("goal_dir", "aspirational_orphan", "legacy")

        engine._emit_drift_flags()
        check("legacy stalled/orphan cleared, unserved fires",
              _flag_types(db, "goal_dir") == ["direction_unserved"])

        # The flag re-fires (re_emitted) while unserved — but never
        # stalled/orphan again.
        _, _, re_emitted = engine._emit_drift_flags()
        check("unserved re-fires as re_emitted, lane stays clean",
              re_emitted >= 1
              and _flag_types(db, "goal_dir") == ["direction_unserved"])

        # A stray direction_unserved on a DESTINATION (kind corrected
        # after the flag fired) is cleared.
        _insert_goal(db, "goal_dest", kind="destination", created_at=OLD_TS,
                     iteration_at_creation=50)
        db.upsert_drift_flag("goal_dest", "direction_unserved", "stray")
        engine._emit_drift_flags()
        check("stray unserved flag on a destination cleared",
              "direction_unserved" not in _flag_types(db, "goal_dest"))
    finally:
        os.unlink(path)


def test_served_not_served():
    print("served / not-served sensor:")
    db, path = make_db()
    engine = _engine(db)
    try:
        db._set_system_state("main_loop_iteration", 50)

        # Fresh direction, no descendants: creation grace — served.
        _insert_goal(db, "goal_fresh", kind="direction")
        # Old direction, no descendants ever: unserved.
        _insert_goal(db, "goal_parked", kind="direction", created_at=OLD_TS)
        # Old direction with RECENT task activity: served.
        _insert_goal(db, "goal_served", kind="direction", created_at=OLD_TS)
        _insert_task(db, "task_s1", None, "goal_served", "done",
                     updated_at=None)  # NULL → set below to now
        _exec(db, "UPDATE tasks SET updated_at = CURRENT_TIMESTAMP,"
                  " created_at = CURRENT_TIMESTAMP WHERE id = 'task_s1'")
        # Old direction with only OLD task activity: unserved.
        _insert_goal(db, "goal_stale", kind="direction", created_at=OLD_TS)
        _insert_task(db, "task_o1", None, "goal_stale", "done")

        engine._emit_drift_flags()
        check("fresh direction is served (creation grace)",
              _flag_types(db, "goal_fresh") == [])
        check("never-served old direction flags unserved",
              _flag_types(db, "goal_parked") == ["direction_unserved"])
        check("recent descendant activity counts as served",
              _flag_types(db, "goal_served") == [])
        check("old-only activity flags unserved",
              _flag_types(db, "goal_stale") == ["direction_unserved"])

        # New deliverable activity clears the standing flag next pass.
        _insert_task(db, "task_o2", None, "goal_stale", "active",
                     updated_at=None)
        _exec(db, "UPDATE tasks SET updated_at = CURRENT_TIMESTAMP,"
                  " created_at = CURRENT_TIMESTAMP WHERE id = 'task_o2'")
        engine._emit_drift_flags()
        check("fresh deliverable activity clears unserved",
              _flag_types(db, "goal_stale") == [])

        # Pausing an unserved direction sweeps its flag (the honest
        # silencer covers this lane too).
        db.update_goal_status("goal_parked", "paused")
        engine._emit_drift_flags()
        check("paused direction's flag swept",
              _flag_types(db, "goal_parked") == [])

        # Destinations keep the original rules: an old childless active
        # destination still gets aspirational_orphan.
        _insert_goal(db, "goal_leaf", kind="destination",
                     iteration_at_creation=0)
        engine._emit_drift_flags()
        check("destination orphan rule unchanged",
              _flag_types(db, "goal_leaf") == ["aspirational_orphan"])
    finally:
        os.unlink(path)


def test_structural_lane_exclusion():
    print("get_drift_flagged_goals excludes direction_unserved:")
    db, path = make_db()
    try:
        _insert_goal(db, "goal_dir", kind="direction")
        _insert_goal(db, "goal_dest", kind="destination")
        db.upsert_drift_flag("goal_dir", "direction_unserved", "r")
        db.upsert_drift_flag("goal_dest", "stalled_subtree", "r")

        flagged = db.get_drift_flagged_goals()
        check("unserved-only direction not served to structural dispatch",
              [g["id"] for g in flagged] == ["goal_dest"])
        check("structural flag_types never mention direction_unserved",
              all("direction_unserved" not in (g.get("flag_types") or "")
                  for g in flagged))
        check("flag row still visible for context/inspection",
              _flag_types(db, "goal_dir") == ["direction_unserved"])
    finally:
        os.unlink(path)


def test_surfacing():
    print("_surface_unserved_directions (deliberation + message + renotify):")
    db, path = make_db()
    engine = _engine(db)
    try:
        db._set_system_state("main_loop_iteration", 50)
        _insert_goal(db, "goal_dir", kind="direction", created_at=OLD_TS)
        engine._emit_drift_flags()
        check("precondition: unserved flag standing",
              _flag_types(db, "goal_dir") == ["direction_unserved"])

        check("first pass surfaces one direction",
              engine._surface_unserved_directions() == 1)
        delibs = db.get_active_deliberations()
        check("post-mortem deliberation created",
              len(delibs) == 1
              and delibs[0]["title"] == "Unserved direction: goal_dir"
              and delibs[0]["goal_id"] == "goal_dir")
        with db._get_connection() as conn:
            n_msgs = conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE sender = 'system'"
                " AND content LIKE '[DIRECTION_UNSERVED]%'").fetchone()["n"]
        check("[DIRECTION_UNSERVED] system message written", n_msgs == 1)

        check("second pass is a no-op while the post-mortem is active",
              engine._surface_unserved_directions() == 0)

        # Concluding it does NOT reopen inside the renotify window …
        db.conclude_deliberation(delibs[0]["id"], "proposed a deliverable")
        check("freshly concluded post-mortem blocks re-surfacing",
              engine._surface_unserved_directions() == 0)

        # … but a direction that STAYS unserved past the window gets a
        # fresh post-mortem (once-ever dedup would be parked-forever).
        _exec(db, "UPDATE deliberations SET concluded_at = ?,"
                  " created_at = ? WHERE id = ?",
              (OLD_TS, OLD_TS, delibs[0]["id"]))
        check("still-unserved direction re-surfaces after renotify window",
              engine._surface_unserved_directions() == 1)
        with db._get_connection() as conn:
            n_delibs = conn.execute(
                "SELECT COUNT(*) AS n FROM deliberations"
                " WHERE title = 'Unserved direction: goal_dir'"
            ).fetchone()["n"]
        check("renotify opened a second deliberation row", n_delibs == 2)

        # A paused direction with a stale standing flag is not surfaced.
        _insert_goal(db, "goal_paused", kind="direction", created_at=OLD_TS,
                     status="paused")
        db.upsert_drift_flag("goal_paused", "direction_unserved", "stale")
        active_before = {d["id"] for d in db.get_active_deliberations()}
        engine._surface_unserved_directions()
        check("paused direction not surfaced",
              not any(d["title"] == "Unserved direction: goal_paused"
                      for d in db.get_active_deliberations()
                      if d["id"] not in active_before))
    finally:
        os.unlink(path)


def test_backfill_tool():
    print("backfill_goal_kind classification + apply:")
    import backfill_goal_kind as bf
    db, path = make_db()
    try:
        _insert_goal(db, "goal_argmax_jason_r")          # confirmed (+ seeded)
        _insert_goal(db, "goal_dc072e53")                # confirmed
        _insert_goal(db, "goal_universal_reward")        # seeded
        _insert_goal(db, "goal_declared",
                     done_condition='{"files": ["x.py"]}')  # declared dest
        _insert_goal(db, "goal_amb")                     # ambiguous
        _insert_goal(db, "goal_closed", status="done")   # terminal
        _insert_goal(db, "goal_typed", kind="destination")  # already typed

        buckets = bf.classify_goals(db)
        check("confirmed bucket (confirmed wins over seeded)",
              sorted(g["id"] for g in buckets["confirmed"])
              == ["goal_argmax_jason_r", "goal_dc072e53"])
        check("seeded bucket",
              [g["id"] for g in buckets["seeded"]] == ["goal_universal_reward"])
        check("declared done_condition → destination",
              [g["id"] for g in buckets["declared"]] == ["goal_declared"]
              and buckets["declared"][0]["rule_kind"] == "destination")
        check("ambiguous surfaced, not classified",
              [g["id"] for g in buckets["ambiguous"]] == ["goal_amb"]
              and "rule_kind" not in buckets["ambiguous"][0])
        check("terminal goals skipped",
              [g["id"] for g in buckets["terminal"]] == ["goal_closed"])
        check("sentinel goal skipped",
              [g["id"] for g in buckets["sentinel"]]
              == ["goal_migration_default"])
        check("already-typed goal in no bucket",
              all(g["id"] != "goal_typed"
                  for b in buckets.values() for g in b))

        written = bf.apply_classifications(db, buckets)
        check("apply writes exactly the rule-classified rows", written == 4)
        check("confirmed direction written",
              db.get_goal("goal_argmax_jason_r")["kind"] == "direction")
        check("declared destination written",
              db.get_goal("goal_declared")["kind"] == "destination")
        check("ambiguous left NULL",
              db.get_goal("goal_amb")["kind"] is None)
        check("terminal left NULL",
              db.get_goal("goal_closed")["kind"] is None)
        check("second apply is a no-op (idempotent)",
              bf.apply_classifications(db, bf.classify_goals(db)) == 0)

        # One-off typing after human judgment.
        check("set_kind dry-run writes nothing",
              bf.set_kind(db, "goal_amb", "direction", apply=False) == 0
              and db.get_goal("goal_amb")["kind"] is None)
        check("set_kind --apply writes",
              bf.set_kind(db, "goal_amb", "direction", apply=True) == 0
              and db.get_goal("goal_amb")["kind"] == "direction")
        check("set_kind refuses to overwrite a set kind",
              bf.set_kind(db, "goal_amb", "destination", apply=True) == 1
              and db.get_goal("goal_amb")["kind"] == "direction")
        check("set_kind on a missing goal fails cleanly",
              bf.set_kind(db, "goal_nope", "direction", apply=True) == 1)
    finally:
        os.unlink(path)


if __name__ == "__main__":
    test_flag_type_migration()
    test_direction_exemption()
    test_served_not_served()
    test_structural_lane_exclusion()
    test_surfacing()
    test_backfill_tool()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
