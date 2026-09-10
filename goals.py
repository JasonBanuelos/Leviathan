# ==============================================================
# UNWIRED as of 2026-09-10. Imported only by test_goal_failure_detection.py.
#
# Verified by docs/audit/LIVE_DEAD_CENSUS.md (rerun: python3
# live_dead_census.py). This module is complete and tested, and no
# production code path calls any of its three functions. Its database
# half is unreferenced too: db.increment_goal_failure_count (db.py:2094)
# and db.get_goal_failure_stats have no callers outside this file and
# its test, and the four goals columns they maintain (failure_state,
# last_failure_reason, recovery_attempt_count, last_recovery_at,
# migrated at db.py:862-865) are therefore never populated in the live
# database.
#
# The migration comment for those columns says the failure_state value
# vocabulary "will be defined by the recovery code that writes it".
# That code is this module, and nothing calls it.
#
# This is the one real gap in the failure layer, not one of several.
# Task-level capture works: db.record_failure (db.py:1140) writes the
# `failures` table automatically from five sites. Nothing aggregates
# that stream into goal-level state, which is exactly this module's
# job -- so every goal in the live database has failure_state NULL no
# matter how many of its tasks failed.
#
# Fate is OPEN_ITEMS proposal #46: wire detect_goal_failures into the
# consolidation pass or the idle ladder.
# ==============================================================
"""Gen-2 goal failure detection.

Pure detection plus thin mutation wrappers over the db.py Gen-2 contract.

detect_goal_failures() is a PURE READ: it scans active goals whose
failure_state is NULL or 'recovering' and reports (goal_id, reason) tuples
without writing anything. mark_goal_failed() delegates to the existing
Database.increment_goal_failure_count() (db.py:2086); record_recovery_attempt()
owns its own UPDATE because no existing db method covers recovery bookkeeping.
Both mutators follow the never-raises pattern of db.py:2086-2102 -- failure
bookkeeping must not crash the path it is recording.
"""

import db as dbmod


def detect_goal_failures(db: dbmod.MiniDatabase) -> list[tuple[str, str]]:
    """Scan goals WHERE status='active' AND (failure_state IS NULL OR
    failure_state='recovering') and return (goal_id, reason) tuples.

    Reasons, checked in order -- a goal matching multiple rules yields ONE
    entry (the first matching reason):

    (a) 'all_tasks_failed' -- goal has >=1 task and ALL its tasks have
        status IN ('failed', 'failed_resolved').
    (b) 'stuck_threshold_exceeded' -- the goal's project ROOT task
        (parent_id IS NULL) has stuck_iterations >= 4.
    (c) 'done_gate_refusals_exceeded' -- goals.done_refusal_count >=
        dbmod.DONE_GATE_DELIB_AFTER.

    PURE READ -- no writes of any kind.
    """
    failures: list[tuple[str, str]] = []
    with db._get_connection() as conn:
        eligible = conn.execute(
            "SELECT id, done_refusal_count FROM goals "
            "WHERE status = 'active' "
            "AND (failure_state IS NULL OR failure_state = 'recovering')"
        ).fetchall()
        if not eligible:
            return failures
        all_failed_goal_ids = {
            row["goal_id"]
            for row in conn.execute(
                "SELECT goal_id, COUNT(*) AS total, "
                "SUM(CASE WHEN status IN ('failed', 'failed_resolved') "
                "THEN 1 ELSE 0 END) AS failed "
                "FROM tasks WHERE goal_id IS NOT NULL "
                "GROUP BY goal_id "
                "HAVING total > 0 AND total = failed"
            ).fetchall()
        }
        stuck_goal_ids = {
            row["goal_id"]
            for row in conn.execute(
                "SELECT goal_id FROM tasks "
                "WHERE goal_id IS NOT NULL AND parent_id IS NULL "
                "AND stuck_iterations >= 4"
            ).fetchall()
        }
    for row in eligible:
        goal_id = row["id"]
        if goal_id in all_failed_goal_ids:
            failures.append((goal_id, "all_tasks_failed"))
        elif goal_id in stuck_goal_ids:
            failures.append((goal_id, "stuck_threshold_exceeded"))
        elif (row["done_refusal_count"] or 0) >= dbmod.DONE_GATE_DELIB_AFTER:
            failures.append((goal_id, "done_gate_refusals_exceeded"))
    return failures


def mark_goal_failed(db: dbmod.MiniDatabase, goal_id: str, reason: str) -> None:
    """Thin wrapper over Database.increment_goal_failure_count (db.py:2086).

    The UPDATE itself lives in db.py -- it is never-raises and sets exactly
    failure_state='failed' + last_failure_reason. Do not duplicate it here.
    """
    db.increment_goal_failure_count(goal_id, reason)


def record_recovery_attempt(db: dbmod.MiniDatabase, goal_id: str) -> None:
    """Record a recovery attempt on a goal: flip failure_state to
    'recovering', bump recovery_attempt_count, stamp last_recovery_at.

    No existing db method covers this, so the SQL is owned here. Never
    raises -- mirrors the pattern at db.py:2086-2102.
    """
    try:
        with db._get_connection() as conn:
            conn.execute(
                "UPDATE goals SET failure_state = 'recovering', "
                "recovery_attempt_count = COALESCE(recovery_attempt_count, 0) + 1, "
                "last_recovery_at = CURRENT_TIMESTAMP, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (goal_id,),
            )
            conn.commit()
    except Exception as e:
        print(f"\u26a0\ufe0f  recovery-attempt write failed (non-fatal): {e}")
        return None
