"""pin_memory reports the outcome, not the attempt (audit proposal #42).

The pre-fix bug: the UPDATE is guarded on `status = 'active'`, but the
method ignored `cursor.rowcount` and returned True unconditionally — so
pinning a superseded or decayed entry printed "[DB] Pinned memory X",
returned True, and changed nothing. The caller in context.py could not
tell a real pin from a silent no-op, which is ENGINEERING_PRACTICE §8
inside the database layer.

Covers both halves: db.pin_memory's return value, and ContextTools.pin's
error message staying truthful (a False return must not be reported as
"budget exceeded" when the real cause is a non-active entry).

Run: python3 test_pin_memory_rowcount.py
"""
import json
import os
import tempfile

from db import MiniDatabase
from context import ContextTools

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


def _mem(db, content, **kw):
    return db.create_memory_entry(
        content=content, category="fact", tags="test",
        check_duplicates=False, **kw
    )["id"]


def _status(db, mem_id):
    return db.get_memory_entry(mem_id)["status"]


def _pinned(db, mem_id):
    return db.get_memory_entry(mem_id)["pinned"]


def test_active_entry_pins():
    print("pin_memory on an active entry:")
    db, path = make_db()
    try:
        mid = _mem(db, "an active memory")
        check("returns True", db.pin_memory(mid) is True)
        check("row is actually pinned", _pinned(db, mid) == 1)
    finally:
        os.unlink(path)


def test_superseded_entry_does_not_pin():
    print("pin_memory on a superseded entry:")
    db, path = make_db()
    try:
        old = _mem(db, "the original claim")
        _mem(db, "the corrected claim", supersedes=old)
        check("supersession took effect", _status(db, old) == "superseded")
        # The regression: this returned True and printed a success line.
        check("returns False", db.pin_memory(old) is False)
        check("row is not pinned", _pinned(db, old) == 0)
    finally:
        os.unlink(path)


def test_absent_id_does_not_pin():
    print("pin_memory on an id that does not exist:")
    db, path = make_db()
    try:
        check("returns False", db.pin_memory("mem_does_not_exist") is False)
    finally:
        os.unlink(path)


def test_budget_still_returns_false():
    print("pin budget (max 8) is unchanged:")
    db, path = make_db()
    try:
        ids = [_mem(db, f"memory number {i}") for i in range(9)]
        for mid in ids[:8]:
            check(f"pin {ids.index(mid)} of 8 succeeds", db.pin_memory(mid) is True)
        check("9th pin returns False", db.pin_memory(ids[8]) is False)
        check("9th row not pinned", _pinned(db, ids[8]) == 0)
    finally:
        os.unlink(path)


def test_tool_error_names_status_not_budget():
    print("ContextTools.pin error message is truthful:")
    db, path = make_db()
    try:
        tools = ContextTools(db=db, manifest={}, summarize_fn=lambda *a, **k: "")
        # Content must overlap (Jaccard >= 0.3 over 3+ char words) or
        # db.py:4240-4256 refuses the supersession and both entries stay
        # active — which would make this test pass for the wrong reason.
        old = _mem(db, "the cache TTL for retrieval is 300 seconds")
        _mem(db, "the cache TTL for retrieval is 900 seconds", supersedes=old)
        check("supersession took effect", _status(db, old) == "superseded")

        out = json.loads(tools.pin(old))
        check("errors rather than reporting a pin", "error" in out)
        check("names the real cause (status)", "superseded" in out["error"])
        check("does NOT blame the pin budget",
              "budget" not in out["error"].lower())

        gone = json.loads(tools.pin("mem_nope"))
        check("absent id still reports not found", "not found" in gone["error"])
    finally:
        os.unlink(path)


if __name__ == "__main__":
    test_active_entry_pins()
    test_superseded_entry_does_not_pin()
    test_absent_id_does_not_pin()
    test_budget_still_returns_false()
    test_tool_error_names_status_not_budget()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
