"""Tests for Locutus Phase 1 — the send door + living draft (LOCUTUS_SPEC).

Deterministic core only (no LLM): quiet-hours door, DND / available overrides,
deliver send-vs-stash, commit_pending flush, and the set_availability tool.
Run: python3 test_locutus.py
"""
import os
import json
import tempfile
from datetime import datetime, timezone

import locutus
from db import MiniDatabase
from timeutil import in_quiet_hours, to_local

# America/Los_Angeles is UTC-7 (PDT) on 2026-06-04.
NIGHT = datetime(2026, 6, 4, 9, 0, tzinfo=timezone.utc)   # 02:00 LA → quiet
DAY = datetime(2026, 6, 4, 21, 0, tzinfo=timezone.utc)    # 14:00 LA → open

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


class MockMatrix:
    def __init__(self):
        self.sent = []

    def send_message(self, text):
        self.sent.append(text)


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db = MiniDatabase(path)
    db.set_jason_timezone("America/Los_Angeles")
    return db, path


def test_quiet_hours():
    print("in_quiet_hours (20:00–09:00 wrap):")
    check("02:00 LA is quiet", in_quiet_hours(to_local(NIGHT, "America/Los_Angeles")))
    check("14:00 LA is not quiet", not in_quiet_hours(to_local(DAY, "America/Los_Angeles")))


def test_door():
    print("door_open:")
    db, path = make_db()
    try:
        check("closed at night", locutus.door_open(db, now=NIGHT) is False)
        check("open during day", locutus.door_open(db, now=DAY) is True)

        # DND during the day shuts the door.
        from timeutil import next_local_hour
        until = next_local_hour(DAY, "America/Los_Angeles", 9).strftime("%Y-%m-%d %H:%M:%S")
        db.set_dnd_until(until)
        check("DND shuts door during day", locutus.door_open(db, now=DAY) is False)
        db.clear_availability()

        # 'available' override opens the door at night.
        until_n = next_local_hour(NIGHT, "America/Los_Angeles", 9).strftime("%Y-%m-%d %H:%M:%S")
        db.set_available_until(until_n)
        check("available override opens door at night", locutus.door_open(db, now=NIGHT) is True)
        db.clear_availability()
    finally:
        os.remove(path)


def test_deliver_and_commit():
    print("deliver + commit_pending:")
    db, path = make_db()
    mx = MockMatrix()
    try:
        # Night → held, nothing sent, draft accumulates.
        r1 = locutus.deliver(db, mx, "first thought", urgency="routine")
        # door uses real now via deliver; force the scenario by stubbing time:
        # deliver() can't take `now`, so instead test stash via a closed door by
        # setting DND far into the future.
        from timeutil import now_utc
        db.clear_pending_draft()
        mx.sent.clear()
        far = "2099-01-01 00:00:00"
        db.set_dnd_until(far)
        held1 = locutus.deliver(db, mx, "alpha", urgency="routine")
        held2 = locutus.deliver(db, mx, "beta", urgency="routine")
        check("held: nothing sent", mx.sent == [])
        check("held1 flagged held", held1.get("held") is True)
        check("draft accumulated both", "alpha" in db.get_pending_draft() and "beta" in db.get_pending_draft())

        # Fire bypasses the closed door and flushes the draft with it.
        fire = locutus.deliver(db, mx, "URGENT", urgency="fire")
        check("fire sent", fire.get("sent") is True)
        check("fire flushed draft + msg", len(mx.sent) == 1 and "alpha" in mx.sent[0] and "URGENT" in mx.sent[0])
        check("draft cleared after flush", db.get_pending_draft() is None)

        # Re-stash, then commit_pending(force) delivers it (Jason messaged).
        mx.sent.clear()
        locutus.deliver(db, mx, "gamma", urgency="routine")
        committed = locutus.commit_pending(db, mx, force=True)
        check("forced commit sent", committed is True and mx.sent == ["gamma"])
        check("draft cleared after commit", db.get_pending_draft() is None)

        # commit_pending without force + closed door does nothing.
        locutus.deliver(db, mx, "delta", urgency="routine")
        mx.sent.clear()
        check("no-force closed-door commit holds", locutus.commit_pending(db, mx, force=False) is False)
        check("delta still held", db.get_pending_draft() == "delta")
    finally:
        os.remove(path)


def test_set_availability_tool():
    print("set_availability tool:")
    db, path = make_db()
    try:
        tool = locutus.make_set_availability_tool(db)
        r = json.loads(tool("unavailable"))
        check("unavailable → ok", r.get("ok") and r.get("state") == "unavailable")
        check("dnd_until set", db.get_dnd_until() is not None)
        r = json.loads(tool("available"))
        check("available → ok, dnd cleared", r.get("ok") and db.get_dnd_until() is None and db.get_available_until() is not None)
        r = json.loads(tool("default"))
        check("default clears both", r.get("ok") and db.get_dnd_until() is None and db.get_available_until() is None)
        r = json.loads(tool("nonsense"))
        check("unknown rejected", r.get("ok") is False)
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_quiet_hours()
    test_door()
    test_deliver_and_commit()
    test_set_availability_tool()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
