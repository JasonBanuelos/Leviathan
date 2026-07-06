"""Tests for the P4 re-strategize damper (617798 churn fix).

Run 617798 fired a full 40-step re-strategize cycle every ~6 minutes over
the same 2-3 stale May failures. The damper allows ONE full re-strategize
per RESTRATEGIZE_COOLDOWN_S for an unchanged failed/stuck set; any change
in the set (new failure, one resolved) changes the signature and runs
immediately.

Run: python3 test_restrategize_damper.py
"""
import os
import tempfile

from db import MiniDatabase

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


def test_marker_roundtrip():
    print("DB marker roundtrip:")
    db, path = make_db()
    try:
        check("empty DB → None", db.last_restrategize() is None)
        db.note_restrategize("task_a,task_b", epoch=1000)
        check("roundtrip", db.last_restrategize() == (1000, "task_a,task_b"))
        db.note_restrategize("task_c", epoch=2000)
        check("overwrite", db.last_restrategize() == (2000, "task_c"))
    finally:
        os.unlink(path)


def test_damper_decision():
    print("_should_damp_restrategize decision logic:")
    from run_cognitive import _should_damp_restrategize, RESTRATEGIZE_COOLDOWN_S
    db, path = make_db()
    try:
        fail_ab = [{"id": "task_b"}, {"id": "task_a"}]
        fail_ab_reordered = [{"id": "task_a"}, {"id": "task_b"}]
        fail_abc = [{"id": "task_a"}, {"id": "task_b"}, {"id": "task_c"}]

        check("empty set never damped",
              _should_damp_restrategize(db, [], now=1000) is False)
        check("empty set records nothing", db.last_restrategize() is None)

        check("first sighting not damped",
              _should_damp_restrategize(db, fail_ab, now=1000) is False)
        check("first sighting recorded",
              db.last_restrategize() == (1000, "task_a,task_b"))

        check("same set inside window damped",
              _should_damp_restrategize(db, fail_ab, now=1360) is True)
        check("order-insensitive (sorted signature)",
              _should_damp_restrategize(db, fail_ab_reordered, now=1400) is True)
        check("damped check does not refresh the clock",
              db.last_restrategize() == (1000, "task_a,task_b"))

        check("changed set runs immediately",
              _should_damp_restrategize(db, fail_abc, now=1500) is False)
        check("changed set re-recorded",
              db.last_restrategize() == (1500, "task_a,task_b,task_c"))

        after = 1500 + RESTRATEGIZE_COOLDOWN_S + 1
        check("same set after window runs again",
              _should_damp_restrategize(db, fail_abc, now=after) is False)
        check("post-window run recorded",
              db.last_restrategize() == (after, "task_a,task_b,task_c"))
    finally:
        os.unlink(path)


if __name__ == "__main__":
    test_marker_roundtrip()
    test_damper_decision()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
