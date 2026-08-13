"""Tests for seed_horizon_deliberation.py.

Deterministic, no LLM: dry-run writes nothing, --apply creates exactly one
deliberation in diverge, re-running is a no-op, and the question keeps its
load-bearing clauses (the ones a careless edit would silently drop).
Run: python3 test_seed_horizon_deliberation.py
"""
import os
import tempfile

from db import MiniDatabase
import seed_horizon_deliberation as seed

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


def test_dry_run_writes_nothing():
    print("dry-run:")
    db, path = make_db()
    try:
        rc = seed.main(["--db", path])
        check("exits 0", rc == 0)
        check("creates nothing", not db.deliberation_exists_with_title(seed.TITLE))
    finally:
        os.unlink(path)


def test_apply_creates_once():
    print("apply + idempotency:")
    db, path = make_db()
    try:
        rc = seed.main(["--db", path, "--apply"])
        check("exits 0", rc == 0)
        active = [d for d in db.get_active_deliberations()
                  if d["title"] == seed.TITLE]
        check("created active", len(active) == 1)
        check("starts in diverge", active and active[0]["phase"] == "diverge")

        rc = seed.main(["--db", path, "--apply"])
        check("re-run exits 0", rc == 0)
        again = [d for d in db.get_active_deliberations()
                 if d["title"] == seed.TITLE]
        check("still exactly one", len(again) == 1)
    finally:
        os.unlink(path)


def test_question_load_bearing_clauses():
    print("question keeps its load-bearing clauses:")
    q = seed.QUESTION
    check("builds on delib_480f5c1b, not relitigating",
          "delib_480f5c1b" in q)
    check("names both directions",
          "goal_argmax_jason_r" in q and "goal_dc072e53" in q)
    check("commissions the paper as a project artifact",
          "docs/strategy_2026h2.md" in q)
    check("fences off the 2026-07-06 summer-goals deliberations",
          "2026-07-06" in q and "SUPERSEDED" in q)
    # Delivery used to be a prompt demand ("matrix_send in the same cycle").
    # D2 made it mechanical at the conclude actuator, so the seed now has to
    # teach the shape that mechanism needs — front-load the report, because
    # the head of it IS what gets delivered — and stop asking for a manual
    # send that would now duplicate.
    check("tells the model delivery is mechanical on conclude",
          "same call" in q)
    check("still names the delib_480f5c1b loss as the reason",
          "delib_480f5c1b" in q)
    check("demands a front-loaded report (the head is the message)",
          "front-load" in q.lower())
    check("does not ask for an unconditional manual send",
          "AND send Jason" not in q)
    check("report spec asks for the contributes_to edge",
          "contributes_to" in q)


if __name__ == "__main__":
    test_dry_run_writes_nothing()
    test_apply_creates_once()
    test_question_load_bearing_clauses()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
