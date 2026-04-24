"""
Seed memory entries + task supersession for v2.3 manual upgrade.

Run once after cleanup_tasks.py and before run_goal_migration.py (or
after, either way). Inserts durable memory entries describing the
behavioral changes Jason made manually during the v2.3 work so the
system doesn't re-propose or re-tackle what's already done, and
optionally marks superseded tasks as done with a clear note.

Idempotent: memory entries have check_duplicates=True so re-running
is safe (weight bumps instead of duplicating).

Usage:
  python3 seed_v23_memories.py                # dry-run
  python3 seed_v23_memories.py --apply        # insert + supersede
"""

from __future__ import annotations

import argparse
import os
import sys
import re
from datetime import datetime, timezone

sys.stdout.reconfigure(line_buffering=True)

from db import MiniDatabase


DB_PATH = os.environ.get("MINI_DB_PATH", "data/cognitive_run.db")


def _load_env():
    if os.path.isfile(".env"):
        with open(".env") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:]
                if "=" not in line:
                    continue
                key, _, val = line.partition("=")
                os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


# Each entry: (content, category, tags, weight)
# High weight (2.0) so retrieval surfaces them early.
MEMORY_ENTRIES = [
    (
        "Goal DAG enforcement is now live. The tasks table has a goal_id column; "
        "tasks inherit goal_id from parent on creation, or fall back to "
        "goal_migration_default (the sentinel) if no parent and no explicit "
        "goal_id is provided. db.create_goal / db.add_goal_edge / "
        "db.update_task_goal / db.get_goal_lineage are the public API. "
        "add_goal_edge checks for cycles before inserting. "
        "Manual upgrade by Jason, 2026-04.",
        "fact",
        "goal-dag,architecture,v2.3,db-schema",
        2.0,
    ),
    (
        "Context retrieval is now tiered by goal lineage. "
        "context.py._auto_retrieve_memories computes get_goal_lineage(root_task.goal_id, "
        "max_hops=4) which walks contributes_to and requires edges outward (related "
        "edges are excluded). Memory entries whose goal_id is in the lineage are tier 0; "
        "null-goal entries are tier 1; unrelated-goal entries are tier 2. Ranking is "
        "(tier asc, score desc, weight desc). Manual upgrade by Jason, 2026-04.",
        "fact",
        "context,retrieval,goal-lineage,v2.3",
        2.0,
    ),
    (
        "handler._handle_set_goal now correctly links the current project to the new "
        "goal. Prior to the v2.3 manual upgrade, output.link_current_project=True with "
        "an active root task did not actually update the root's goal_id. The fix calls "
        "db.update_task_goal(active_root['id'], goal_id) inside a try/except so one "
        "failure doesn't crash the set_goal path. Manual fix by Jason, 2026-04.",
        "fact",
        "handler,set-goal,bugfix,v2.3",
        2.0,
    ),
    (
        "A goal DAG migration was performed to retroactively structure every existing "
        "task under a real goal. Three passes: design (create goals and edges), assign "
        "(place each sentinel task onto the DAG), review (merge duplicates, delete "
        "empty goals, sharpen descriptions). Run via run_goal_migration.py, one-off "
        "script. Phase 1 sentinel (goal_migration_default) should be empty or near-"
        "empty after the migration completes. Manual run by Jason, 2026-04.",
        "fact",
        "goal-dag,migration,v2.3",
        2.0,
    ),
]


