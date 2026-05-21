#!/usr/bin/env python3
"""
Pre-boot baseline dump for the Stage 1 smoke-test.

One of five pre-boot observables (briefing-aligned, ahead of the §35.G
substrate-correctness watch list). Snapshots the durable record before
the first online run so day-3 / day-7 changes are visible against a
concrete "before" picture rather than a vague memory of what shipped.

The script is read-only: no DB writes. Run it before bringing the
pipeline online, then again on day 3 and day 7 to see what moved.

Output:
  - A JSON file at data/baseline.<unix_ts>.json (override with --out).
  - A short summary on stdout.

Usage:
  python3 dump_baseline.py                     # default DB, data/baseline.*
  python3 dump_baseline.py --db custom.db
  python3 dump_baseline.py --out report.json   # explicit output path
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

from db import MiniDatabase


def _scalar(conn, sql: str, params: tuple = ()) -> Any:
    cur = conn.execute(sql, params)
    row = cur.fetchone()
    return None if row is None else row[0]


def _rows(conn, sql: str, params: tuple = ()) -> list[dict]:
    cur = conn.execute(sql, params)
    return [dict(r) for r in cur.fetchall()]


def collect(db: MiniDatabase) -> dict:
    """Read-only snapshot of every shape we care about pre-boot."""
    snapshot: dict[str, Any] = {
        "schema_version": "baseline.v1",
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "db_path": os.path.abspath(db.db_path),
    }

    with db._get_connection() as conn:
        # ----- system state -----
        snapshot["main_loop_iteration"] = _scalar(
            conn,
            "SELECT CAST(value AS INTEGER) FROM system_state "
            "WHERE key = 'main_loop_iteration'",
        )
        snapshot["messages_fts_built"] = _scalar(
            conn,
            "SELECT value FROM system_state WHERE key = 'messages_fts_built'",
        )

        # ----- goals -----
        snapshot["goals_total"] = _scalar(conn, "SELECT COUNT(*) FROM goals")
        snapshot["goals_by_status"] = {
            r["status"]: r["n"] for r in _rows(
                conn, "SELECT status, COUNT(*) AS n FROM goals GROUP BY status"
            )
        }
        snapshot["goals_by_decomposition_status"] = {
            (r["decomposition_status"] or "(null)"): r["n"]
            for r in _rows(
                conn,
                "SELECT decomposition_status, COUNT(*) AS n FROM goals "
                "GROUP BY decomposition_status",
            )
        }
        # Roots = no inbound contributes_to. Leaves = no outbound contributes_to.
        snapshot["goals_no_inbound_contributes_to"] = _scalar(
            conn,
            "SELECT COUNT(*) FROM goals g WHERE NOT EXISTS ("
            "  SELECT 1 FROM goal_edges e "
            "  WHERE e.to_goal = g.id AND e.relation = 'contributes_to'"
            ")",
        )
        snapshot["goals_no_outbound_contributes_to"] = _scalar(
            conn,
            "SELECT COUNT(*) FROM goals g WHERE NOT EXISTS ("
            "  SELECT 1 FROM goal_edges e "
            "  WHERE e.from_goal = g.id AND e.relation = 'contributes_to'"
            ")",
        )
        snapshot["goals_with_cycle_provenance"] = _scalar(
            conn,
            "SELECT COUNT(*) FROM goals WHERE created_by_cycle_id IS NOT NULL",
        )
        # Top-priority active goals — gives a feel for what the
        # structural cycle will look at first when it picks goals.
        snapshot["top_active_goals"] = _rows(
            conn,
            "SELECT id, priority, decomposition_status, "
            "       substr(description, 1, 120) AS description_preview "
            "FROM goals WHERE status = 'active' "
            "ORDER BY priority DESC, created_at ASC LIMIT 15",
        )

        # ----- edges -----
        snapshot["edges_by_relation"] = {
            r["relation"]: r["n"] for r in _rows(
                conn,
                "SELECT relation, COUNT(*) AS n FROM goal_edges "
                "GROUP BY relation",
            )
        }
        snapshot["edges_total"] = _scalar(conn, "SELECT COUNT(*) FROM goal_edges")

        # ----- tasks -----
        snapshot["tasks_total"] = _scalar(conn, "SELECT COUNT(*) FROM tasks")
        snapshot["tasks_by_status"] = {
            r["status"]: r["n"] for r in _rows(
                conn,
                "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status",
            )
        }
        snapshot["tasks_with_goal_id_null"] = _scalar(
            conn, "SELECT COUNT(*) FROM tasks WHERE goal_id IS NULL"
        )
        # Tasks-per-goal histogram top 10: highlights the leaves
        # that are likely candidates for the construction-quality slice
        # to attend to first (the four 40+ task SWE-Bench leaves from §14).
        snapshot["tasks_per_goal_top10"] = _rows(
            conn,
            "SELECT g.id AS goal_id, "
            "       substr(g.description, 1, 80) AS goal_preview, "
            "       COUNT(t.id) AS n_tasks "
            "FROM goals g LEFT JOIN tasks t ON t.goal_id = g.id "
            "WHERE g.status = 'active' "
            "GROUP BY g.id ORDER BY n_tasks DESC LIMIT 10",
        )

        # ----- memory entries -----
        snapshot["memory_entries_total"] = _scalar(
            conn, "SELECT COUNT(*) FROM memory_entries"
        )
        snapshot["memory_entries_by_category"] = {
            r["category"]: r["n"] for r in _rows(
                conn,
                "SELECT category, COUNT(*) AS n FROM memory_entries "
                "GROUP BY category",
            )
        }
        snapshot["memory_entries_with_goal_id"] = _scalar(
            conn,
            "SELECT COUNT(*) FROM memory_entries WHERE goal_id IS NOT NULL",
        )
        snapshot["memory_entries_pinned"] = _scalar(
            conn, "SELECT COUNT(*) FROM memory_entries WHERE pinned = 1"
        )

        # ----- scratchpads -----
        snapshot["scratchpads_total"] = _scalar(
            conn, "SELECT COUNT(*) FROM scratchpads"
        )
        snapshot["scratchpads_nonempty"] = _scalar(
            conn,
            "SELECT COUNT(*) FROM scratchpads "
            "WHERE content IS NOT NULL AND content != ''",
        )
        snapshot["scratchpads_total_chars"] = _scalar(
            conn,
            "SELECT COALESCE(SUM(LENGTH(content)), 0) FROM scratchpads",
        )

        # ----- drift flags -----
        snapshot["drift_flags_by_type"] = {
            r["flag_type"]: r["n"] for r in _rows(
                conn,
                "SELECT flag_type, COUNT(*) AS n FROM goal_drift_flags "
                "GROUP BY flag_type",
            )
        }
        snapshot["drift_flags_total"] = _scalar(
            conn, "SELECT COUNT(*) FROM goal_drift_flags"
        )

        # ----- observability tables (should be empty pre-boot) -----
        snapshot["cycle_summary_rows"] = _scalar(
            conn, "SELECT COUNT(*) FROM cycle_summary"
        )
        snapshot["drift_flag_flux_rows"] = _scalar(
            conn, "SELECT COUNT(*) FROM drift_flag_flux"
        )

        # ----- messages chronicle -----
        snapshot["messages_total"] = _scalar(
            conn, "SELECT COUNT(*) FROM messages"
        )
        snapshot["messages_by_sender"] = {
            r["sender"]: r["n"] for r in _rows(
                conn,
                "SELECT sender, COUNT(*) AS n FROM messages GROUP BY sender",
            )
        }

    return snapshot


def print_summary(snapshot: dict) -> None:
    """Concise stdout summary; the JSON file has the full detail."""
    g = snapshot
    print(f"=== Leviathan baseline @ {g['captured_at']} ===")
    print(f"  DB: {g['db_path']}")
    print(f"  main_loop_iteration: {g['main_loop_iteration']}")
    print()
    print(f"Goals: {g['goals_total']} total")
    print(f"  by status: {g['goals_by_status']}")
    print(f"  by decomposition_status: {g['goals_by_decomposition_status']}")
    print(f"  roots (no inbound contributes_to): {g['goals_no_inbound_contributes_to']}")
    print(f"  leaves (no outbound contributes_to): {g['goals_no_outbound_contributes_to']}")
    print(f"  with cycle provenance: {g['goals_with_cycle_provenance']}")
    print()
    print(f"Edges: {g['edges_total']} total, by relation: {g['edges_by_relation']}")
    print()
    print(f"Tasks: {g['tasks_total']} total")
    print(f"  by status: {g['tasks_by_status']}")
    print(f"  goal_id NULL: {g['tasks_with_goal_id_null']}")
    print(f"  tasks-per-goal top 5:")
    for r in g["tasks_per_goal_top10"][:5]:
        print(f"    [{r['n_tasks']:3d}] {r['goal_id']}: {r['goal_preview']}")
    print()
    print(f"Memory entries: {g['memory_entries_total']} total")
    print(f"  with goal_id: {g['memory_entries_with_goal_id']}")
    print(f"  pinned: {g['memory_entries_pinned']}")
    print(f"  by category: {g['memory_entries_by_category']}")
    print()
    print(f"Scratchpads: {g['scratchpads_total']} total, "
          f"{g['scratchpads_nonempty']} non-empty, "
          f"{g['scratchpads_total_chars']} chars")
    print(f"Drift flags: {g['drift_flags_total']} total "
          f"({g['drift_flags_by_type']})")
    print(f"Messages: {g['messages_total']} total "
          f"({g['messages_by_sender']})")
    print()
    print(f"Observability tables (rows pre-boot):")
    print(f"  cycle_summary: {g['cycle_summary_rows']}")
    print(f"  drift_flag_flux: {g['drift_flag_flux_rows']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument(
        "--db", default="mini_agent.db",
        help="Path to the cognitive-pipeline SQLite DB.",
    )
    parser.add_argument(
        "--out", default=None,
        help="Output JSON file path (default: data/baseline.<unix_ts>.json).",
    )
    parser.add_argument(
        "--quiet", action="store_true",
        help="Suppress the stdout summary; only write the JSON file.",
    )
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"❌ DB not found: {args.db}", file=sys.stderr)
        return 1

    db = MiniDatabase(args.db)
    snapshot = collect(db)

    out_path = args.out
    if out_path is None:
        os.makedirs("data", exist_ok=True)
        out_path = os.path.join("data", f"baseline.{int(time.time())}.json")

    out_dir = os.path.dirname(out_path) or "."
    os.makedirs(out_dir, exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(snapshot, f, indent=2, default=str)

    if not args.quiet:
        print_summary(snapshot)
        print()
        print(f"✅ Baseline written to {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
