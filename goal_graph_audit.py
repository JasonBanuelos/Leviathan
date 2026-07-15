#!/usr/bin/env python3
"""Goal-graph audit + Mermaid visualization (read-only).

Answers two questions the OPEN_ITEMS #4c / #20 / #8 thread keeps hitting:
which goals are NOT edged up to a direction they serve (so leaf work
doesn't inherit direction context and the served/not-served sensor can't
see them), and what does the goal DAG actually look like right now.

STRICTLY read-only — same discipline as diagnose_retrieval.py: opens
sqlite with URI mode=ro (writes raise) and deliberately avoids
MiniDatabase, whose constructor runs schema migrations. It never adds an
edge; it reports the ones missing and, with --apply-less honesty, prints
the ready-to-run `add_goal_edge` shapes for a human (or the #8
deliberation) to decide.

Run on ARC from the live checkout:

  python3 goal_graph_audit.py                     # report + write goal_graph.mmd
  python3 goal_graph_audit.py --db data/cognitive_run.db
  python3 goal_graph_audit.py --all               # include done/terminal goals in the diagram
  python3 goal_graph_audit.py --out /tmp/g.mmd    # diagram destination

View the .mmd: paste into https://mermaid.live, open in VS Code's Mermaid
preview, or drop it in a ```mermaid fenced block on GitHub.
"""
import argparse
import sqlite3
import sys

# Importing the module is migration-safe — schema migrations only fire in
# MiniDatabase.__init__, which we never call. We just want the constant.
try:
    from db import MIGRATION_DEFAULT_GOAL_ID
except Exception:
    MIGRATION_DEFAULT_GOAL_ID = "goal_migration_default"

# Only these relations are structural ancestry (mirrors get_goal_lineage;
# 'related' is thematic and was retired per §19).
ANCESTRY = ("contributes_to", "requires")
TERMINAL_STATUSES = ("done",)


