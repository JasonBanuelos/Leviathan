# ==============================================================
# UNWIRED as of 2026-09-10. NOTHING IMPORTS THIS MODULE.
#
# Verified by docs/audit/LIVE_DEAD_CENSUS.md (rerun: python3
# live_dead_census.py). Despite transition_task_status's docstring
# below calling itself "the canonical path for all task status
# updates", no production code path reaches it: live status writes
# go directly to db.update_task_status.
#
# Two independent reasons it does nothing, neither of which raises:
#   1. no importer;
#   2. _log_task_event INSERTs into a `task_events` table that does
#      not exist in db.py's schema, inside a try/except that prints
#      and continues.
#
# SUPERSEDED, not merely unwired. _capture_failure below is
# FAILURE_MEMORY_SPEC Part 1 in its ORIGINAL shape -- "no new store
# yet", append a line to the goal scratchpad. A later design won:
# db.record_failure (db.py:1140) writes a proper `failures` table
# (db.py:500) automatically from five sites, and is queryable through
# the query_failures tool. That path is live and healthy. Nothing here
# needs reviving to restore task-level failure capture; it already
# works elsewhere.
#
# Consequences that DO still matter: mark_task_stuck and
# mark_task_awaiting_human are the only writers of tasks.status
# 'stuck'/'awaiting_human' anywhere in the tree, so those two states
# can never occur (STATE_TRANSITION_AUDIT §5b).
#
# Do not treat this file as documentation of how task lifecycle works.
# Proposal #44, as revised by the census: delete rather than wire, once
# two stragglers are re-homed -- mark_task_stuck (see #45) and
# resolve_tasks (live counterpart: handler._resolve_tasks).
# ==============================================================
"""
Task lifecycle manager with failure event logging integration.

Wraps task status transitions and logs all failure-related status changes
to the task_events table for observability and auditability.
"""

import json
import time
from typing import Optional
from db import MiniDatabase


# Failure-related statuses that trigger event logging
FAILURE_STATUSES = {"failed", "stuck", "awaiting_human", "failed_resolved"}


def _log_task_event(
    db: MiniDatabase,
    task_id: str,
    event_type: str,
    old_status: Optional[str],
    new_status: str,
    reason: Optional[str] = None,
    context: Optional[dict] = None,
) -> None:
    """Insert a task event record into the task_events table.

    Uses the existing database connection pattern from MiniDatabase.
    """
    event_data = {
        "old_status": old_status,
        "new_status": new_status,
    }
    if reason is not None:
        event_data["reason"] = reason
    if context is not None:
        event_data["context"] = context

    event_data_json = json.dumps(event_data, default=str)

    try:
        with db._get_connection() as conn:
            conn.execute(
                "INSERT INTO task_events (task_id, event_type, event_data) VALUES (?, ?, ?)",
                (task_id, event_type, event_data_json),
            )
            conn.commit()
    except Exception as e:
        # Event logging must never break the main transaction.
        print(f"[TASK EVENT LOG ERROR] Failed to log event for {task_id}: {e}")


def transition_task_status(
    db: MiniDatabase,
    task_id: str,
    new_status: str,
    reason: Optional[str] = None,
    context: Optional[dict] = None,
) -> None:
    """Transition a task to a new status, logging failure-related transitions.

    This is the canonical path for all task status updates.  It fetches the
    current status, performs the update, and then writes a task_events row
    whenever the new status is a failure-related one.
    """
    # Fetch current status using existing DB patterns
    old_status = None
    try:
        with db._get_connection() as conn:
            cursor = conn.execute(
                "SELECT status FROM tasks WHERE id = ?", (task_id,)
            )
            row = cursor.fetchone()
            if row:
                old_status = row["status"]
    except Exception as e:
        print(f"[TASK MANAGER] Could not fetch old status for {task_id}: {e}")

    # Perform the status update via the existing MiniDatabase method
    db.update_task_status(task_id, new_status)

    # Log if this is a failure-related transition
    if new_status in FAILURE_STATUSES:
        _log_task_event(
            db=db,
            task_id=task_id,
            event_type="failure",
            old_status=old_status,
            new_status=new_status,
            reason=reason,
            context=context,
        )


