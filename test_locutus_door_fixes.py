"""Tests for the LOCUTUS_SPEC design-review fixes (2026-09-22).

Five behaviours the design review found and this suite pins down, all
deterministic (no LLM):

1. The door opens for an ACTIVE CONVERSATION — Jason asking at 01:00 gets his
   answer at 01:00, not at 09:00 — while an explicit DND still outranks it.
2. `deliver` retains the held draft when the transport fails, instead of
   clearing it before the send and losing a night's accumulation.
3. Obligated-signal patterns need FIRST-PERSON framing, so the word "stuck"
   inside a housekeeping post-mortem no longer disarms the altitude gate.
4. `urgency_for` gives the plumbed-but-never-emitted `fire` lane real
   callers, narrowly: an emergency or something irreversible, never the
   ordinary 🛑 "blocked, need you".
5. The draft's storage delimiter is a control character, so a markdown rule
   inside a report can no longer be read as an item boundary.

Plus the spec's §4.5 `until` horizon, which the first implementation dropped.

Run: python3 test_locutus_door_fixes.py
"""
import os
import json
import tempfile
import contextlib
from datetime import datetime, timezone, timedelta

import locutus
from db import MiniDatabase
from timeutil import next_local_hour

TZ = "America/Los_Angeles"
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
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def send_message(self, text):
        if self.fail:
            raise RuntimeError("transport down")
        self.sent.append(text)


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db = MiniDatabase(path)
    db.set_jason_timezone(TZ)
    return db, path


@contextlib.contextmanager
def gate_mode(mode):
    old = os.environ.get("LEVIATHAN_SALIENCE_GATE")
    os.environ["LEVIATHAN_SALIENCE_GATE"] = mode
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("LEVIATHAN_SALIENCE_GATE", None)
        else:
            os.environ["LEVIATHAN_SALIENCE_GATE"] = old


def _jason_spoke(db, when):
    """Record a message from Jason at ``when`` (UTC datetime)."""
    db.save_message("jason", "what's the status on the audit?")
    with db._get_connection() as conn:
        conn.execute("UPDATE messages SET created_at = ? WHERE sender = 'jason'",
                     (when.strftime("%Y-%m-%d %H:%M:%S"),))
        conn.commit()


# ── 1. The door and the active conversation ────────────────────────────────

def test_door_active_conversation():
    print("door: an active conversation outranks quiet hours:")
    db, path = make_db()
    try:
        check("night door shut with no conversation",
              locutus.door_open(db, now=NIGHT) is False)

        # Jason messaged 5 minutes before NIGHT → he is awake and waiting.
        _jason_spoke(db, NIGHT - timedelta(minutes=5))
        check("night door OPEN while Jason is talking",
              locutus.door_open(db, now=NIGHT) is True)

        # Two hours later he is asleep again; the window has closed.
        check("night door shut again once the window lapses",
              locutus.door_open(db, now=NIGHT + timedelta(hours=2)) is False)

        # Explicit DND outranks the window: "going to bed" is itself a
        # message, so without this precedence the system would keep talking
        # for half an hour after being told to stop.
        _jason_spoke(db, NIGHT - timedelta(minutes=1))
        until = next_local_hour(NIGHT, TZ, 9).strftime("%Y-%m-%d %H:%M:%S")
        db.set_dnd_until(until)
        check("explicit DND beats the conversational window",
              locutus.door_open(db, now=NIGHT) is False)
        db.clear_availability()
        check("door open again once the override is cleared",
              locutus.door_open(db, now=NIGHT) is True)
    finally:
        os.remove(path)


def test_door_honours_explicit_clock():
    print("door: the recency check uses the clock it was given:")
    db, path = make_db()
    try:
        # A message sent 'now' must not open a door being asked about at a
        # historical 02:00 — this is the shape report_digest's cadence gate
        # uses, and measuring against wall-clock now answered the wrong
        # question entirely.
        db.save_message("jason", "hello")
        check("recent real message does not open a historical night door",
              locutus.door_open(db, now=NIGHT) is False)
        check("...and the daytime door is still open",
              locutus.door_open(db, now=DAY) is True)
    finally:
        os.remove(path)


