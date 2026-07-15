"""Tests for goal_graph_audit.py (read-only graph audit + Mermaid viz).

Exercises the pure analysis + rendering against a synthetic graph:
  - a direction with two destinations wired up to it (one 2 hops away)
  - an orphan destination edged only to a non-direction (still an orphan)
  - a paused goal, a done goal (terminal, excluded from live checks)

Run: python3 test_goal_graph_audit.py
"""
import os
import sqlite3
import tempfile

from db import MiniDatabase
import goal_graph_audit as gga

_passed = 0
_failed = 0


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


def _goal(db, gid, kind=None, status="active"):
    _exec(db, "INSERT INTO goals (id, description, status, kind) VALUES (?,?,?,?)",
          (gid, f"describe {gid}", status, kind))


def _edge(db, frm, to, rel="contributes_to"):
    _exec(db, "INSERT INTO goal_edges (from_goal, to_goal, relation) VALUES (?,?,?)",
          (frm, to, rel))


# Build a synthetic graph
db, path = make_db()
_goal(db, "goal_dir", kind="direction")
_goal(db, "goal_dest1", kind="destination")            # direct child of dir
_goal(db, "goal_mid", kind="destination")              # child of dir
_goal(db, "goal_leaf", kind="destination")             # child of mid (2 hops)
_goal(db, "goal_orphan", kind="destination")           # no path to a direction
_goal(db, "goal_paused_orphan", kind=None, status="paused")  # untyped orphan
_goal(db, "goal_done", kind="destination", status="done")    # terminal
_edge(db, "goal_dest1", "goal_dir", "contributes_to")
_edge(db, "goal_mid", "goal_dir", "contributes_to")
_edge(db, "goal_leaf", "goal_mid", "contributes_to")   # 2 hops to dir
_edge(db, "goal_orphan", "goal_done", "contributes_to")  # edged, but not to a direction

conn = gga.connect_ro(path)
goals, edges = gga.load_graph(conn)
conn.close()
a = gga.analyze(goals, edges)

# ---------------------------------------------------------------------------
print("\n[1] Classification + reachability")
check("one direction found", a["directions"] == ["goal_dir"])
check("goal_leaf reaches the direction 2 hops up",
      "goal_leaf" not in a["orphans"])
check("directly-wired destinations are not orphans",
      "goal_dest1" not in a["orphans"] and "goal_mid" not in a["orphans"])

# ---------------------------------------------------------------------------
print("\n[2] Orphan detection")
check("goal_orphan flagged (edged only to a non-direction)",
      "goal_orphan" in a["orphans"])
check("paused untyped orphan flagged", "goal_paused_orphan" in a["orphans"])
check("done/terminal goal excluded from live orphan set",
      "goal_done" not in a["orphans"])
check("migration sentinel excluded from orphans",
      "goal_migration_default" not in a["orphans"])

# ---------------------------------------------------------------------------
print("\n[3] Per-direction descendant count")
kids = a["per_direction"]["goal_dir"]
check("direction has its 3 live descendants (dest1, mid, leaf)",
      set(kids) == {"goal_dest1", "goal_mid", "goal_leaf"})

# ---------------------------------------------------------------------------
print("\n[4] Edge census")
check("4 contributes_to edges counted",
      a["edge_census"].get("contributes_to") == 4)

# ---------------------------------------------------------------------------
print("\n[5] Mermaid render")
mmd_live = gga.build_mermaid(goals, edges, include_terminal=False)
check("starts with flowchart header", mmd_live.startswith("flowchart TD"))
check("direction node carries the direction class",
      "goal_dir[" in mmd_live and ":::direction" in mmd_live)
check("terminal goal excluded when include_terminal=False",
      "goal_done[" not in mmd_live)
check("contributes_to edge rendered", "-->|contributes_to|" in mmd_live)
mmd_all = gga.build_mermaid(goals, edges, include_terminal=True)
check("terminal goal included with --all", "goal_done[" in mmd_all)

os.unlink(path)

# ---------------------------------------------------------------------------
print(f"\n{'='*50}")
print(f"PASSED: {_passed}  FAILED: {_failed}")
if _failed:
    raise SystemExit(1)
print("All goal-graph audit tests passed.")