# Task supersession: regex → (new_status, summary_note)
# Matched against task.goal (case-insensitive). Only status in ('pending',
# 'active', 'stuck', 'failed', 'awaiting_human') is touched.
SUPERSESSION_PATTERNS = [
    (
        re.compile(r"(fix|repair|resolve).*project.*goal.*link", re.I),
        "done",
        "Resolved by manual handler.py fix during v2.3 upgrade (Jason, 2026-04).",
    ),
    (
        re.compile(r"(add|implement|build).*(goal.dag|goal.graph)", re.I),
        "done",
        "Resolved: goal DAG enforcement shipped in v2.3 manual upgrade (Jason, 2026-04).",
    ),
    (
        re.compile(r"(enforce|require).*goal_id", re.I),
        "done",
        "Resolved: goal_id enforcement in db.create_task shipped in v2.3 (Jason, 2026-04).",
    ),
    (
        re.compile(r"backfill.*goal_id|goal_id.*backfill", re.I),
        "done",
        "Resolved: goal_id backfill ran during v2.3 DB migration (Jason, 2026-04).",
    ),
    (
        re.compile(r"(tier|scope|lineage).*retriev|retriev.*(tier|lineage|scope)", re.I),
        "done",
        "Resolved: context.py tiered retrieval by goal lineage shipped in v2.3 (Jason, 2026-04).",
    ),
]

TOUCHABLE_STATUSES = {"pending", "active", "stuck", "failed", "awaiting_human"}


def main():
    parser = argparse.ArgumentParser(description="Seed v2.3 memories and mark superseded tasks done")
    parser.add_argument("--apply", action="store_true", help="Actually write. Default is dry-run.")
    parser.add_argument("--skip-memories", action="store_true", help="Skip memory insertion.")
    parser.add_argument("--skip-supersede", action="store_true", help="Skip task supersession.")
    args = parser.parse_args()

    _load_env()
    db_path = os.environ.get("MINI_DB_PATH", DB_PATH)
    print(f"DB: {db_path}  |  dry-run: {not args.apply}")
    db = MiniDatabase(db_path)

    # --- Memory entries ---
    if not args.skip_memories:
        print(f"\n=== Seed memory entries ({len(MEMORY_ENTRIES)}) ===")
        ts = datetime.now(timezone.utc).isoformat()
        for content, category, tags, weight in MEMORY_ENTRIES:
            print(f"\n  [{category}/{tags}] weight={weight}")
            print(f"  {content[:200]}...")
            if not args.apply:
                continue
            result = db.create_memory_entry(
                content=content,
                category=category,
                tags=tags,
                source_refs="v2.3-manual-upgrade",
                source_timestamp=ts,
                weight=weight,
                check_duplicates=True,
            )
            if result.get("is_duplicate"):
                print(f"  -> already present as {result['existing_id']}, weight bumped")
            else:
                print(f"  -> inserted as {result['id']}")
    else:
        print("Skipping memory insertion.")

    # --- Task supersession ---
    if not args.skip_supersede:
        print(f"\n=== Mark superseded tasks done ===")
        with db._get_connection() as conn:
            cur = conn.execute(
                "SELECT id, goal, status FROM tasks "
                "WHERE status IN ({})".format(",".join(["?"] * len(TOUCHABLE_STATUSES))),
                tuple(TOUCHABLE_STATUSES),
            )
            candidates = [dict(r) for r in cur.fetchall()]

        matched: list[tuple[dict, str]] = []
        for task in candidates:
            goal = task.get("goal") or ""
            for pattern, new_status, note in SUPERSESSION_PATTERNS:
                if pattern.search(goal):
                    matched.append((task, note))
                    break

        print(f"  Candidate tasks: {len(candidates)}")
        print(f"  Matching patterns: {len(matched)}")
        for task, note in matched[:15]:
            print(f"    - {task['id']} [{task['status']}]: {(task['goal'] or '')[:100]}")
        if len(matched) > 15:
            print(f"    ... and {len(matched) - 15} more")

        if args.apply and matched:
            with db._get_connection() as conn:
                for task, note in matched:
                    conn.execute(
                        "UPDATE tasks SET status = 'done', result_summary = ?, "
                        "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (note, task["id"]),
                    )
                conn.commit()
            print(f"  -> marked {len(matched)} tasks done with supersession notes")
    else:
        print("Skipping task supersession.")

    if not args.apply:
        print("\n(dry-run — pass --apply to write)")


if __name__ == "__main__":
    main()
