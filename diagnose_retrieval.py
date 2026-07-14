#!/usr/bin/env python3
"""Retrieval global_fallback diagnosis (OPEN_ITEMS #4, read-only).

[RetrievalPath] has read 100% global_fallback on every observed run: the
tiered goal-lineage retrieval (context.py _auto_retrieve_memories step 3)
never finds a memory whose goal_id sits in the active root's goal
lineage. Two candidate causes, opposite fixes:

  (a) lineage-empty-of-data — memories simply don't carry goal_id, so
      tier 0 is empty no matter what the lineage is. Code-side evidence
      already points here: consolidation._store_entries (the main
      consolidation path) never passes goal_id to create_memory_entry;
      only scratchpad distillation (_distill_scratchpads) tags it. Fix =
      stamp goal_id at consolidation time from the batch's tasks, and/or
      backfill.
  (b) broken plumbing — memories ARE tagged but the lineage walk or the
      tier comparison never matches them (wrong edge direction, dangling
      goal_ids, out-of-lineage tagging). Fix = repair the walk/tags.

This script decides between them against the live DB. STRICTLY read-only:
it opens sqlite with URI mode=ro (writes would raise) and deliberately
avoids MiniDatabase, whose constructor runs schema migrations. Run it on
ARC from the live checkout:

  python3 diagnose_retrieval.py                       # default DB path
  python3 diagnose_retrieval.py --db data/cognitive_run.db
"""
import argparse
import sqlite3
import sys

LINEAGE_MAX_HOPS = 4  # mirrors db.get_goal_lineage


