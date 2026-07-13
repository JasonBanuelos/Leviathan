#!/usr/bin/env python3
"""Targeted task retirement (deploy/hygiene tool).

Retires ONE task to status='failed_resolved' with a [RETIRED] reason in
result_summary — the same honest exit the stale-leaf gate's retire_task
action takes, for rows the running system can't reach (the structural
tools only exist inside their own cycles). First customer: task_c9aa7054,
an empty task shell a structural cycle already tried and failed to clean
up (see RELAUNCH_RUNBOOK.md Phase 1).

'failed_resolved' drops the task out of every incompleteness sensor, so
the reason string is mandatory (GROUNDING Law 4: every claim carries its
evidence) and lands in result_summary where post-mortems will find it.

Report-only by default. Nothing is modified without --apply.

Usage:
  python3 retire_task.py task_c9aa7054 --reason "empty task shell" # dry-run
  python3 retire_task.py task_c9aa7054 --reason "empty task shell" --apply
  python3 retire_task.py <task_id> --db data/cognitive_run.db --reason ... --apply
"""
import argparse
import sys

from db import MiniDatabase

TERMINAL_STATUSES = ("done", "failed_resolved")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("task_id", help="id of the task to retire")
    ap.add_argument("--db", default="data/cognitive_run.db",
                    help="path to the cognitive DB (default: data/cognitive_run.db)")
    ap.add_argument("--reason", required=True,
                    help="why this task is being retired — recorded in "
                         "result_summary; 'failed_resolved' silences every "
                         "incompleteness sensor, so the reason is not optional")
    ap.add_argument("--apply", action="store_true",
                    help="actually perform the write (dry-run without it)")
    args = ap.parse_args()

    db = MiniDatabase(args.db)

    t = db.get_task(args.task_id)
    if t is None:
        print(f"❌ no task with id {args.task_id}")
        return 1

    with db._get_connection() as conn:
        children = conn.execute(
            "SELECT id, status FROM tasks WHERE parent_id = ?",
            (args.task_id,),
        ).fetchall()
    open_children = [c for c in children if c["status"] not in TERMINAL_STATUSES]

    print(f"task {t['id']}: status={t['status']} parent={t.get('parent_id')} "
          f"goal_id={t.get('goal_id')}")
    print(f"  goal: {(t.get('goal') or '')[:160]!r}")
    print(f"  worker_prompt: {'set' if (t.get('worker_prompt') or '').strip() else 'EMPTY'}"
          f" | result_summary: {'set' if (t.get('result_summary') or '').strip() else 'EMPTY'}"
          f" | children: {len(children)} ({len(open_children)} open)")

    if t["status"] in TERMINAL_STATUSES:
        print(f"  (already '{t['status']}' — nothing to retire)")
        return 0
    if open_children:
        # Retiring a parent doesn't orphan rows, but it DOES strand open
        # children under a resolved parent — the §54 resurrection shape.
        # Retire (or finish) the children first.
        print(f"❌ refusing: {len(open_children)} open child task(s) would be "
              f"stranded under a retired parent — resolve them first: "
              f"{', '.join(c['id'] for c in open_children)}")
        return 1

    if not args.apply:
        print(f"DRY-RUN: would set status='failed_resolved' with "
              f"result_summary='[RETIRED] {args.reason}' "
              f"(re-run with --apply to write)")
        return 0

    # Same two writes the stale-leaf gate's retire_task action makes.
    db.update_task_status(t["id"], "failed_resolved")
    db.update_task_result(
        t["id"],
        result_summary=f"[RETIRED] {args.reason}",
    )
    print(f"✅ {t['id']} status='{t['status']}' -> 'failed_resolved' "
          f"([RETIRED] {args.reason})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