def test_reply_at_night_reaches_jason():
    print("end-to-end: a 01:00 question gets a 01:00 answer:")
    db, path = make_db()
    mx = MockMatrix()
    try:
        with gate_mode("enforce"):
            db.save_message("jason", "hey, how did the audit come out?")
            result = locutus.deliver(
                db, mx,
                "The audit finished: eighteen findings, three critical. "
                "Writeup lands in the morning.")
        check("sent, not held", result.get("sent") is True)
        check("Jason actually received it", len(mx.sent) == 1)
        check("nothing stranded in the draft", db.get_pending_draft() is None)
    finally:
        os.remove(path)


# ── 2. The held draft survives a failed send ───────────────────────────────

def test_draft_survives_failed_send():
    print("deliver: a failed transport does not destroy the held draft:")
    db, path = make_db()
    bad = MockMatrix(fail=True)
    try:
        with gate_mode("off"):
            db.append_pending_draft(
                "Held overnight: the deploy finished and the verification "
                "suite is green across all modules.",
                separator=locutus.DRAFT_SEP)
            db.save_message("jason", "still up?")   # opens the door
            r = locutus.deliver(db, bad, "Separately: the index rebuild "
                                         "completed and latency dropped 40%.")
        check("reports failure", r.get("ok") is False)
        check("reports the content was retained",
              r.get("reason") == "send_failed_retained")
        held = db.get_pending_draft() or ""
        check("overnight content still held", "deploy finished" in held)
        check("the new text is held too for the retry",
              "index rebuild" in held)

        # The retry then delivers everything, once.
        good = MockMatrix()
        check("retry flushes", locutus.commit_pending(db, good, force=True) is True)
        check("one message carrying both items", len(good.sent) == 1
              and "deploy finished" in good.sent[0]
              and "index rebuild" in good.sent[0])
        check("draft cleared only after the successful send",
              db.get_pending_draft() is None)
    finally:
        os.remove(path)


def test_commit_pending_retains_on_failure():
    print("commit_pending: unchanged contract, retained on failure:")
    db, path = make_db()
    try:
        db.append_pending_draft("Held overnight report text.",
                                separator=locutus.DRAFT_SEP)
        check("failed commit returns False",
              locutus.commit_pending(db, MockMatrix(fail=True), force=True) is False)
        check("draft intact", db.get_pending_draft() == "Held overnight report text.")
    finally:
        os.remove(path)


# ── 3. Obligated signals need first-person framing ─────────────────────────

HOUSEKEEPING = ("Post-mortem summary: the reactivation of the goal was "
                "capped after repeated attempts and the drift flags were "
                "cleared during the structural pass overnight.")


def test_obligated_requires_first_person():
    print("altitude: 'stuck' no longer disarms the gate:")
    db, path = make_db()
    try:
        v = locutus._altitude_verdict(db, HOUSEKEEPING)
        check("plain housekeeping refused", v["housekeeping"] is True)

        stuck = HOUSEKEEPING.replace("the goal was capped",
                                     "the goal was stuck and capped")
        v2 = locutus._altitude_verdict(db, stuck)
        check("the bare word 'stuck' does NOT bypass",
              v2["housekeeping"] is True and v2["bypass"] is None)

        counter = HOUSEKEEPING + " stuck_iterations reached 3."
        v3 = locutus._altitude_verdict(db, counter)
        check("quoting the stuck_iterations counter does not bypass",
              v3["housekeeping"] is True)

        # The #19 guarantee is intact: a real first-person distress signal
        # still passes, in every phrasing the prompt advertises.
        for text in ("I'm stuck on the migration and need a decision.",
                     "I am stuck — the deploy needs a credential I don't have.",
                     "🛑 I need you to confirm before I drop the table.",
                     "I'm about to do something irreversible."):
            v4 = locutus._altitude_verdict(db, text)
            check(f"distress passes: {text[:38]}…",
                  v4["bypass"] == "obligated_signal")
    finally:
        os.remove(path)


# ── 4. The fire lane has real, narrow callers ──────────────────────────────

