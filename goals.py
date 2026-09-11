# ==============================================================
# WIRED 2026-09-10. Called from ConsolidationEngine._scan_goal_failures,
# which runs every consolidation pass alongside the other pure-SQL
# detectors. Before that this module was complete, tested, and imported
# by nothing but its own test -- so goals.failure_state was NULL for
# every goal in the live database no matter how many of its tasks died,
# even though task-level capture had been working all along
# (db.record_failure -> the `failures` table, five sites).
#
# Two things to keep in step if you edit either:
#
#  * Rule (a)'s terminal-status set below must match what actually gets
#    written to tasks.status. 'stuck' was added on the same day
#    run_cognitive.worker_action_outcome started writing it; a new
#    failure-ish status that is not listed there silently shrinks
#    detection rather than breaking anything.
#  * detect_goal_failures selects goals WHERE failure_state IS NULL OR
#    = 'recovering', so marking is what makes the scan idempotent. A
#    detect-only wiring re-reports the same goals every pass forever.
#  * The two directions MUST share _rule_hits. If detection and recovery
#    ever disagree about what "failing" means, one marks what the other
#    clears and the scan oscillates once per consolidation pass.
#
# The lane is two-way: scan_failure_state returns (to_mark, to_clear) from
# one snapshot, and the consolidation scan acts on both. Marking alone
# would make NULL -> 'failed' automatic on the way in and manual-only on
# the way out -- db.reset_goal_failure existed from the start and nothing
# called it, which is not an exit (ENGINEERING_PRACTICE §9 clause 2).
# Clearing deliberately does NOT filter on status='active' the way
# detection does: a goal marked failed and then paused would otherwise
# keep failure_state forever, which is the same ratchet one level down.
#
# Kill switch: LEVIATHAN_GOAL_FAILURE_SCAN = on | detect | off
# (consolidation.py). 'detect' previews both marks and clears, writing
# nothing.
# History: docs/audit/LIVE_DEAD_CENSUS.md #46.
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
        status IN ('failed', 'failed_resolved', 'stuck').
    (b) 'stuck_threshold_exceeded' -- the goal's project ROOT task
        (parent_id IS NULL) has stuck_iterations >= 4.
    (c) 'done_gate_refusals_exceeded' -- goals.done_refusal_count >=
        dbmod.DONE_GATE_DELIB_AFTER.

    PURE READ -- no writes of any kind.
    """
    with db._get_connection() as conn:
        eligible = conn.execute(
            "SELECT id, done_refusal_count FROM goals "
            "WHERE status = 'active' "
            "AND (failure_state IS NULL OR failure_state = 'recovering')"
        ).fetchall()
        if not eligible:
            return []
        return _rule_hits(conn, eligible)


def detect_recovered_goals(db: dbmod.MiniDatabase) -> list[str]:
    """Return ids of goals carrying a failure_state that no longer match ANY
    of the three rules in detect_goal_failures -- i.e. goals that recovered.

    The mirror of detect_goal_failures, and the reason failure_state is not a
    one-way door. All three rules can stop matching: rule (a) when a goal
    gains a non-terminal task, (b) via db.reset_stuck_iterations ("called
    when progress is made", five production callers), (c) via the
    done_refusal_count = 0 write on a verified close (db.py:2013).

    Scope note: unlike detect_goal_failures this does NOT filter on
    status = 'active'. A goal marked failed and then paused would otherwise
    keep failure_state forever, which is the same ratchet in a different
    shape -- the bug this function exists to close, reintroduced one level
    down.

    Disjoint from detect_goal_failures by construction: a 'recovering' goal
    appears in that one's eligible set only when it matches a rule, and here
    only when it matches none. A 'failed' goal appears only here.

    PURE READ -- no writes of any kind.
    """
    with db._get_connection() as conn:
        marked = conn.execute(
            "SELECT id, done_refusal_count FROM goals "
            "WHERE failure_state IS NOT NULL"
        ).fetchall()
        if not marked:
            return []
        still_failing = {gid for gid, _reason in _rule_hits(conn, marked)}
        return [row["id"] for row in marked if row["id"] not in still_failing]


def scan_failure_state(
    db: dbmod.MiniDatabase,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Both directions in one pass: (to_mark, to_clear).

    Equivalent to calling detect_goal_failures and detect_recovered_goals,
    but evaluates the rules ONCE. Those two each run the pair of task queries
    in _rule_hits, and this runs on every consolidation pass -- which on an
    idle loop is every IDLE_POLL_INTERVAL seconds. Two group-bys over the
    whole tasks table per tick is a cost worth not paying twice.

    It also removes a correctness hazard the separate calls carry: they open
    their own connections, so a task status changing between them could put
    one goal in both lists. Here both sets come from one snapshot and are
    disjoint by construction.

    PURE READ -- no writes of any kind.
    """
    with db._get_connection() as conn:
        eligible = conn.execute(
            "SELECT id, done_refusal_count FROM goals "
            "WHERE status = 'active' "
            "AND (failure_state IS NULL OR failure_state = 'recovering')"
        ).fetchall()
        marked = conn.execute(
            "SELECT id, done_refusal_count FROM goals "
            "WHERE failure_state IS NOT NULL"
        ).fetchall()
        if not eligible and not marked:
            return [], []

        # One evaluation over the union; split the verdict afterwards.
        seen, union = set(), []
        for row in list(eligible) + list(marked):
            if row["id"] not in seen:
                seen.add(row["id"])
                union.append(row)
        hits = dict(_rule_hits(conn, union))

    eligible_ids = {row["id"] for row in eligible}
    to_mark = [(gid, reason) for gid, reason in hits.items()
               if gid in eligible_ids]
    to_clear = [row["id"] for row in marked if row["id"] not in hits]
    return to_mark, to_clear


def clear_goal_failure(db: dbmod.MiniDatabase, goal_id: str) -> None:
    """Clear a recovered goal's failure bookkeeping.

    Thin wrapper over Database.reset_goal_failure (db.py:2130), which is
    never-raises and nulls failure_state / last_failure_reason and zeroes the
    recovery counters. Named for symmetry with mark_goal_failed; the UPDATE
    stays in db.py.
    """
    db.reset_goal_failure(goal_id)


def _rule_hits(conn, rows) -> list[tuple[str, str]]:
    """Evaluate the three failure rules over already-fetched goal rows.

    Shared by detect_goal_failures and detect_recovered_goals so the two can
    never disagree about what "failing" means -- if they drift, one marks
    what the other immediately clears and the scan oscillates every pass.
    Rows need `id` and `done_refusal_count`. Takes an open connection rather
    than a db so both callers evaluate against one consistent snapshot.
    """
    failures: list[tuple[str, str]] = []
    all_failed_goal_ids = {
        row["goal_id"]
        for row in conn.execute(
            "SELECT goal_id, COUNT(*) AS total, "
            # 'stuck' joined this set on 2026-09-10, when
            # worker_action_outcome (run_cognitive.py) started writing it
            # for a worker that declares itself stuck. Those tasks were
            # previously written 'failed' and counted here; leaving
            # 'stuck' out would have silently shrunk goal-failure
            # detection the moment the new status started being written.
            "SUM(CASE WHEN status IN ('failed', 'failed_resolved', 'stuck') "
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
    for row in rows:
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
