"""
Task cleanup script — Sub-stage 1a pre-migration pass.

Groups tasks by the first N words of their goal text (default 12),
surfaces clusters of near-duplicates, and optionally deletes all but
the most valuable member of each cluster. Skips any row that has children
(would orphan them).

Dry-run by default. Use --apply to actually delete.

Usage:
  python3 cleanup_tasks.py                              # dry-run, default thresholds
  python3 cleanup_tasks.py --min-cluster-size 5         # stricter
  python3 cleanup_tasks.py --first-n-words 8            # fuzzier match
  python3 cleanup_tasks.py --apply                      # actually delete

Deletion policy per cluster:
  - Strict Hierarchy: done > pending > failed_resolved > failed.
  - Among tied statuses, prefer the row with a non-empty result_summary.
  - If still tied, keep the NEWEST row (highest created_at).
  - Never delete a row that has children (would orphan them).
"""

from __future__ import annotations

import argparse
import os
import sys
import re
from collections import defaultdict
from typing import Iterable

sys.stdout.reconfigure(line_buffering=True)

from db import MiniDatabase


DB_PATH = os.environ.get("MINI_DB_PATH", "data/cognitive_run.db")


def _load_env_db_path() -> str:
    # Mirror run_goal_migration.py's tiny dotenv loader so cleanup works
    # standalone without needing a shell source.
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
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                os.environ.setdefault(key, val)
    return os.environ.get("MINI_DB_PATH", DB_PATH)


def _prefix(goal: str, n_words: int) -> str:
    """Strip punctuation and group by the first N words to prevent false positives."""
    clean_goal = re.sub(r'[^\w\s]', '', (goal or "").strip())
    words = clean_goal.split()[:n_words]
    return " ".join(words).lower()


def _pick_keeper(cluster: list[dict]) -> dict:
    """
    Sort tasks by a strict hierarchy to pick the best keeper:
    1. Status: done > pending > failed_resolved > failed
    2. Has result_summary (for done tasks)
    3. Newest created_at (most recent attempt)
    """
    status_rank = {
        "done": 4,
        "pending": 3,
        "failed_resolved": 2,
        "failed": 1
    }

    def rank_task(t):
        rank = status_rank.get(t.get("status"), 0)
        has_summary = 1 if (t.get("result_summary") or "").strip() else 0
        created = t.get("created_at") or ""
        return (rank, has_summary, created)

    # reverse=True sorts highest rank, highest summary, and newest timestamp first
    sorted_cluster = sorted(cluster, key=rank_task, reverse=True)
    return sorted_cluster[0]