def test_urgency_for():
    print("urgency_for: the narrow fire class:")
    check("🛑 blocked/need-you stays routine",
          locutus.urgency_for("🛑 I need you to pick a database.") == "routine")
    check("ordinary report stays routine",
          locutus.urgency_for("The audit finished with 18 findings.") == "routine")
    check("emergency fires",
          locutus.urgency_for("🚨 emergency: the production DB is filling up.") == "fire")
    # Contract changed 2026-09-22: fire was inferred from "emergency" /
    # "irreversible" anywhere in the body, which fired on "no emergency" and
    # on post-mortems. It is now an explicit leading 🚨, nothing else.
    check("body words alone never fire",
          locutus.urgency_for("About to do something irreversible — "
                              "dropping the archive table.") == "routine")
    check("the same message, led with 🚨, fires",
          locutus.urgency_for("🚨 About to do something irreversible — "
                              "dropping the archive table.") == "fire")
    old = os.environ.get("LOCUTUS_FIRE_ENABLED")
    os.environ["LOCUTUS_FIRE_ENABLED"] = "off"
    try:
        check("kill switch disables the escalation",
              locutus.urgency_for("🚨 emergency") == "routine")
    finally:
        if old is None:
            os.environ.pop("LOCUTUS_FIRE_ENABLED", None)
        else:
            os.environ["LOCUTUS_FIRE_ENABLED"] = old


def test_fire_bypasses_the_door():
    print("fire: bypasses a shut door end to end:")
    db, path = make_db()
    mx = MockMatrix()
    try:
        until = next_local_hour(locutus.now_utc(), TZ, 9).strftime("%Y-%m-%d %H:%M:%S")
        db.set_dnd_until(until)
        msg = "🚨 emergency: the disk is full and writes are failing."
        r = locutus.deliver(db, mx, msg, urgency=locutus.urgency_for(msg))
        check("fire sent through a shut door", r.get("sent") is True)
        routine = "Weekly numbers are ready whenever you want them."
        r2 = locutus.deliver(db, mx, routine,
                             urgency=locutus.urgency_for(routine))
        check("routine still held behind the same door",
              r2.get("held") is True)
    finally:
        os.remove(path)


# ── 5. Storage vs render separator ─────────────────────────────────────────

def test_separator_does_not_split_content():
    print("draft: a markdown rule inside content is not an item boundary:")
    db, path = make_db()
    try:
        with gate_mode("enforce"):
            report = ("Weekly report: the retrieval layer audit surfaced "
                      "eighteen distinct findings across caching and query "
                      "duplication.\n\n---\n\nSecond half: latency "
                      "measurements for every pipeline module are attached.")
            db.append_pending_draft(report, separator=locutus.DRAFT_SEP)
            held = db.get_pending_draft()
            check("the whole report is ONE item",
                  len(held.split(locutus.DRAFT_SEP)) == 1)

            revision = ("Weekly report: the retrieval layer audit surfaced "
                        "nineteen distinct findings across caching and query "
                        "duplication, one critical.")
            locutus._collapse_into_draft(db, revision)
            after = db.get_pending_draft()
            check("the report's second half is not orphaned",
                  "latency measurements" in after)
            check("the original first half was not silently replaced",
                  "eighteen distinct findings" in after)
    finally:
        os.remove(path)


def test_render_draft():
    print("render_draft: storage form → what Jason reads:")
    joined = "first item" + locutus.DRAFT_SEP + "second item"
    rendered = locutus.render_draft(joined)
    check("control character never reaches Jason", "\x1e" not in rendered)
    check("renders as a horizontal rule",
          rendered == "first item\n\n---\n\nsecond item")
    legacy = "old item\n\n---\n\nother old item"
    check("legacy drafts pass through untouched",
          locutus.render_draft(legacy) == legacy)

    db, path = make_db()
    mx = MockMatrix()
    try:
        db.append_pending_draft("first item", separator=locutus.DRAFT_SEP)
        db.append_pending_draft("second item", separator=locutus.DRAFT_SEP)
        locutus.commit_pending(db, mx, force=True)
        check("flushed message is rendered", len(mx.sent) == 1
              and "\x1e" not in mx.sent[0] and "---" in mx.sent[0])
        recent = db.get_recent_messages(limit=1)
        check("what we saved is what he saw",
              recent and "\x1e" not in (recent[0]["content"] or ""))
    finally:
        os.remove(path)