def connect_ro(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def goal_lineage(conn, goal_id: str) -> set:
    """Same walk as db.get_goal_lineage: outward (toward ancestors) via
    contributes_to/requires, depth-capped."""
    if not goal_id:
        return set()
    rows = conn.execute(
        """
        WITH RECURSIVE lineage(id, depth) AS (
            SELECT ?, 0
            UNION
            SELECT e.to_goal, l.depth + 1
            FROM goal_edges e JOIN lineage l ON e.from_goal = l.id
            WHERE e.relation IN ('contributes_to', 'requires')
              AND l.depth < ?
        )
        SELECT DISTINCT id FROM lineage
        """,
        (goal_id, LINEAGE_MAX_HOPS),
    ).fetchall()
    return {r["id"] for r in rows} | {goal_id}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="data/cognitive_run.db",
                    help="path to the cognitive DB (default: data/cognitive_run.db)")
    args = ap.parse_args()
    conn = connect_ro(args.db)

    # ------------------------------------------------------------------
    # 1. Does the memory layer carry goal provenance at all?
    # ------------------------------------------------------------------
    print("=== memory_entries goal_id census ===")
    total = conn.execute("SELECT COUNT(*) AS n FROM memory_entries").fetchone()["n"]
    by_status = conn.execute(
        "SELECT status, COUNT(*) AS n FROM memory_entries GROUP BY status"
    ).fetchall()
    status_text = ", ".join(f"{r['status']}={r['n']}" for r in by_status)
    print(f"total: {total} ({status_text})")
    active_total = conn.execute(
        "SELECT COUNT(*) AS n FROM memory_entries WHERE status = 'active'"
    ).fetchone()["n"]
    tagged = conn.execute(
        "SELECT COUNT(*) AS n FROM memory_entries "
        "WHERE status = 'active' AND goal_id IS NOT NULL"
    ).fetchone()["n"]
    if active_total:
        print(f"active: {active_total}; goal_id set on {tagged} "
              f"({tagged / active_total * 100:.1f}% of active)")
    else:
        print("active: 0")

    print("\nactive tagged memories by source_refs:")
    for r in conn.execute(
        "SELECT COALESCE(source_refs, '(null)') AS src, COUNT(*) AS n "
        "FROM memory_entries WHERE status = 'active' AND goal_id IS NOT NULL "
        "GROUP BY src ORDER BY n DESC LIMIT 10"
    ):
        print(f"  {r['src'][:60]}: {r['n']}")
    print("active UNtagged memories by source_refs:")
    for r in conn.execute(
        "SELECT COALESCE(source_refs, '(null)') AS src, COUNT(*) AS n "
        "FROM memory_entries WHERE status = 'active' AND goal_id IS NULL "
        "GROUP BY src ORDER BY n DESC LIMIT 10"
    ):
        print(f"  {r['src'][:60]}: {r['n']}")

    # Dangling tags: memory points at a goal that doesn't exist.
    dangling = conn.execute(
        "SELECT COUNT(*) AS n FROM memory_entries m "
        "WHERE m.goal_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM goals g WHERE g.id = m.goal_id)"
    ).fetchone()["n"]
    print(f"\ndangling goal_id tags (goal row missing): {dangling}")
    print("top tagged goals:")
    for r in conn.execute(
        "SELECT goal_id, COUNT(*) AS n FROM memory_entries "
        "WHERE status = 'active' AND goal_id IS NOT NULL "
        "GROUP BY goal_id ORDER BY n DESC LIMIT 10"
    ):
        print(f"  {r['goal_id']}: {r['n']}")

    # ------------------------------------------------------------------
    # 2. Per-root lineage simulation — the exact tier-0 pool a cycle sees.
    # ------------------------------------------------------------------
    print("\n=== root-task lineage simulation ===")
    roots = conn.execute(
        "SELECT id, goal_id, status, substr(goal, 1, 60) AS goal_text "
        "FROM tasks WHERE parent_id IS NULL "
        "ORDER BY (status IN ('active', 'pending')) DESC, updated_at DESC "
        "LIMIT 8"
    ).fetchall()
    any_tier0 = False
    for root in roots:
        gid = root["goal_id"]
        lineage = goal_lineage(conn, gid) if gid else set()
        if lineage:
            placeholders = ",".join("?" * len(lineage))
            in_lineage = conn.execute(
                f"SELECT COUNT(*) AS n FROM memory_entries "
                f"WHERE status = 'active' AND goal_id IN ({placeholders})",
                tuple(lineage),
            ).fetchone()["n"]
        else:
            in_lineage = 0
        if in_lineage:
            any_tier0 = True
        print(f"- root {root['id']} [{root['status']}] goal_id={gid}: "
              f"lineage_size={len(lineage)}, tier-0 pool={in_lineage} "
              f"active memories")
        print(f"    {root['goal_text']!r}")
        if gid and len(lineage) <= 1:
            print(f"    ⚠️  lineage is just the goal itself — no outbound "
                  f"contributes_to/requires edges from {gid}")

    # ------------------------------------------------------------------
    # 3. Verdict.
    # ------------------------------------------------------------------
    print("\n=== verdict ===")
    if tagged == 0:
        print(
            "LINEAGE-EMPTY-OF-DATA: zero active memories carry goal_id, so "
            "tier 0 is empty for every possible lineage — global_fallback "
            "is guaranteed before FTS even runs. This matches the code: "
            "consolidation._store_entries never passes goal_id (only "
            "scratchpad distillation tags memories, and pads only distill "
            "when a goal closes). Fix shape: stamp goal_id at consolidation "
            "time from the batch's task goal_ids, then consider a backfill "
            "for the existing corpus."
        )
    elif not any_tier0:
        print(
            "TAGGED BUT OUT OF LINEAGE: memories carry goal_id, but none "
            "fall inside any recent root's lineage. Check the top-tagged "
            "goals above against the roots' goal_ids: either the tags point "
            "at goals outside the active subtrees (backfill/stamping needed "
            "on the goals actually being worked), or roots carry no "
            "outbound edges (lineage_size=1 warnings above — DAG wiring "
            "gap, not a memory gap)."
        )
    else:
        print(
            "PLUMBING HAS DATA: at least one recent root has a non-empty "
            "tier-0 pool, so 100% global_fallback would have to come from "
            "FTS scoring (the tier-0 memories never match the search "
            "terms). Next dig: log the sub-query terms in "
            "context._auto_retrieve_memories against the tier-0 pool's "
            "content."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
