#!/usr/bin/env python3
"""READ-ONLY probe: what would the goal-failure scan do to the live DB?

Answers the questions docs/audit/LIVE_DEAD_CENSUS.md and the #46 wiring
could not answer without a live database. Safe to run while the pipeline
is up: it opens the file with SQLite's `mode=ro` URI, so every write path
raises instead of writing.

WHY NOT JUST USE MiniDatabase: its __init__ calls initialize_schema() and
_run_migrations(), both of which WRITE. Constructing it here would make this
a second writer against a live WAL database while the pipeline holds it —
the exact shape of the 2026-04-09 corruption (INCIDENT_REPORT.md §3). So
this file never constructs one. It passes a read-only shim into the real
goals.scan_failure_state instead, which means the numbers below come from
the actual shipped code path rather than a paraphrase of it that could
drift.

WHY NOT sqlite3(1): not installed on ARC compute nodes (CLAUDE.md).

Run (from the repo root, on the node that has data/cognitive_run.db):
    python3 probe_goal_failure_readonly.py [path/to/cognitive_run.db]
"""
import os
import sqlite3
import sys

DEFAULT_DB = "data/cognitive_run.db"


class ReadOnlyDB:
    """Minimal stand-in exposing the one method goals.py needs.

    goals.scan_failure_state only ever calls db._get_connection() and runs
    SELECTs through it. Handing it a read-only connection exercises the real
    rule evaluation with no possibility of a write: if the shipped code ever
    grows a write on this path, this probe raises OperationalError rather
    than silently mutating production. That failure would itself be the
    finding.
    """

    def __init__(self, path):
        self.db_path = path

    def _get_connection(self):
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn


def q(conn, sql, params=()):
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.Error as e:
        return [{"__error__": f"{type(e).__name__}: {e}"}]