def _capture_failure(db, task_id, reason):
    """FAILURE_MEMORY_SPEC Part 1: append-only mechanical failure capture.
    Best-effort: NEVER raises. Appends one line to the goal's scratchpad."""
    try:
        with db._get_connection() as conn:
            row = conn.execute(
                "SELECT goal_id FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        goal_id = row["goal_id"] if row else None
        if not goal_id:
            return
        ts = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        summary = (reason or 'no reason given')[:300]
        line = f'[FAILURE {ts}] source=task_failed task={task_id} :: {summary}'
        pad = db.get_scratchpad(goal_id) or {}
        existing = pad.get('content', '') or ''
        projected = len(existing) + 1 + len(line)
        if projected > 8000:
            line = line[:max(0, 8000 - len(existing) - 1)]
            if not line:
                return
        db.append_scratchpad(goal_id, line)
    except Exception as e:
        print(f'[failure-capture] skipped: {e}')


def mark_task_failed(
    db: MiniDatabase,
    task_id: str,
    reason: Optional[str] = None,
    context: Optional[dict] = None,
) -> None:
    """Mark a task as failed and log the failure event."""
    transition_task_status(db, task_id, "failed", reason=reason, context=context)
    _capture_failure(db, task_id, reason)


def mark_task_stuck(
    db: MiniDatabase,
    task_id: str,
    reason: Optional[str] = None,
    context: Optional[dict] = None,
) -> None:
    """Mark a task as stuck and log the failure event."""
    transition_task_status(db, task_id, "stuck", reason=reason, context=context)


def mark_task_awaiting_human(
    db: MiniDatabase,
    task_id: str,
    reason: Optional[str] = None,
    context: Optional[dict] = None,
) -> None:
    """Mark a task as awaiting_human and log the failure event."""
    transition_task_status(db, task_id, "awaiting_human", reason=reason, context=context)


def mark_task_failed_resolved(
    db: MiniDatabase,
    task_id: str,
    reason: Optional[str] = None,
    context: Optional[dict] = None,
) -> None:
    """Mark a task as failed_resolved and log the failure event."""
    transition_task_status(db, task_id, "failed_resolved", reason=reason, context=context)


def resolve_tasks(
    db: MiniDatabase,
    task_ids: list[str],
    reason: str,
    active_root_id: Optional[str] = None,
) -> tuple[list[str], list[str]]:
    """Resolve multiple tasks to failed_resolved with event logging.

    Returns (resolved_ids, refused_ids).
    """
    resolved = []
    refused = []
    for task_id in task_ids:
        try:
            t = db.get_task(task_id)
            if t is None:
                refused.append(f"{task_id} (not found)")
                continue
            if t.get("status") in ("done", "failed_resolved"):
                refused.append(f"{task_id} (already terminal '{t.get('status')}')")
                continue
            if active_root_id and task_id == active_root_id:
                refused.append(f"{task_id} (is the active root)")
                continue
            if active_root_id and _root_of(db, task_id) != active_root_id:
                refused.append(f"{task_id} (outside the active project)")
                continue

            mark_task_failed_resolved(
                db,
                task_id,
                reason=reason,
                context={"resolver": "resolve_tasks", "batch": True},
            )
            db.update_task_result(task_id, result_summary=f"[RESOLVED] {reason}")
            resolved.append(task_id)
        except Exception as e:
            refused.append(f"{task_id} ({type(e).__name__}: {e})")
    return resolved, refused


def _root_of(db: MiniDatabase, task_id: str) -> Optional[str]:
    """Walk up the parent chain to find the root task id."""
    seen = set()
    current = task_id
    while True:
        if current in seen:
            return None
        seen.add(current)
        t = db.get_task(current)
        if t is None:
            return None
        parent = t.get("parent_id")
        if parent is None or parent == current:
            return current
        current = parent
