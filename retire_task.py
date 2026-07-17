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

A task with open descendants is refused by default (retiring the parent
would strand them under a resolved root — the §54 resurrection shape).
--include-children retires the whole open subtree with it, each child
carrying the shared reason plus its lineage.

An ALREADY-terminal root with open descendants (the job-627421
reactivation-capped shape: root left 'done' with an incomplete subtree)
is handled the same way: --include-children retires the open subtree,
while the root's own terminal status is left untouched — history is not
rewritten (F4 discipline). Until 2026-07-16 this shape silently no-oped
("already 'done' — nothing to retire", exit 0), which let a deploy step
report retirements that never happened.

Usage:
  python3 retire_task.py task_c9aa7054 --reason "empty task shell" # dry-run
  python3 retire_task.py task_c9aa7054 --reason "empty task shell" --apply
  python3 retire_task.py task_6ca4083a --reason "..." --include-children --apply
  python3 retire_task.py <task_id> --db data/cognitive_run.db --reason ... --apply
"""
import argparse
import sys

from db import MiniDatabase

TERMINAL_STATUSES = ("done", "failed_resolved")

# The exact incompleteness predicate the ⏹️ capped-root breadcrumb and the
# reactivation scan apply (db.get_active_root_task). The post-apply check
# below verifies against THIS set, not ours: the tool's success claim must
# mean the sensor goes quiet.
SENSOR_INCOMPLETE = ("pending", "active", "failed", "stuck")


def open_descendants(db: MiniDatabase, task_id: str) -> list[dict]:
    """All non-terminal descendants of task_id.

    Reads db.get_scoped_project_state — the SAME recursive query the
    incompleteness sensors read — rather than maintaining a parallel
    walk. A private BFS here once disagreed with the sensor on the live
    DB (2026-07-16: two 'pending' rows survived a retirement the tool
    reported clean, and the ⏹️ breadcrumb kept firing); sharing the
    sensor's query makes 'what the tool retires' and 'what pages the
    operator' the same set by construction.
    """
    return [r for r in db.get_scoped_project_state(task_id)
            if r["id"] != task_id and r["status"] not in TERMINAL_STATUSES]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("task_id", help="id of the task to retire")
    ap.add_argument("--db", default="data/cognitive_run.db",
                    help="path to the cognitive DB (default: data/cognitive_run.db)")
    ap.add_argument("--reason", required=True,
                    help="why this task is being retired — recorded in "
                         "result_summary; 'failed_resolved' silences every "
                         "incompleteness sensor, so the reason is not optional")
    ap.add_argument("--include-children", action="store_true",
                    help="also retire every OPEN descendant (default: refuse "
                         "when open children exist, so they aren't silently "
                         "stranded under a retired parent)")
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

    open_desc = open_descendants(db, t["id"])
    root_terminal = t["status"] in TERMINAL_STATUSES

    print(f"task {t['id']}: status={t['status']} parent={t.get('parent_id')} "
          f"goal_id={t.get('goal_id')}")
    print(f"  goal: {(t.get('goal') or '')[:160]!r}")
    print(f"  worker_prompt: {'set' if (t.get('worker_prompt') or '').strip() else 'EMPTY'}"
          f" | result_summary: {'set' if (t.get('result_summary') or '').strip() else 'EMPTY'}"
          f" | children: {len(children)} ({len(open_children)} open)"
          f" | open descendants (full subtree): {len(open_desc)}")

    if root_terminal and not open_desc:
        print(f"  (already '{t['status']}' with no open descendants — "
              f"nothing to retire)")
        return 0

    to_retire_first = []
    if args.include_children:
        to_retire_first = open_desc
        for d in to_retire_first:
            print(f"  ↳ open descendant {d['id']} [{d['status']}]: "
                  f"{(d.get('goal') or '')[:100]!r}")
    elif root_terminal:
        # The capped-root shape: the root is honestly terminal, but its
        # open subtree still trips every incompleteness sensor (the ⏹️
        # breadcrumb fires each iteration). Refusing loudly beats the old
        # silent "nothing to retire" exit 0 — the operator believed the
        # subtree was retired when nothing was written.
        print(f"❌ root is already '{t['status']}' but {len(open_desc)} open "
              f"descendant(s) remain stranded under it — re-run with "
              f"--include-children to retire them (the root's terminal "
              f"status is left untouched): "
              f"{', '.join(d['id'] for d in open_desc)}")
        return 1
    elif open_desc:
        # Retiring a parent doesn't orphan rows, but it DOES strand open
        # descendants under a resolved parent — the §54 resurrection shape.
        # Retire (or finish) them first, or pass --include-children to
        # take the whole open subtree honestly.
        print(f"❌ refusing: {len(open_desc)} open descendant task(s) would "
              f"be stranded under a retired parent — resolve them first or "
              f"re-run with --include-children: "
              f"{', '.join(d['id'] for d in open_desc)}")
        return 1

    if not args.apply:
        if root_terminal:
            print(f"DRY-RUN: root already '{t['status']}' (left as-is); "
                  f"would set {len(to_retire_first)} open descendant(s) to "
                  f"'failed_resolved' with result_summary="
                  f"'[RETIRED] {args.reason} (retired with parent {t['id']})' "
                  f"(re-run with --apply to write)")
        else:
            extra = (f" plus {len(to_retire_first)} open descendant(s) "
                     f"listed above" if to_retire_first else "")
            print(f"DRY-RUN: would set status='failed_resolved' with "
                  f"result_summary='[RETIRED] {args.reason}'{extra} "
                  f"(re-run with --apply to write)")
        return 0

    # Same two writes the stale-leaf gate's retire_task action makes.
    # Descendants go first (deepest state change last at the root), each
    # carrying its lineage so a post-mortem can tell subtree retirements
    # from individually-judged ones.
    for d in to_retire_first:
        db.update_task_status(d["id"], "failed_resolved")
        db.update_task_result(
            d["id"],
            result_summary=f"[RETIRED] {args.reason} "
                           f"(retired with parent {t['id']})",
        )
        print(f"✅ {d['id']} status='{d['status']}' -> 'failed_resolved' "
              f"(with parent {t['id']})")
    if root_terminal:
        print(f"ℹ️  root {t['id']} left '{t['status']}' — terminal history "
              f"is not rewritten; {len(to_retire_first)} open descendant(s) "
              f"retired out from under it")
    else:
        db.update_task_status(t["id"], "failed_resolved")
        db.update_task_result(
            t["id"],
            result_summary=f"[RETIRED] {args.reason}",
        )
        print(f"✅ {t['id']} status='{t['status']}' -> 'failed_resolved' "
              f"([RETIRED] {args.reason})")

    # Post-apply parity check: re-read the scoped state (the sensor's own
    # query) and confirm nothing incomplete remains. If rows survived —
    # a walk divergence, or something re-creating tasks mid-run — say so
    # and exit nonzero instead of reporting a success the ⏹️ breadcrumb
    # will contradict 90 seconds later.
    leftover = [r for r in db.get_scoped_project_state(t["id"])
                if r["id"] != t["id"] and r["status"] in SENSOR_INCOMPLETE]
    if leftover:
        print(f"❌ post-check FAILED: {len(leftover)} row(s) still "
              f"incomplete in the sensor's scope after retirement: "
              + ", ".join(f"{r['id']}[{r['status']}]" for r in leftover)
              + " — something re-created or shielded them; inspect before "
                "trusting this retirement.")
        return 1
    print(f"✅ post-check: scoped subtree clear — no incomplete rows remain "
          f"under {t['id']} (the ⏹️ breadcrumb predicate is now false).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
