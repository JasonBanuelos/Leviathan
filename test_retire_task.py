"""Tests for retire_task.py, esp. the terminal-root shape (2026-07-16 fix).

Job 631343's first hour surfaced the bug live: DEPLOY_NEXT step 5 pointed
retire_task.py --include-children at the three job-627421 reactivation-
capped roots — status='done' with stranded open subtrees — and the tool
hit the "already terminal" early-return BEFORE the --include-children
logic: "(already 'done' — nothing to retire)", exit 0, zero writes. The
deploy sheet recorded retirements that never happened, and the capped-
root ⏹️ breadcrumbs kept firing every 10 minutes.

Fixed behavior on an already-terminal root: --include-children retires
the open subtree while the root's terminal status stays untouched (no
history rewrite); without the flag the tool refuses LOUDLY (exit 1)
instead of reporting success; with nothing open it stays a no-op exit 0
(idempotent re-runs). The open-descendant refusal now also scans the
full subtree, not just direct children.

Run: python3 test_retire_task.py
"""
import os
import sys
import tempfile

from db import MiniDatabase
import retire_task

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


def _insert_task(db, tid, parent_id, status):
    _exec(db,
          "INSERT INTO tasks (id, parent_id, status, goal) VALUES (?, ?, ?, ?)",
          (tid, parent_id, status, f"goal text {tid}"))


def run_tool(db_path, task_id, *extra):
    argv_before = sys.argv
    sys.argv = ["retire_task.py", task_id, "--db", db_path,
                "--reason", "offline test"] + list(extra)
    try:
        return retire_task.main()
    finally:
        sys.argv = argv_before


def statuses(db, ids):
    return {tid: (db.get_task(tid) or {}).get("status") for tid in ids}


def test_terminal_root_with_open_subtree():
    print("terminal ('done') root with stranded open subtree — the capped-root shape:")
    db, path = make_db()
    _insert_task(db, "root", None, "done")
    _insert_task(db, "child_open", "root", "pending")
    _insert_task(db, "child_done", "root", "done")
    _insert_task(db, "grandchild_open", "child_done", "failed")
    _insert_task(db, "child_await", "root", "awaiting_human")

    rc = run_tool(path, "root")
    check("without --include-children: refuses loudly (exit 1, not silent 0)",
          rc == 1)
    check("refusal wrote nothing",
          statuses(db, ["child_open", "grandchild_open"]) ==
          {"child_open": "pending", "grandchild_open": "failed"})

    rc = run_tool(path, "root", "--include-children")
    check("dry-run with --include-children exits 0", rc == 0)
    check("dry-run wrote nothing",
          statuses(db, ["child_open", "grandchild_open"]) ==
          {"child_open": "pending", "grandchild_open": "failed"})

    rc = run_tool(path, "root", "--include-children", "--apply")
    st = statuses(db, ["root", "child_open", "child_done", "grandchild_open"])
    check("apply exits 0", rc == 0)
    check("open child retired", st["child_open"] == "failed_resolved")
    check("open grandchild (under a done child) retired",
          st["grandchild_open"] == "failed_resolved")
    check("root's terminal status untouched (no history rewrite)",
          st["root"] == "done")
    check("terminal child untouched", st["child_done"] == "done")
    check("awaiting_human child (non-terminal, outside the sensor set) retired too",
          statuses(db, ["child_await"])["child_await"] == "failed_resolved")
    rs = (db.get_task("child_open") or {}).get("result_summary") or ""
    check("retired child carries [RETIRED] reason + lineage",
          rs.startswith("[RETIRED] offline test") and "root" in rs)

    with db._get_connection() as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE status IN "
            "('pending','active','failed','stuck')").fetchone()[0]
    check("nothing left for the reactivation-cap incompleteness predicate",
          n == 0)

    rc = run_tool(path, "root", "--include-children", "--apply")
    check("re-run is an idempotent no-op (exit 0)", rc == 0)
    os.unlink(path)


def test_open_grandchild_refusal_scans_subtree():
    print("open grandchild under a done child now refuses (subtree scan):")
    db, path = make_db()
    _insert_task(db, "root", None, "active")
    _insert_task(db, "child_done", "root", "done")
    _insert_task(db, "grandchild_open", "child_done", "pending")

    rc = run_tool(path, "root")
    check("refused: open grandchild would be stranded (old code missed it)",
          rc == 1)
    check("root not retired by the refused run",
          statuses(db, ["root"])["root"] == "active")

    rc = run_tool(path, "root", "--include-children", "--apply")
    st = statuses(db, ["root", "child_done", "grandchild_open"])
    check("with --include-children: grandchild retired",
          st["grandchild_open"] == "failed_resolved")
    check("non-terminal root itself retired", st["root"] == "failed_resolved")
    check("terminal child untouched", st["child_done"] == "done")
    os.unlink(path)


def test_original_behavior_preserved():
    print("original behavior preserved:")
    db, path = make_db()
    _insert_task(db, "leaf", None, "stuck")
    rc = run_tool(path, "leaf", "--apply")
    check("plain open leaf root retires (exit 0)",
          rc == 0 and statuses(db, ["leaf"])["leaf"] == "failed_resolved")
    rs = (db.get_task("leaf") or {}).get("result_summary") or ""
    check("leaf carries [RETIRED] reason", rs.startswith("[RETIRED] offline test"))

    _insert_task(db, "settled", None, "done")
    rc = run_tool(path, "settled", "--apply")
    check("terminal root with NO open descendants stays a no-op (exit 0)",
          rc == 0 and statuses(db, ["settled"])["settled"] == "done")

    rc = run_tool(path, "nonexistent")
    check("missing task id exits 1", rc == 1)
    os.unlink(path)


if __name__ == "__main__":
    test_terminal_root_with_open_subtree()
    test_open_grandchild_refusal_scans_subtree()
    test_original_behavior_preserved()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
