#!/usr/bin/env python3
"""
Live-state inspection CLI for the cognitive pipeline.

The operator-facing complement to `dump_baseline.py`:

- `dump_baseline.py` is a snapshot tool. Run it at day 0, day 3, day 7;
  the JSON files diff to show what moved.
- `inspect_state.py` is a live-state tool. Run it any time to see
  what the system is doing right now, what's happened recently, how
  the DAG looks today, and whether any of the §38 deferred-gap signals
  are firing.

Read-only by construction. Every command issues SELECTs against
`mini_agent.db`; nothing here mutates state. Safe to run with the
pipeline online or offline.

Module name avoids shadowing Python's stdlib `inspect`; invoke as
`python3 inspect_state.py <subcommand>` so we never import the wrong
thing in any caller.

Subcommands:
  status         Pipeline alive-ness + current activity
  dag [GOAL]     Goal-DAG tree rendering; optional focus on one goal
  cycles         Recent cycle_summary rows (with filters)
  gaps           §38 deferred-gap registry signal queries

Usage:
  python3 inspect_state.py status
  python3 inspect_state.py dag
  python3 inspect_state.py dag --goal goal_argmax_jason_r
  python3 inspect_state.py cycles --n 30
  python3 inspect_state.py cycles --goal goal_xyz --type structural
  python3 inspect_state.py gaps

Common flags:
  --db PATH      Database path (default: mini_agent.db, or $MINI_DB_PATH)
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from typing import Any, Optional


# ---------------------------------------------------------------------
# Connection helpers — read-only by construction; no MiniDatabase
# instantiation because we never want to trigger migrations or schema
# initialization from the operator tool.
# ---------------------------------------------------------------------

def _connect(db_path: str) -> sqlite3.Connection:
    if not os.path.exists(db_path):
        sys.stderr.write(f"❌ DB not found: {db_path}\n")
        sys.exit(1)
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _all(conn, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _one(conn, sql: str, params: tuple = ()) -> Optional[dict]:
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row else None


def _scalar(conn, sql: str, params: tuple = ()) -> Any:
    row = conn.execute(sql, params).fetchone()
    return None if row is None else row[0]


# ---------------------------------------------------------------------
# Pretty printing
# ---------------------------------------------------------------------

def _truncate(s: Optional[str], width: int) -> str:
    if s is None:
        return ""
    s = str(s).replace("\n", " ").replace("\r", " ")
    if len(s) <= width:
        return s
    return s[: width - 1] + "…"


def _human_age(ts_str: Optional[str]) -> str:
    """Convert a 'YYYY-MM-DD HH:MM:SS' UTC string to a human age delta.

    SQLite TIMESTAMP DEFAULT CURRENT_TIMESTAMP yields UTC; we read the
    current time as UTC too. Returns 'just now', '3m ago', '2h ago',
    '5d ago' etc. Returns '(never)' when ts_str is None or unparseable.
    """
    if not ts_str:
        return "(never)"
    try:
        from datetime import datetime, timezone
        # SQLite emits 'YYYY-MM-DD HH:MM:SS' for CURRENT_TIMESTAMP.
        dt = datetime.strptime(ts_str.split(".")[0], "%Y-%m-%d %H:%M:%S")
        dt = dt.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        secs = (now - dt).total_seconds()
    except Exception:
        return f"({ts_str})"
    if secs < 0:
        return "(future?)"
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)}m ago"
    if secs < 86400:
        return f"{int(secs // 3600)}h ago"
    return f"{int(secs // 86400)}d ago"


def _table(rows: list[dict], cols: list[tuple[str, str, int]]) -> None:
    """Print rows in a simple fixed-width table.

    cols: list of (header, key, width). 'key' is the dict key; if not
    present the cell is empty.
    """
    headers = " ".join(h.ljust(w) for h, _, w in cols)
    rule = " ".join("-" * w for _, _, w in cols)
    print(headers)
    print(rule)
    for r in rows:
        cells = []
        for _h, k, w in cols:
            v = r.get(k)
            if isinstance(v, float):
                cells.append(f"{v:.1f}".ljust(w))
            elif v is None:
                cells.append("".ljust(w))
            else:
                cells.append(_truncate(str(v), w).ljust(w))
        print(" ".join(cells))


# ---------------------------------------------------------------------
# `status` subcommand
# ---------------------------------------------------------------------

def cmd_status(conn: sqlite3.Connection, _args) -> int:
    print("=== Pipeline status ===")

    # Heartbeat freshness — watchdog reads this.
    hb = _one(conn,
              "SELECT last_beat, metadata FROM system_heartbeats "
              "WHERE component = 'cognitive_pipeline' "
              "ORDER BY last_beat DESC LIMIT 1")
    if hb:
        print(f"  cognitive_pipeline heartbeat: {_human_age(hb['last_beat'])} "
              f"({hb['last_beat']})")
        if hb.get("metadata"):
            print(f"    metadata: {_truncate(hb['metadata'], 100)}")
    else:
        print("  cognitive_pipeline heartbeat: (none recorded)")

    # Persistent main_loop_iteration counter.
    cur_iter = _scalar(conn,
                       "SELECT CAST(value AS INTEGER) FROM system_state "
                       "WHERE key = 'main_loop_iteration'")
    print(f"  main_loop_iteration: {cur_iter}")

    # Active root task — what the pipeline is currently working on.
    active = _one(conn,
                  "SELECT id, goal, status, goal_id, updated_at "
                  "FROM tasks "
                  "WHERE parent_id IS NULL AND status = 'active' "
                  "ORDER BY updated_at DESC LIMIT 1")
    if active:
        print(f"  active root task: {active['id']} "
              f"({_human_age(active['updated_at'])})")
        print(f"    goal: {_truncate(active['goal'], 100)}")
        print(f"    goal_id: {active['goal_id']}")
    else:
        print("  active root task: (none)")

    # Unread Jason messages.
    unread = _scalar(conn,
                     "SELECT COUNT(*) FROM messages "
                     "WHERE sender = 'jason' AND read = 0")
    print(f"  unread Jason messages: {unread}")

    # In-flight structural claim.
    claim = _one(conn,
                 "SELECT id, description, claimed_by, claim_heartbeat "
                 "FROM goals "
                 "WHERE decomposition_status = 'in_progress' "
                 "ORDER BY claim_heartbeat DESC LIMIT 1")
    if claim:
        print(f"  structural cycle in flight:")
        print(f"    goal: {claim['id']} — {_truncate(claim['description'], 80)}")
        print(f"    claimed_by: {claim['claimed_by']}")
        print(f"    heartbeat: {_human_age(claim['claim_heartbeat'])} "
              f"({claim['claim_heartbeat']})")
    else:
        print("  structural cycle in flight: (none)")

    # Most recent cycle_summary row.
    last_cycle = _one(conn,
                      "SELECT * FROM cycle_summary "
                      "ORDER BY started_at DESC LIMIT 1")
    if last_cycle:
        print(f"\n  most recent cycle ({_human_age(last_cycle['started_at'])}):")
        print(f"    type={last_cycle['cycle_type']} "
              f"iter={last_cycle['iteration']} "
              f"steps={last_cycle['steps_used']} "
              f"pct_cap={last_cycle['max_pct_80k']} "
              f"cap={last_cycle.get('soft_cap_tokens') or 80000} "
              f"walls={last_cycle['wall_seconds']}")
        if last_cycle.get("goal_id"):
            print(f"    goal_id={last_cycle['goal_id']} "
                  f"terminal={last_cycle['terminal_status']}")
        if last_cycle.get("spawn_scouts_count"):
            print(f"    scouts={last_cycle['spawn_scouts_count']} "
                  f"avg_confidence={last_cycle['scout_avg_confidence']}")
        if last_cycle.get("error"):
            print(f"    error: {_truncate(last_cycle['error'], 100)}")
    else:
        print("\n  no cycles recorded yet (pre-boot, or post-boot before "
              "first dispatch)")

    # Drift-flag summary.
    flag_total = _scalar(conn, "SELECT COUNT(*) FROM goal_drift_flags")
    flag_recent = _one(conn,
                       "SELECT iteration, emitted, cleared, re_emitted, at "
                       "FROM drift_flag_flux "
                       "ORDER BY id DESC LIMIT 1")
    print(f"\n  drift flags currently set: {flag_total}")
    if flag_recent:
        print(f"  last drift-flux pass: iter={flag_recent['iteration']} "
              f"+{flag_recent['emitted']} -{flag_recent['cleared']} "
              f"↻{flag_recent['re_emitted']} ({_human_age(flag_recent['at'])})")

    return 0


# ---------------------------------------------------------------------
# `dag` subcommand
# ---------------------------------------------------------------------

def _dfs_render(
    goals_by_id: dict[str, dict],
    children: dict[str, list[str]],
    flags_by_goal: dict[str, list[str]],
    focus_id: Optional[str],
    root_id: str,
    depth: int,
    seen: set[str],
    out: list[str],
    ancestors: tuple[str, ...] = (),
) -> None:
    if root_id in ancestors:
        out.append("  " * depth + f"[cycle: {root_id}]")
        return
    g = goals_by_id.get(root_id)
    if not g:
        return
    marker = "→" if root_id == focus_id else " "
    indent = "  " * depth
    flags = flags_by_goal.get(root_id, [])
    flag_str = f" 🚩{','.join(flags)}" if flags else ""
    dec = g.get("decomposition_status")
    dec_str = f" [{dec}]" if dec else ""
    status_str = f" [{g['status']}]" if g.get("status") and g["status"] != "active" else ""
    desc = _truncate(g["description"], 90)
    is_stub = root_id in seen
    if is_stub:
        out.append(
            f"{indent}{marker} {root_id} [see above]{flag_str}"
        )
        return
    seen.add(root_id)
    out.append(
        f"{indent}{marker} {root_id}{dec_str}{status_str}{flag_str} "
        f"(pri={g.get('priority', 0)}): {desc}"
    )
    for c in children.get(root_id, []):
        _dfs_render(goals_by_id, children, flags_by_goal,
                    focus_id, c, depth + 1, seen, out,
                    ancestors + (root_id,))


def _render_dag(conn: sqlite3.Connection, focus_id: Optional[str]) -> list[str]:
    goals = _all(conn, "SELECT * FROM goals")
    edges = _all(conn,
                 "SELECT from_goal, to_goal, relation FROM goal_edges "
                 "WHERE relation = 'contributes_to'")
    flags = _all(conn,
                 "SELECT goal_id, flag_type FROM goal_drift_flags")

    goals_by_id = {g["id"]: g for g in goals}

    # `contributes_to` semantically points child → parent ("child
    # contributes_to parent"); for tree rendering we want parent → children.
    children: dict[str, list[str]] = {}
    parents: dict[str, list[str]] = {}
    for e in edges:
        children.setdefault(e["to_goal"], []).append(e["from_goal"])
        parents.setdefault(e["from_goal"], []).append(e["to_goal"])

    # Order children deterministically by priority DESC then id.
    for k, lst in children.items():
        lst.sort(key=lambda gid: (-(goals_by_id.get(gid, {}).get("priority") or 0),
                                  gid))

    flags_by_goal: dict[str, list[str]] = {}
    for f in flags:
        flags_by_goal.setdefault(f["goal_id"], []).append(f["flag_type"])

    # Roots = goals with no inbound contributes_to.
    roots = [
        gid for gid in goals_by_id
        if not parents.get(gid)
    ]
    roots.sort(key=lambda gid: (-(goals_by_id[gid].get("priority") or 0), gid))

    out: list[str] = []
    seen: set[str] = set()
    for root in roots:
        _dfs_render(goals_by_id, children, flags_by_goal,
                    focus_id, root, 0, seen, out)

    # Trailing: any goal not reached via the forest (e.g. only reachable
    # via 'requires' or 'related').
    unreached = [gid for gid in goals_by_id if gid not in seen]
    if unreached:
        out.append("")
        out.append("(disconnected from contributes_to forest:)")
        for gid in unreached:
            g = goals_by_id[gid]
            flags = flags_by_goal.get(gid, [])
            flag_str = f" 🚩{','.join(flags)}" if flags else ""
            out.append(f"  {gid}{flag_str}: {_truncate(g['description'], 90)}")

    return out


def cmd_dag(conn: sqlite3.Connection, args) -> int:
    if args.goal is None:
        print("=== Goal DAG (forest by contributes_to) ===")
        for line in _render_dag(conn, focus_id=None):
            print(line)
        return 0

    # Focused view: render the full DAG with the goal marked, then
    # dump the goal's scratchpad and recent cycles below.
    goal = _one(conn, "SELECT * FROM goals WHERE id = ?", (args.goal,))
    if not goal:
        sys.stderr.write(f"❌ goal not found: {args.goal}\n")
        return 1

    print(f"=== Focus: {goal['id']} ===")
    print(f"  description: {goal['description']}")
    print(f"  status: {goal['status']}  priority: {goal['priority']}  "
          f"decomposition_status: {goal['decomposition_status']}")
    if goal.get("created_by_cycle_id"):
        print(f"  created_by_cycle_id: {goal['created_by_cycle_id']}")
    if goal.get("iteration_at_creation") is not None:
        print(f"  iteration_at_creation: {goal['iteration_at_creation']}")
    if goal.get("claim_heartbeat"):
        print(f"  claim_heartbeat: {_human_age(goal['claim_heartbeat'])}")

    # Scratchpad
    pad = _one(conn, "SELECT * FROM scratchpads WHERE goal_id = ?",
               (args.goal,))
    print()
    print("--- Scratchpad ---")
    if pad and pad.get("content"):
        print(f"  ({len(pad['content'])} chars, updated "
              f"{_human_age(pad['updated_at'])})")
        print()
        for line in (pad["content"] or "").splitlines():
            print(f"  {line}")
    else:
        print("  (empty)")

    # Recent cycles on this goal
    cycles = _all(conn,
                  "SELECT * FROM cycle_summary WHERE goal_id = ? "
                  "ORDER BY started_at DESC LIMIT 10",
                  (args.goal,))
    print()
    print(f"--- Recent cycles on this goal ({len(cycles)}) ---")
    if cycles:
        _table(cycles, [
            ("iter", "iteration", 6),
            ("type", "cycle_type", 16),
            ("steps", "steps_used", 6),
            ("pct_cap", "max_pct_80k", 7),
            ("scouts", "spawn_scouts_count", 7),
            ("Δpad", "scratchpad_delta_chars", 7),
            ("terminal", "terminal_status", 11),
            ("age", "started_at", 12),
        ])
    else:
        print("  (none)")

    # Drift flags currently set on this goal
    flags = _all(conn,
                 "SELECT flag_type, reason, first_flagged_at, last_seen_at "
                 "FROM goal_drift_flags WHERE goal_id = ?",
                 (args.goal,))
    print()
    print(f"--- Drift flags ({len(flags)}) ---")
    for f in flags:
        print(f"  🚩 {f['flag_type']} (first {_human_age(f['first_flagged_at'])}, "
              f"last {_human_age(f['last_seen_at'])})")
        print(f"     {_truncate(f['reason'], 110)}")

    # Linked memory entries
    mems = _all(conn,
                "SELECT id, category, content FROM memory_entries "
                "WHERE goal_id = ? ORDER BY weight DESC LIMIT 8",
                (args.goal,))
    print()
    print(f"--- Linked memory entries ({len(mems)}) ---")
    for m in mems:
        print(f"  [{m['category']}] {m['id']}: {_truncate(m['content'], 110)}")

    # DAG context
    print()
    print("--- DAG (focused) ---")
    for line in _render_dag(conn, focus_id=args.goal):
        print(line)

    return 0


# ---------------------------------------------------------------------
# `cycles` subcommand
# ---------------------------------------------------------------------

def cmd_cycles(conn: sqlite3.Connection, args) -> int:
    where: list[str] = []
    params: list[Any] = []
    if args.goal:
        where.append("goal_id = ?")
        params.append(args.goal)
    if args.type:
        where.append("cycle_type = ?")
        params.append(args.type)

    where_clause = (" WHERE " + " AND ".join(where)) if where else ""
    sql = (
        f"SELECT iteration, cycle_type, goal_id, cycle_id, "
        f"       steps_used, max_pct_80k, spawn_scouts_count, "
        f"       scratchpad_delta_chars, terminal_status, mode, "
        f"       wall_seconds, error, started_at "
        f"FROM cycle_summary{where_clause} "
        f"ORDER BY started_at DESC LIMIT ?"
    )
    params.append(args.n)

    rows = _all(conn, sql, tuple(params))
    print(f"=== Recent cycles ({len(rows)}) ===")
    if not rows:
        return 0

    # Two-pass print so wide rows don't smear the header.
    _table(rows, [
        ("iter", "iteration", 6),
        ("type", "cycle_type", 16),
        ("steps", "steps_used", 6),
        ("pct_cap", "max_pct_80k", 7),
        ("scouts", "spawn_scouts_count", 7),
        ("Δpad", "scratchpad_delta_chars", 7),
        ("walls", "wall_seconds", 7),
        ("terminal", "terminal_status", 11),
        ("mode", "mode", 14),
        ("started_at", "started_at", 20),
    ])
    # Goal column gets its own pass — IDs are wider than the table.
    print()
    print("Goal / cycle ids and any errors:")
    for r in rows:
        line = f"  iter={r['iteration']} goal={r.get('goal_id') or '-'} "
        if r.get("cycle_id"):
            line += f"cycle_id={r['cycle_id']}"
        print(line)
        if r.get("error"):
            print(f"    error: {_truncate(r['error'], 120)}")

    return 0


# ---------------------------------------------------------------------
# `gaps` subcommand — §38 deferred-gap registry signal queries
# ---------------------------------------------------------------------

def cmd_gaps(conn: sqlite3.Connection, _args) -> int:
    """Run the §38.2 and §38.3 signal queries; format the results.

    Each block prints the query result and a one-line interpretation
    of whether the signal is firing. Thresholds match the briefing
    text; tune at the briefing level, not here.
    """
    print("=== §38 deferred-gap registry signals ===")

    # --- §38.2 (recognize-act gap) ---
    print()
    print("--- §38.2 recognize-act gap ---")
    print()
    print("Query 1: structural cycles terminating 'needed' with no "
          "scratchpad progress (\"punts without forward movement\")")
    punts = _all(conn,
                 "SELECT goal_id, COUNT(*) AS punts FROM cycle_summary "
                 "WHERE cycle_type = 'structural' "
                 "  AND terminal_status = 'needed' "
                 "  AND (scratchpad_delta_chars IS NULL "
                 "       OR scratchpad_delta_chars = 0) "
                 "GROUP BY goal_id HAVING punts >= 2 "
                 "ORDER BY punts DESC")
    if punts:
        _table(punts, [("goal_id", "goal_id", 32), ("punts", "punts", 6)])
        print(f"  ⚠️  {len(punts)} goal(s) show the punt-without-progress "
              "pattern. Threshold for revisiting is >20% of structural "
              "cycles or any single goal cycling 3+ times.")
    else:
        print("  ✅ no goals showing the punt-without-progress pattern.")

    print()
    print("Query 2: goals that took 3+ structural cycles before resolving")
    repeats = _all(conn,
                   "SELECT goal_id, COUNT(*) AS cycles, "
                   "       MAX(terminal_status) AS last_status "
                   "FROM cycle_summary WHERE cycle_type = 'structural' "
                   "  AND goal_id IS NOT NULL "
                   "GROUP BY goal_id HAVING cycles >= 3 "
                   "ORDER BY cycles DESC")
    if repeats:
        _table(repeats, [
            ("goal_id", "goal_id", 32),
            ("cycles", "cycles", 8),
            ("last_status", "last_status", 12),
        ])
        print(f"  ⚠️  {len(repeats)} goal(s) cycled 3+ times. If "
              "last_status='needed', the slow loop is producing the "
              "diagnostic pattern §38.2 names.")
    else:
        print("  ✅ no goal has cycled 3+ times in structural mode.")

    # --- §38.3 (diffuse-mode gap) ---
    print()
    print("--- §38.3 diffuse-mode gap ---")
    print()
    print("Query 1: structural-cycle rate per day "
          "(burn-through-then-idle detector)")
    rates = _all(conn,
                 "SELECT date(started_at) AS day, "
                 "       COUNT(*) AS structural_cycles "
                 "FROM cycle_summary WHERE cycle_type = 'structural' "
                 "GROUP BY day ORDER BY day")
    if rates:
        _table(rates, [
            ("day", "day", 14),
            ("structural_cycles", "structural_cycles", 18),
        ])
        print("  Read the trend: a high count early followed by zeros "
              "is the burn-through-then-idle pattern §38.3 names.")
    else:
        print("  (no structural cycles dispatched yet)")

    print()
    print("Query 2: cycles with high steps_used but low scratchpad_delta "
          "(\"deliberation without retention\")")
    thoughty = _all(conn,
                    "SELECT goal_id, iteration, steps_used, "
                    "       scratchpad_delta_chars, started_at "
                    "FROM cycle_summary "
                    "WHERE cycle_type = 'structural' "
                    "  AND steps_used >= 10 "
                    "  AND ABS(COALESCE(scratchpad_delta_chars, 0)) < 100 "
                    "ORDER BY started_at DESC LIMIT 20")
    if thoughty:
        _table(thoughty, [
            ("goal_id", "goal_id", 28),
            ("iter", "iteration", 6),
            ("steps", "steps_used", 6),
            ("Δpad", "scratchpad_delta_chars", 6),
            ("started_at", "started_at", 20),
        ])
        print(f"  ⚠️  {len(thoughty)} cycle(s) deliberated heavily without "
              "materially editing the pad. May indicate diffuse-mode work "
              "happening without retention.")
    else:
        print("  ✅ no cycles match the deliberation-without-retention "
              "pattern.")

    # --- Bonus: drift-flag re-emission counts — the recognize-but-don't-
    # repair pattern from §37's drift_flag_flux table.
    print()
    print("--- Drift-flag re-emission (the recognize-but-don't-repair "
          "signal from §37) ---")
    re_emitted_total = _scalar(conn,
                               "SELECT SUM(re_emitted) FROM drift_flag_flux")
    re_emitted_recent = _all(conn,
                             "SELECT iteration, emitted, cleared, "
                             "       re_emitted, at FROM drift_flag_flux "
                             "WHERE re_emitted > 0 ORDER BY id DESC LIMIT 10")
    print(f"  total re_emitted across all consolidation passes: "
          f"{re_emitted_total or 0}")
    if re_emitted_recent:
        print("  recent passes where flags re-fired:")
        _table(re_emitted_recent, [
            ("iter", "iteration", 6),
            ("emit", "emitted", 5),
            ("clear", "cleared", 6),
            ("re_emit", "re_emitted", 8),
            ("at", "at", 20),
        ])
        print("  Climbing re_emitted across iterations is the signal that "
              "the construction-quality slice is recognizing failures it "
              "can't repair (deferred 1g maintenance ops).")
    else:
        print("  ✅ no re-emission events recorded yet.")

    return 0


# ---------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--db", default=None,
        help="Path to the SQLite DB (default: $MINI_DB_PATH or mini_agent.db).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="Pipeline alive-ness + current activity")
    p_status.set_defaults(func=cmd_status)

    p_dag = sub.add_parser("dag", help="Goal DAG tree rendering (with optional focus)")
    p_dag.add_argument("--goal", default=None,
                       help="Focus on one goal: shows scratchpad, recent "
                            "cycles, drift flags, linked memory, and the "
                            "DAG with the goal marked.")
    p_dag.set_defaults(func=cmd_dag)

    p_cycles = sub.add_parser("cycles", help="Recent cycle_summary rows")
    p_cycles.add_argument("--n", type=int, default=20,
                          help="How many rows (default 20).")
    p_cycles.add_argument("--goal", default=None,
                          help="Filter to one goal_id.")
    p_cycles.add_argument("--type", default=None,
                          choices=["structural", "decomposition",
                                   "message_fallback", "assessment"],
                          help="Filter to one cycle_type.")
    p_cycles.set_defaults(func=cmd_cycles)

    p_gaps = sub.add_parser("gaps",
                            help="§38 deferred-gap registry signal queries")
    p_gaps.set_defaults(func=cmd_gaps)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    db_path = args.db or os.environ.get("MINI_DB_PATH") or "mini_agent.db"

    conn = _connect(db_path)
    try:
        return args.func(conn, args)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
