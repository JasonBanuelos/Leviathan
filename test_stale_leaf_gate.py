"""Tests for the stale-leaf dispatch gate (§54 candidate 1).

Pending leaves older than STALE_LEAF_MAX_AGE_D are not executed mechanically
by the P2 FIFO path; they route to a brainstormer confirmation cycle
(confirm / retire / rewrite), at most once per unchanged stale set per
cooldown. The launch-day incident this closes: a five-week-old "copy the old
DB over the live one and restart" leaf dispatched with zero deliberation.

Run: python3 test_stale_leaf_gate.py
"""
import os
import tempfile

import db as dbmod
from db import MiniDatabase
import run_cognitive as rc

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


def _insert_leaf(db, tid, age_days, confirmed=False):
    with db._get_connection() as conn:
        conn.execute(
            "INSERT INTO tasks (id, parent_id, goal_id, status, goal,"
            " worker_prompt, dispatch_confirmed_at, created_at, updated_at)"
            " VALUES (?, NULL, NULL, 'pending', ?, 'do the thing',"
            f" {'CURRENT_TIMESTAMP' if confirmed else 'NULL'},"
            " datetime('now', ?), CURRENT_TIMESTAMP)",
            (tid, f"goal text {tid}", f"-{age_days} days"),
        )
        conn.commit()
    return db.get_task(tid)


def test_partition():
    print("partition_leaves_by_staleness:")
    db, path = make_db()
    saved = dbmod.STALE_LEAF_MAX_AGE_D
    try:
        dbmod.STALE_LEAF_MAX_AGE_D = 7.0
        fresh_leaf = _insert_leaf(db, "task_fresh", 1)
        stale_leaf = _insert_leaf(db, "task_stale", 35)
        confirmed_leaf = _insert_leaf(db, "task_confirmed", 35, confirmed=True)

        fresh, stale = db.partition_leaves_by_staleness(
            [fresh_leaf, stale_leaf, confirmed_leaf])
        check("young leaf dispatchable",
              any(t["id"] == "task_fresh" for t in fresh))
        check("old leaf held", any(t["id"] == "task_stale" for t in stale))
        check("confirmed old leaf dispatchable",
              any(t["id"] == "task_confirmed" for t in fresh))
        check("counts add up", len(fresh) == 2 and len(stale) == 1)

        # Unparseable created_at is treated as stale — unknown age is the case
        # the gate exists for.
        weird = dict(stale_leaf, id="task_weird", created_at="not-a-date")
        _, stale2 = db.partition_leaves_by_staleness([weird])
        check("unparseable age held", len(stale2) == 1)

        # Gate disabled: everything dispatches.
        dbmod.STALE_LEAF_MAX_AGE_D = 0
        fresh3, stale3 = db.partition_leaves_by_staleness(
            [fresh_leaf, stale_leaf])
        check("disabled gate passes everything",
              len(fresh3) == 2 and stale3 == [])
    finally:
        dbmod.STALE_LEAF_MAX_AGE_D = saved
        os.remove(path)


def test_confirm_task_dispatch():
    print("confirm_task_dispatch:")
    db, path = make_db()
    saved = dbmod.STALE_LEAF_MAX_AGE_D
    try:
        dbmod.STALE_LEAF_MAX_AGE_D = 7.0
        leaf = _insert_leaf(db, "task_old", 30)
        check("confirm succeeds on pending", db.confirm_task_dispatch("task_old"))
        refreshed = db.get_task("task_old")
        check("stamp written", bool(refreshed["dispatch_confirmed_at"]))
        fresh, stale = db.partition_leaves_by_staleness([refreshed])
        check("confirmed leaf now dispatchable", len(fresh) == 1)

        check("confirm refuses missing task",
              db.confirm_task_dispatch("task_nope") is False)
        db.update_task_status("task_old", "done")
        check("confirm refuses non-pending",
              db.confirm_task_dispatch("task_old") is False)
    finally:
        dbmod.STALE_LEAF_MAX_AGE_D = saved
        os.remove(path)


def test_review_damper():
    print("_should_run_stale_leaf_review damper:")
    db, path = make_db()
    try:
        a = {"id": "task_a"}
        b = {"id": "task_b"}
        now = 1_000_000
        check("no stale leaves → no review",
              rc._should_run_stale_leaf_review(db, [], now=now) is False)
        check("first sighting reviews",
              rc._should_run_stale_leaf_review(db, [a, b], now=now) is True)
        check("unchanged set inside cooldown damped",
              rc._should_run_stale_leaf_review(db, [b, a], now=now + 60) is False)
        check("changed set reviews immediately",
              rc._should_run_stale_leaf_review(db, [a], now=now + 120) is True)
        check("cooldown expiry re-reviews",
              rc._should_run_stale_leaf_review(
                  db, [a], now=now + 121 + rc.STALE_LEAF_REVIEW_COOLDOWN_S)
              is True)
    finally:
        os.remove(path)


def test_banner():
    print("_stale_leaf_review_banner:")
    db, path = make_db()
    try:
        leaves = [_insert_leaf(db, f"task_{i}", 30 + i) for i in range(7)]
        banner = rc._stale_leaf_review_banner(leaves)
        check("names the count", "7 pending leaf task(s)" in banner)
        check("lists at most 5", banner.count("\n  - ") == 5)
        check("mentions the overflow", "+2 more" in banner)
        check("names the verbs",
              "confirm_task_dispatch" in banner and "retire_task" in banner)
        check("cites the incident", "§54" in banner)
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_partition()
    test_confirm_task_dispatch()
    test_review_damper()
    test_banner()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