def section(title):
    print(f"\n{'=' * 68}\n{title}\n{'=' * 68}")


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DB
    if not os.path.exists(path):
        print(f"No database at {path!r}. Pass the path as argv[1].")
        return 2
    print(f"Probing {path} (read-only)\n"
          f"size: {os.path.getsize(path) / 1e6:.1f} MB")
    for side in ("-wal", "-shm"):
        p = path + side
        if os.path.exists(p):
            print(f"  {side}: {os.path.getsize(p) / 1e6:.1f} MB")

    db = ReadOnlyDB(path)
    conn = db._get_connection()

    # --- Q1. Does the census's "never populated" claim hold on real data? ---
    section("Q1  failure_state distribution (census claims: all NULL)")
    for r in q(conn, "SELECT COALESCE(failure_state,'<NULL>') AS s, "
                     "COUNT(*) AS n FROM goals GROUP BY s ORDER BY n DESC"):
        print(f"  {dict(r)}")
    print("  Anything other than <NULL> means something writes failure_state")
    print("  that the code audit did not find — report it, do not assume.")

    # --- Q2. Task status census, incl. the three claimed-unwritable ones ---
    section("Q2  tasks by status (census claims stuck/awaiting_human/paused = 0)")
    for r in q(conn, "SELECT status, COUNT(*) AS n FROM tasks "
                     "GROUP BY status ORDER BY n DESC"):
        print(f"  {dict(r)}")

    # --- Q3. Is record_failure actually firing in production? ---
    section("Q3  failures table (claimed live; 5 failure_kinds)")
    for r in q(conn, "SELECT failure_kind, COUNT(*) AS n FROM failures "
                     "GROUP BY failure_kind ORDER BY n DESC"):
        print(f"  {dict(r)}")
    for r in q(conn, "SELECT COUNT(*) AS total, MIN(created_at) AS first, "
                     "MAX(created_at) AS last FROM failures"):
        print(f"  {dict(r)}")

    # --- Q4. task_events: claimed absent from the schema ---
    section("Q4  task_events table (claimed NOT to exist)")
    rows = q(conn, "SELECT name FROM sqlite_master WHERE type='table' "
                   "AND name IN ('task_events','failures','traps','goals','tasks')")
    print(f"  tables present: {sorted(r['name'] for r in rows if 'name' in r.keys())}")

    # --- Q5. THE DEPLOY QUESTION: first-run blast radius ---
    section("Q5  what the first scan would do  ← the deploy-blocking number")
    try:
        import goals as goals_mod
        to_mark, to_clear = goals_mod.scan_failure_state(db)
        print(f"  would MARK  : {len(to_mark)} goal(s)")
        print(f"  would CLEAR : {len(to_clear)} goal(s)")
        reasons = {}
        for _gid, reason in to_mark:
            reasons[reason] = reasons.get(reason, 0) + 1
        print(f"  by rule     : {reasons or '{}'}")
        print("\n  First 25 goals that would be marked, with context to judge")
        print("  whether the verdict is fair:")
        for gid, reason in to_mark[:25]:
            g = q(conn, "SELECT status, priority, kind, done_refusal_count, "
                        "substr(description,1,60) AS d FROM goals WHERE id=?",
                  (gid,))
            t = q(conn, "SELECT status, COUNT(*) AS n FROM tasks "
                        "WHERE goal_id=? GROUP BY status", (gid,))
            gd = dict(g[0]) if g else {}
            td = {dict(r).get("status"): dict(r).get("n") for r in t}
            print(f"    {gid}  [{reason}]")
            print(f"      goal : {gd}")
            print(f"      tasks: {td}")
        if len(to_mark) > 25:
            print(f"    ... and {len(to_mark) - 25} more")
    except Exception as e:
        print(f"  !! scan_failure_state raised: {type(e).__name__}: {e}")
        print("  If this is 'attempt to write a readonly database', the shipped")
        print("  scan has a write on what is documented as a pure read — that")
        print("  is a finding, not a probe bug. Report it verbatim.")

    # --- Q6. Per-pass cost input ---
    section("Q6  table sizes (the scan group-bys run every consolidation pass)")
    for tbl in ("goals", "tasks", "failures", "memory_entries", "messages"):
        r = q(conn, f"SELECT COUNT(*) AS n FROM {tbl}")
        print(f"  {tbl:16s} {dict(r[0]) if r else '?'}")

    # --- Q7. Rule (b)/(c) inputs, to judge whether they are near-threshold ---
    section("Q7  rule (b)/(c) inputs — are these rules near firing?")
    for r in q(conn, "SELECT stuck_iterations, COUNT(*) AS n FROM tasks "
                     "WHERE parent_id IS NULL GROUP BY stuck_iterations "
                     "ORDER BY stuck_iterations DESC LIMIT 10"):
        print(f"  root stuck_iterations {dict(r)}   (rule b fires at >= 4)")
    for r in q(conn, "SELECT done_refusal_count, COUNT(*) AS n FROM goals "
                     "GROUP BY done_refusal_count ORDER BY done_refusal_count "
                     "DESC LIMIT 10"):
        print(f"  goal done_refusal_count {dict(r)}   (rule c fires at >= 2)")

    # --- Q8. Is decision 2 (clearing ignores status) load-bearing? ---
    section("Q8  goals by status — does the 'marked then paused' case matter?")
    for r in q(conn, "SELECT status, COUNT(*) AS n FROM goals "
                     "GROUP BY status ORDER BY n DESC"):
        print(f"  {dict(r)}")
    print("  Clearing deliberately does NOT filter on status='active' the way")
    print("  detection does, so a goal marked failed and later paused can still")
    print("  recover. If paused goals are a large share here, that choice is")
    print("  load-bearing; if nearly everything is active, it is insurance.")
    for r in q(conn, "SELECT COUNT(*) AS non_active_with_failure_state "
                     "FROM goals WHERE failure_state IS NOT NULL "
                     "AND status != 'active'"):
        print(f"  {dict(r)}   <- goals clearing can reach that detection cannot")

    # --- Q9. Does the no-oscillation property hold on REAL data? ---
    section("Q9  simulated second pass — oscillation check on live data")
    print("  test_does_not_oscillate proves this on seeded rows. This proves it")
    print("  on production shape, without writing: mark nothing, but ask whether")
    print("  the goals we WOULD mark would then be cleared by the very next pass.")
    try:
        import goals as goals_mod
        to_mark, to_clear = goals_mod.scan_failure_state(db)
        mark_ids = {gid for gid, _ in to_mark}
        # After marking, these goals join the `marked` set. They would be
        # cleared next pass only if they match NO rule — but they were selected
        # precisely because they match one. Recompute against the same snapshot
        # to confirm that reasoning holds on real rows rather than asserting it.
        conn2 = db._get_connection()
        marked_rows = q(conn2, "SELECT id, done_refusal_count FROM goals "
                               "WHERE id IN ({})".format(
                                   ",".join("?" * len(mark_ids)) or "NULL"),
                        tuple(mark_ids)) if mark_ids else []
        hits_after = dict(goals_mod._rule_hits(conn2, marked_rows)) if marked_rows else {}
        conn2.close()
        would_clear_next = mark_ids - set(hits_after)
        print(f"  would mark this pass          : {len(mark_ids)}")
        print(f"  of those, still failing after : {len(hits_after)}")
        print(f"  would be CLEARED next pass    : {len(would_clear_next)}")
        if would_clear_next:
            print("  *** OSCILLATION: these goals would be marked then immediately")
            print(f"  *** cleared, every pass, forever: {sorted(would_clear_next)[:10]}")
        else:
            print("  OK — no goal is marked and then immediately cleared.")
        print(f"  overlap(to_mark, to_clear)    : "
              f"{sorted(mark_ids & set(to_clear)) or 'empty (correct)'}")
    except Exception as e:
        print(f"  !! oscillation check raised: {type(e).__name__}: {e}")

    # --- Q10. Is the failures table empty because nothing fails, or because
    #          capture is broken? The 2026-09-11 run showed 9 rows, two kinds,
    #          all within 31 hours of 2026-08-22, and ZERO of the three
    #          worker-path kinds. Both "the pipeline has been idle" and
    #          "worker-path capture silently fails" predict that. Timestamps
    #          separate them; nothing else does.
    section("Q10 recent activity — is this DB idle, or is capture failing?")
    for label, sql in [
        ("newest task update", "SELECT MAX(updated_at) AS v FROM tasks"),
        ("newest task created", "SELECT MAX(created_at) AS v FROM tasks"),
        ("newest message", "SELECT MAX(created_at) AS v FROM messages"),
        ("newest memory", "SELECT MAX(created_at) AS v FROM memory_entries"),
        ("newest goal update", "SELECT MAX(updated_at) AS v FROM goals"),
        ("newest failure row", "SELECT MAX(created_at) AS v FROM failures"),
    ]:
        r = q(conn, sql)
        print(f"  {label:22s} {dict(r[0]).get('v') if r else '?'}")
    print("\n  The 10 'failed' tasks, newest first — did any fail AFTER the")
    print("  last failures row? If yes, worker-path record_failure did not")
    print("  fire when it should have, and it is wrapped in try/except.")
    for r in q(conn, "SELECT id, status, updated_at, created_at, "
                     "substr(goal,1,45) AS g FROM tasks "
                     "WHERE status = 'failed' ORDER BY updated_at DESC LIMIT 12"):
        print(f"    {dict(r)}")

    # --- Q11. Where did the 4 paused tasks come from? ---
    section("Q11 the 4 paused tasks — census said this status has no writer")
    print("  handler_patch.py:11 is the only writer of tasks.status 'paused'")
    print("  in the tree and nothing imports it. Rows exist anyway. Either")
    print("  they predate it being unwired, or something writes it that the")
    print("  code audit missed. Their timestamps decide which.")
    for r in q(conn, "SELECT id, status, created_at, updated_at, parent_id, "
                     "goal_id, substr(goal,1,45) AS g FROM tasks "
                     "WHERE status = 'paused' ORDER BY updated_at DESC"):
        print(f"    {dict(r)}")

    # --- Q12. Why the scan is nearly inert: detection only sees active goals ---
    section("Q12 detection scope — 1 active goal of 103")
    print("  detect_goal_failures filters status='active', so 102 goals are")
    print("  invisible to it. Worth knowing what the one active goal is, and")
    print("  whether the near-threshold rule (b) roots hang off active goals")
    print("  (in which case the scan will fire soon) or paused ones (in which")
    print("  case it cannot fire at all).")
    for r in q(conn, "SELECT id, status, kind, priority, failure_state, "
                     "substr(description,1,60) AS d FROM goals "
                     "WHERE status = 'active'"):
        print(f"    ACTIVE GOAL {dict(r)}")
    print("\n  Roots at stuck_iterations >= 3, with their goal's status:")
    for r in q(conn, "SELECT t.id, t.stuck_iterations, t.goal_id, "
                     "g.status AS goal_status, substr(t.goal,1,40) AS g "
                     "FROM tasks t LEFT JOIN goals g ON g.id = t.goal_id "
                     "WHERE t.parent_id IS NULL AND t.stuck_iterations >= 3 "
                     "ORDER BY t.stuck_iterations DESC"):
        print(f"    {dict(r)}")
    print("\n  Paused goals whose tasks are ALL terminal-failed — these would")
    print("  be marked today if detection considered paused goals (cf.")
    print("  GROUNDING_AUDIT F8, the open paused-dwell finding):")
    rows = q(conn, "SELECT g.id, substr(g.description,1,50) AS d "
                   "FROM goals g WHERE g.status = 'paused' AND EXISTS ("
                   "  SELECT 1 FROM tasks t WHERE t.goal_id = g.id) "
                   "AND NOT EXISTS ("
                   "  SELECT 1 FROM tasks t WHERE t.goal_id = g.id "
                   "  AND t.status NOT IN ('failed','failed_resolved','stuck'))")
    for r in rows:
        print(f"    {dict(r)}")
    print(f"    -> {len(rows)} paused goal(s) would qualify")

    conn.close()
    print("\nDone. Nothing was written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