def test_read_tool_renders():
    print("read_pending_draft: the model reads what Jason reads:")
    db, path = make_db()
    try:
        db.append_pending_draft("alpha item", separator=locutus.DRAFT_SEP)
        db.append_pending_draft("beta item", separator=locutus.DRAFT_SEP)
        tools = locutus.make_draft_tools(db)
        out = json.loads(tools["read_pending_draft"]())
        check("no control character in the tool result",
              "\x1e" not in out["content"])
        check("both items visible",
              "alpha item" in out["content"] and "beta item" in out["content"])
    finally:
        os.remove(path)


# ── 6. Availability horizons (spec §4.5 `until`) ───────────────────────────

def test_availability_until():
    print("set_availability: the spec's `until` horizon:")
    db, path = make_db()
    try:
        tool = locutus.make_set_availability_tool(db)

        r = json.loads(tool("unavailable"))
        check("no horizon → next-9am default (unchanged)", r["ok"] is True)
        default_until = db.get_dnd_until()
        db.clear_availability()

        # A weekday at least two local days out. A fixed "friday" failed
        # every Thursday: there, Friday 9am IS the next-9am default. UTC+3
        # days is 2-4 days ahead in any zone, so the check below always has
        # a real gap to find.
        far_day = (datetime.now(timezone.utc)
                   + timedelta(days=3)).strftime("%A").lower()
        r = json.loads(tool("unavailable", far_day))
        check(f"'offline until {far_day}' is honoured", r["ok"] is True)
        weekday_until = db.get_dnd_until()
        check("...and lands well beyond the next morning",
              weekday_until > default_until)
        db.clear_availability()

        r = json.loads(tool("unavailable", "3d"))
        check("duration horizon accepted", r["ok"] is True)
        three_days = db.get_dnd_until()
        check("3d is further out than overnight", three_days > default_until)
        db.clear_availability()

        r = json.loads(tool("available", "2h"))
        check("short horizon on 'available'", r["ok"] is True
              and "notes" not in r)
        db.clear_availability()

        r = json.loads(tool("unavailable", "next march"))
        check("unparseable horizon still sets a hold", r["ok"] is True)
        check("...and says it fell back", "notes" in r
              and "Could not use the horizon" in r["notes"][0])
        db.clear_availability()

        r = json.loads(tool("unavailable", "400d"))
        check("absurd horizon is capped, not honoured", r["ok"] is True
              and any("capped" in n for n in r.get("notes", [])))
        capped = db.get_dnd_until()
        ceiling = (locutus.now_utc()
                   + timedelta(days=locutus.MAX_AVAILABILITY_DAYS + 1)
                   ).strftime("%Y-%m-%d %H:%M:%S")
        check("...so the override always self-heals", capped < ceiling)
        db.clear_availability()

        r = json.loads(tool("nonsense"))
        check("unknown state still rejected", r["ok"] is False)
    finally:
        os.remove(path)


def test_parse_until_units():
    print("_parse_until: the accepted vocabulary:")
    now = datetime(2026, 6, 4, 21, 0, tzinfo=timezone.utc)   # Thu 14:00 LA
    cases = [
        ("2h", timedelta(hours=2)),
        ("45m", timedelta(minutes=45)),
        ("3d", timedelta(days=3)),
    ]
    for raw, delta in cases:
        got, err = locutus._parse_until(raw, now, TZ)
        check(f"'{raw}' → +{delta}", err is None and got == now + delta)

    got, err = locutus._parse_until("friday", now, TZ)
    check("'friday' resolves to the coming Friday morning",
          err is None and got is not None and got > now
          and (got - now) < timedelta(days=2))

    got, err = locutus._parse_until("until friday", now, TZ)
    check("a leading 'until ' is tolerated", err is None and got is not None)

    got, err = locutus._parse_until("3pm", now, TZ)
    check("'3pm' is the next 3pm local",
          err is None and got is not None and got > now)

    got, err = locutus._parse_until("2026-09-30", now, TZ)
    check("an ISO date parses", err is None and got is not None)

    got, err = locutus._parse_until("sometime later", now, TZ)
    check("nonsense reports an error instead of guessing",
          got is None and err is not None)

    got, err = locutus._parse_until(None, now, TZ)
    check("None means 'use the default'", got is None and err is None)