def _status_counts(tasks: Iterable[dict]) -> dict:
    counts: dict[str, int] = defaultdict(int)
    for t in tasks:
        counts[t.get("status") or "(null)"] += 1
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description="Dedupe near-identical tasks")
    parser.add_argument("--apply", action="store_true",
                        help="Actually delete. Default is dry-run.")
    parser.add_argument("--min-cluster-size", type=int, default=3,
                        help="Only surface clusters with at least this many tasks.")
    parser.add_argument("--first-n-words", type=int, default=12,
                        help="Group by this many leading words (default 12).")
    parser.add_argument("--show-per-cluster", type=int, default=3,
                        help="Preview this many tasks per cluster in the report.")
    args = parser.parse_args()

    db_path = _load_env_db_path()
    print(f"DB: {db_path}  |  dry-run: {not args.apply}")
    db = MiniDatabase(db_path)

    with db._get_connection() as conn:
        cur = conn.execute(
            "SELECT id, goal, status, result_summary, created_at, parent_id "
            "FROM tasks"
        )
        tasks = [dict(r) for r in cur.fetchall()]

    # Build parent_id -> [children] index once, for orphan check.
    child_index: dict[str, list[str]] = defaultdict(list)
    for t in tasks:
        if t.get("parent_id"):
            child_index[t["parent_id"]].append(t["id"])

    clusters: dict[str, list[dict]] = defaultdict(list)
    for t in tasks:
        clusters[_prefix(t.get("goal") or "", args.first_n_words)].append(t)

    dup_clusters = {k: v for k, v in clusters.items() if len(v) >= args.min_cluster_size}

    print(f"\nTotal tasks:        {len(tasks)}")
    print(f"Duplicate clusters: {len(dup_clusters)} "
          f"(≥ {args.min_cluster_size} tasks, by first {args.first_n_words} words)")
    total_in_clusters = sum(len(v) for v in dup_clusters.values())
    print(f"Tasks in clusters:  {total_in_clusters}")
    print()

    to_delete_all: list[dict] = []
    skipped_has_children: list[dict] = []

    # Largest clusters first
    for prefix, cluster in sorted(dup_clusters.items(), key=lambda kv: -len(kv[1])):
        keeper = _pick_keeper(cluster)
        print(f"--- '{prefix}' ({len(cluster)} tasks) ---")
        print(f"  KEEP:   {keeper['id']} [{keeper.get('status') or '-'}]: "
              f"{(keeper.get('goal') or '')[:100]}")

        cluster_to_delete: list[dict] = []
        for t in cluster:
            if t["id"] == keeper["id"]:
                continue
            if child_index.get(t["id"]):
                skipped_has_children.append(t)
                continue
            cluster_to_delete.append(t)

        print(f"  DELETE: {len(cluster_to_delete)} rows "
              f"(status breakdown: {_status_counts(cluster_to_delete)})")
        for t in cluster_to_delete[: args.show_per_cluster]:
            print(f"    - {t['id']} [{t.get('status') or '-'}]: "
                  f"{(t.get('goal') or '')[:80]}")
        if len(cluster_to_delete) > args.show_per_cluster:
            print(f"    ... and {len(cluster_to_delete) - args.show_per_cluster} more")

        skipped_in_cluster = [t for t in cluster
                               if child_index.get(t["id"]) and t["id"] != keeper["id"]]
        if skipped_in_cluster:
            print(f"  SKIP (has children, would orphan): {len(skipped_in_cluster)}")

        to_delete_all.extend(cluster_to_delete)
        print()

    print("=" * 60)
    print(f"Would delete: {len(to_delete_all)} tasks")
    print(f"  By status:  {_status_counts(to_delete_all)}")
    print(f"Skipped (had children): {len(skipped_has_children)} tasks")

    if not args.apply:
        print("\n(dry-run — pass --apply to delete)")
        return

    if not to_delete_all:
        print("\nNothing to delete.")
        return

    ids_to_delete = [t["id"] for t in to_delete_all]
    
    with db._get_connection() as conn:
        # 1. Dynamically find all tables referencing tasks.id
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [r[0] for r in cur.fetchall() if r[0] != 'sqlite_sequence']
        
        dependent_tables = []
        for table in tables:
            cur.execute(f"PRAGMA foreign_key_list('{table}')")
            for fk in cur.fetchall():
                fk_dict = dict(fk)
                # If the foreign key points to the 'tasks' table
                if fk_dict.get("table") == "tasks":
                    dependent_tables.append({
                        "table": table,
                        "column": fk_dict.get("from")
                    })

        # 2. Chunk deletions to avoid SQLite bound-variable limits
        BATCH = 500
        for i in range(0, len(ids_to_delete), BATCH):
            batch = ids_to_delete[i : i + BATCH]
            placeholders = ",".join(["?"] * len(batch))
            
            # 3. Delete dependent records first to satisfy constraints
            for dep in dependent_tables:
                conn.execute(
                    f"DELETE FROM {dep['table']} WHERE {dep['column']} IN ({placeholders})", 
                    batch
                )
            
            # 4. Now safely delete the parent tasks
            conn.execute(f"DELETE FROM tasks WHERE id IN ({placeholders})", batch)
            
        conn.commit()
        
    print(f"\nDeleted {len(ids_to_delete)} tasks and their associated dependent records.")


if __name__ == "__main__":
    main()