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

        # Fire bypasses the closed door — and carries ONLY itself.
        #
        # Contract changed 2026-09-22: this used to assert that a fire
        # flushed the held draft with it. It should not. The door is shut,
        # so the held content is routine content Jason was deliberately
        # spared; an emergency that wakes him at 3am with three status
        # updates stapled to it is not the emergency he needs to read, and
        # the routine half can still wait for morning. The old behaviour was
        # already understood to be wrong at one call site —
        # make_set_availability_tool sends its hold notice through _raw_send
        # specifically to dodge the fire flush — and that per-site workaround
        # stopped scaling once urgency_for() gave `fire` real callers.
        fire = locutus.deliver(db, mx, "URGENT", urgency="fire")
        check("fire sent", fire.get("sent") is True)
        check("fire carries only itself through a shut door",
              mx.sent == ["URGENT"])
        check("held draft survives the fire",
              "alpha" in db.get_pending_draft()
              and "beta" in db.get_pending_draft())

        # An open door still flushes alongside — nothing is being spared then.
        db.clear_availability()
        mx.sent.clear()
        open_send = locutus.deliver(db, mx, "epsilon", urgency="routine")
        check("open door flushes the draft with the send",
              open_send.get("sent") is True and len(mx.sent) == 1
              and "alpha" in mx.sent[0] and "epsilon" in mx.sent[0])
        check("draft cleared after the open-door flush",
              db.get_pending_draft() is None)

        # Re-stash, then commit_pending(force) delivers it (Jason messaged).
        db.set_dnd_until(far)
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


def test_unavailable_hold_notice():
    print("set_availability('unavailable') fire notice (617798 silence fix):")
    db, path = make_db()
    try:
        mx = MockMatrix()
        tool = locutus.make_set_availability_tool(db, mx)

        # Pre-hold some draft content: the notice must NOT drag it out.
        db.append_pending_draft("held routine content")

        r = json.loads(tool("unavailable"))
        check("unavailable → ok", r.get("ok") and r.get("state") == "unavailable")
        check("notice sent", r.get("notice_sent") is True and len(mx.sent) == 1)
        check("notice says holding", "Holding routine messages" in mx.sent[0])
        # Wording changed 2026-09-22. The notice used to say "Anything you
        # send reopens the door immediately" — a promise nothing implemented:
        # a reply to a message sent during DND sat behind the DND. Replies
        # now pass a DND Jason set before writing (deliver's reply_to_jason),
        # and the notice says exactly that much.
        check("notice tells him he can still get answers",
              "I'll still answer" in mx.sent[0])
        check("notice no longer promises a general reopen",
              "reopens the door" not in mx.sent[0])
        check("held draft NOT flushed by the notice",
              db.get_pending_draft() == "held routine content")
        check("notice recorded in messages",
              any("Holding routine messages" in m["content"]
                  for m in db.get_recent_messages(5)))
        check("hint says don't re-confirm",
              "do not send another" in (r.get("hint") or ""))

        # Without a matrix handle the old self-confirm hint remains.
        tool_nomx = locutus.make_set_availability_tool(db)
        r = json.loads(tool_nomx("unavailable"))
        check("no matrix → notice_sent False",
              r.get("notice_sent") is False)
        check("no matrix → self-confirm hint kept",
              "Confirm back briefly" in (r.get("hint") or ""))
    finally:
        os.remove(path)


def test_draft_meta_and_context_surface():
    print("held-draft metadata + context section (617798 visibility fix):")
    db, path = make_db()
    try:
        from context import ContextBuilder

        check("no draft → meta is None", db.get_pending_draft_meta() is None)
        m = ContextBuilder(db).build()
        check("no draft → no context section",
              m.resolve_section_name("Held outbound draft") is None)

        db.append_pending_draft("Summer goals report: pause the SWE-Bench "
                                "grind, explore for two weeks.")
        db.append_pending_draft("Second held item.")
        meta = db.get_pending_draft_meta()
        check("meta present after append", meta is not None)
        check("meta counts both items",
              meta["chars"] > len("Second held item."))
        check("meta head is the draft start",
              meta["head"].startswith("Summer goals report"))

        m = ContextBuilder(db).build()
        key = m.resolve_section_name("Held outbound draft")
        check("section renders while held", key is not None)
        body = m.sections[key]["content"] if key else ""
        check("section shows the head", "Summer goals report" in body)
        check("section warns against re-sending", "re-send" in body)
        check("section is protected",
              key is not None and not m.sections[key]["forgettable"])

        db.set_dnd_until("2026-07-07 16:00:00")
        m = ContextBuilder(db).build()
        key = m.resolve_section_name("Held outbound draft")
        body = m.sections[key]["content"] if key else ""
        check("override named while DND set", "availability override" in body)

        db.clear_pending_draft()
        check("cleared → meta is None again",
              db.get_pending_draft_meta() is None)
        m = ContextBuilder(db).build()
        check("cleared → section gone",
              m.resolve_section_name("Held outbound draft") is None)
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_quiet_hours()
    test_door()
    test_deliver_and_commit()
    test_set_availability_tool()
    test_unavailable_hold_notice()
    test_draft_meta_and_context_surface()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