def connect_ro(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_graph(conn):
    """Return (goals: {id: row-dict}, edges: [ {from,to,relation} ])."""
    goals = {}
    for r in conn.execute(
        "SELECT id, description, status, kind, priority, decomposition_status"
        " FROM goals"
    ):
        goals[r["id"]] = dict(r)
    edges = [dict(r) for r in conn.execute(
        "SELECT from_goal, to_goal, relation FROM goal_edges")]
    return goals, edges


def _ancestry_adjacency(edges):
    """child_id -> set(parent_id) over contributes_to/requires only."""
    adj = {}
    for e in edges:
        if e["relation"] in ANCESTRY:
            adj.setdefault(e["from_goal"], set()).add(e["to_goal"])
    return adj


def reaches_a_direction(start, goals, adj, max_hops=8):
    """True if `start` reaches any kind='direction' goal walking outward."""
    seen = {start}
    frontier = [(start, 0)]
    while frontier:
        node, depth = frontier.pop()
        if depth > 0 and goals.get(node, {}).get("kind") == "direction":
            return True
        if depth >= max_hops:
            continue
        for parent in adj.get(node, ()):  # noqa: E1133 (set is iterable)
            if parent not in seen:
                seen.add(parent)
                frontier.append((parent, depth + 1))
    return False


def descendants_of(direction_id, goals, adj):
    """Goals whose outward walk reaches direction_id (excludes itself)."""
    out = set()
    for gid in goals:
        if gid == direction_id:
            continue
        # walk gid's ancestry, see if direction_id is in it
        seen = {gid}
        stack = [gid]
        while stack:
            node = stack.pop()
            for parent in adj.get(node, ()):
                if parent == direction_id:
                    out.add(gid)
                    stack = []
                    break
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
    return out


def analyze(goals, edges):
    adj = _ancestry_adjacency(edges)
    directions = {g for g, r in goals.items() if r.get("kind") == "direction"}
    destinations = {g for g, r in goals.items() if r.get("kind") == "destination"}
    untyped = {g for g, r in goals.items() if not r.get("kind")}

    def _live(g):
        return (goals[g]["status"] in ("active", "paused")
                and g != MIGRATION_DEFAULT_GOAL_ID)

    # Orphans: live, non-direction goals with no ancestry path to a direction.
    # The migration sentinel is infrastructure, not a real goal — skip it.
    orphans = sorted(
        g for g in goals
        if _live(g) and g not in directions
        and not reaches_a_direction(g, goals, adj)
    )
    # Directions with no live descendants pointing at them.
    per_direction = {
        d: sorted(x for x in descendants_of(d, goals, adj) if _live(x))
        for d in sorted(directions)
    }
    edge_census = {}
    for e in edges:
        edge_census[e["relation"]] = edge_census.get(e["relation"], 0) + 1

    return {
        "n_goals": len(goals),
        "directions": sorted(directions),
        "destinations": sorted(destinations),
        "untyped": sorted(untyped),
        "orphans": orphans,
        "per_direction": per_direction,
        "edge_census": edge_census,
    }


def _san(text, n=38):
    """Mermaid-safe label: strip quotes/brackets/newlines, truncate."""
    s = (text or "").replace('"', "'").replace("\n", " ")
    for ch in "[]{}()<>|":
        s = s.replace(ch, "")
    s = " ".join(s.split())
    return s[:n] + ("…" if len(s) > n else "")


def build_mermaid(goals, edges, include_terminal=False):
    icon = {"direction": "🧭", "destination": "🎯", None: "❓"}
    lines = [
        "flowchart TD",
        "  classDef direction fill:#1f6feb22,stroke:#1f6feb,stroke-width:2px;",
        "  classDef destination fill:#2da44e22,stroke:#2da44e;",
        "  classDef untyped fill:#9a6dd722,stroke:#9a6dd7,stroke-dasharray:4;",
        "  classDef terminal fill:#8b949e22,stroke:#8b949e,color:#8b949e;",
    ]
    shown = {
        g for g, r in goals.items()
        if g != MIGRATION_DEFAULT_GOAL_ID
        and (include_terminal or r["status"] not in TERMINAL_STATUSES)
    }
    for g in sorted(shown):
        r = goals[g]
        kind = r.get("kind")
        tag = {"active": "", "paused": "⏸ ", "done": "✓ "}.get(r["status"], "")
        label = f'{icon.get(kind, "❓")} {tag}{_san(r["description"])}'
        cls = ("terminal" if r["status"] in TERMINAL_STATUSES
               else (kind or "untyped"))
        lines.append(f'  {g}["{label}"]:::{cls}')
    for e in edges:
        if e["from_goal"] in shown and e["to_goal"] in shown:
            arrow = "-->" if e["relation"] == "contributes_to" else "-.->"
            lines.append(
                f'  {e["from_goal"]} {arrow}|{e["relation"]}| {e["to_goal"]}')
    return "\n".join(lines) + "\n"


def print_report(a, goals):
    def _desc(g):
        return (goals[g]["description"] or "")[:60]
    print("=== goal-graph audit ===")
    print(f"goals: {a['n_goals']}  |  directions: {len(a['directions'])}  "
          f"destinations: {len(a['destinations'])}  untyped: {len(a['untyped'])}")
    print(f"edges: {a['edge_census'] or '{}'}")
    print()
    print("--- directions and their live descendants ---")
    for d in a["directions"]:
        kids = a["per_direction"][d]
        flag = "  ⚠️  NOTHING points at this direction" if not kids else ""
        print(f"  🧭 {d} ({len(kids)} live descendant"
              f"{'' if len(kids)==1 else 's'}){flag}")
        print(f"       {_desc(d)}")
    if not a["directions"]:
        print("  (no goals typed kind='direction' — run backfill_goal_kind.py)")
    print()
    print("--- orphaned live goals (no ancestry path to any direction) ---")
    if not a["orphans"]:
        print("  none — every live goal reaches a direction. 🎉")
    for g in a["orphans"]:
        st = goals[g]["status"]
        kind = goals[g].get("kind") or "untyped"
        print(f"  ❓ {g} [{st}/{kind}] — {_desc(g)}")
        if a["directions"]:
            print(f"       ↳ decide which direction it serves, then:")
            print(f"         (in a structural cycle) add_goal_edge "
                  f"{g} <direction> contributes_to")
    print()
    print("Orphans are not edged UP to a direction, so their leaf work does "
          "not\ninherit direction context and the served/not-served sensor "
          "can't see\nthem. The fix is a judged contributes_to edge per goal "
          "(OPEN_ITEMS #4c/#8);\nthis script only reports — it never writes.")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only goal-graph audit + viz")
    ap.add_argument("--db", default="data/cognitive_run.db")
    ap.add_argument("--out", default="goal_graph.mmd",
                    help="Mermaid diagram output path (default goal_graph.mmd)")
    ap.add_argument("--all", action="store_true",
                    help="include done/terminal goals in the diagram")
    ap.add_argument("--no-diagram", action="store_true",
                    help="report only, don't write the .mmd")
    args = ap.parse_args(argv)

    try:
        conn = connect_ro(args.db)
    except sqlite3.OperationalError as e:
        print(f"❌ cannot open {args.db} read-only: {e}", file=sys.stderr)
        return 1
    goals, edges = load_graph(conn)
    conn.close()

    a = analyze(goals, edges)
    print_report(a, goals)

    if not args.no_diagram:
        mmd = build_mermaid(goals, edges, include_terminal=args.all)
        with open(args.out, "w") as f:
            f.write(mmd)
        print(f"\n📈 wrote Mermaid diagram → {args.out} "
              f"({'all goals' if args.all else 'live goals only'}). "
              f"View at https://mermaid.live or in a ```mermaid block.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