# ── 7. Two holes the door fix made reachable ──────────────────────────────

def test_active_conversation_needs_topical_relevance():
    print("altitude: the conversation window is not a blanket exemption:")
    db, path = make_db()
    mx = MockMatrix()
    try:
        with gate_mode("enforce"):
            # He asked about drift flags → the answer mentioning drift flags
            # must reach him. This is the bypass's whole reason to exist.
            db.save_message("jason", "what happened with the drift flags?")
            v = locutus._altitude_verdict(db, HOUSEKEEPING)
            check("an on-topic answer still bypasses",
                  v["bypass"] == "active_conversation")

            # Now he is asking about something else entirely. The same
            # post-mortem must not ride his conversation through the gate —
            # and since an active conversation now also opens the DOOR,
            # riding it would mean reaching him at 01:10, not merely being
            # held until morning.
            db2, path2 = make_db()
            try:
                db2.save_message(
                    "jason", "still awake — how did the caching benchmark "
                             "come out?")
                v2 = locutus._altitude_verdict(db2, HOUSEKEEPING)
                check("an off-topic post-mortem does NOT ride the window",
                      v2["housekeeping"] is True and v2["bypass"] is None)
                r = locutus.deliver(db2, mx, HOUSEKEEPING)
                check("...and is refused rather than sent",
                      r.get("refused") == "housekeeping_altitude")
                check("nothing reached Jason", mx.sent == [])
            finally:
                os.remove(path2)

            # A message too short to judge stays permissive — the same
            # direction the bare window chose.
            db3, path3 = make_db()
            try:
                db3.save_message("jason", "ok")
                v3 = locutus._altitude_verdict(db3, HOUSEKEEPING)
                check("an unjudgeable 'ok' stays permissive",
                      v3["bypass"] == "active_conversation")
            finally:
                os.remove(path3)
    finally:
        os.remove(path)


def test_fire_does_not_dump_the_held_draft():
    print("fire: an emergency through a shut door carries only itself:")
    db, path = make_db()
    mx = MockMatrix()
    try:
        db.set_dnd_until("2099-01-01 00:00:00")
        locutus.deliver(db, mx, "Routine: the nightly backup completed.")
        locutus.deliver(db, mx, "Routine: docs rebuilt without warnings.")
        check("both held", mx.sent == [] and db.get_pending_draft() is not None)

        msg = "🚨 emergency: the data volume is at 99% and writes will fail."
        r = locutus.deliver(db, mx, msg, urgency=locutus.urgency_for(msg))
        check("the emergency got through", r.get("sent") is True)
        check("it arrived ALONE", len(mx.sent) == 1 and mx.sent[0] == msg)
        check("no routine content was stapled to it",
              "nightly backup" not in mx.sent[0])
        held = db.get_pending_draft() or ""
        check("the routine content is still held for morning",
              "nightly backup" in held and "docs rebuilt" in held)
    finally:
        os.remove(path)


def main():
    test_door_active_conversation()
    test_door_honours_explicit_clock()
    test_reply_at_night_reaches_jason()
    test_draft_survives_failed_send()
    test_commit_pending_retains_on_failure()
    test_obligated_requires_first_person()
    test_urgency_for()
    test_fire_bypasses_the_door()
    test_separator_does_not_split_content()
    test_render_draft()
    test_read_tool_renders()
    test_availability_until()
    test_parse_until_units()
    test_active_conversation_needs_topical_relevance()
    test_fire_does_not_dump_the_held_draft()
    print(f"\n{_passed} passed, {_failed} failed")
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
