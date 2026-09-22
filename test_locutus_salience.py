"""Tests for Locutus Phase 2 — salience-as-code + draft read/rewrite tools
(OPEN_ITEMS #6 + #17; LOCUTUS_SPEC §3 altitude/dedup contract, §57 item 7).

Deterministic core only (no LLM): the altitude classifier and its bypasses
(obligated signals, fire, active conversation), the enforce/warn/off knob,
dedup collapse into the living draft with the flush-hold, closed-door stash
collapse (similar held item replaced, not duplicated), the draft tools, and
the new db draft accessors. Run: python3 test_locutus_salience.py
"""
import os
import json
import tempfile
import contextlib

import locutus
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


@contextlib.contextmanager
def gate_mode(mode):
    old = os.environ.get("LEVIATHAN_SALIENCE_GATE")
    os.environ["LEVIATHAN_SALIENCE_GATE"] = mode
    try:
        yield
    finally:
        if old is None:
            del os.environ["LEVIATHAN_SALIENCE_GATE"]
        else:
            os.environ["LEVIATHAN_SALIENCE_GATE"] = old


FAR_FUTURE = "2099-01-01 00:00:00"
PAST = "2000-01-01 00:00:00"

# Housekeeping by construction: two distinct marker categories, no
# obligated phrasing. The 618486 shape (a post-mortem summary).
HOUSEKEEPING = ("Post-mortem summary: the reactivation of the goal was "
                "capped after repeated attempts and the drift flags were "
                "cleared during the structural pass overnight.")

# One marker only — a legitimate report may mention one mechanics word.
ONE_MARKER = ("Report: I finished the decomposition of the audit work and "
              "the first three findings are written up for your review "
              "with concrete recommendations attached.")

# Long enough to clear the dedup min-word floor; distinctive vocabulary.
REPORT_A = ("Performance audit report: the retrieval layer shows eighteen "
            "distinct findings, three critical, covering caching latency "
            "and duplicate query patterns across the pipeline modules.")
REPORT_A2 = ("Performance audit report: the retrieval layer shows eighteen "
             "distinct findings, three critical, covering caching latency "
             "and duplicate query patterns across most pipeline modules "
             "reviewed today.")
REPORT_B = ("Career planning note: the conference deadline calendar for "
            "autumn submissions lists four venues whose topics match the "
            "current research direction and thesis framing well.")


def test_altitude_classifier():
    print("altitude classifier (mechanical, §57 contract):")
    check("two markers → housekeeping",
          len(locutus._housekeeping_markers(HOUSEKEEPING)) >= 2)
    check("one marker → not enough",
          len(locutus._housekeeping_markers(ONE_MARKER)) == 1)
    check("clean report → no markers",
          locutus._housekeeping_markers(REPORT_B) == [])
    check("log tag matched case-sensitively",
          "internal log tags" in locutus._housekeeping_markers(
              "⛔ [DONE_GATE] refused a close on the goal"))
    check("markdown link is NOT a log tag",
          locutus._housekeeping_markers("see [the docs](http://x) here") == [])
    check("3+ distinct ids count once",
          locutus._housekeeping_markers(
              "chain goal_d7dec3bd → goal_11bdd6e5 → goal_dc072e53")
          == ["internal ids (3+ distinct)"])
    check("two ids don't count",
          locutus._housekeeping_markers(
              "edge goal_d7dec3bd → goal_11bdd6e5 added") == [])
    check("obligated: 🛑", locutus._is_obligated("🛑 need a decision"))
    check("obligated: stuck", locutus._is_obligated("I am stuck on the env"))
    check("obligated: irreversible",
          locutus._is_obligated("about to do something irreversible"))
    check("not obligated: plain report",
          not locutus._is_obligated(REPORT_B))


def test_altitude_gate_enforce():
    print("deliver() altitude gate — enforce:")
    db, path = make_db()
    mx = MockMatrix()
    try:
        db.set_available_until(FAR_FUTURE)  # door open regardless of clock
        with gate_mode("enforce"):
            r = locutus.deliver(db, mx, HOUSEKEEPING, urgency="routine")
            check("housekeeping refused", r.get("refused") == "housekeeping_altitude")
            check("nothing sent", mx.sent == [])
            check("nothing stashed either", db.get_pending_draft() is None)
            check("hint names the contract", "housekeeping" in (r.get("hint") or ""))

            r = locutus.deliver(db, mx, ONE_MARKER, urgency="routine")
            check("single marker passes", r.get("sent") is True)

            mx.sent.clear()
            r = locutus.deliver(db, mx, "🛑 stuck: reactivation post-mortem "
                                        "needs your call on the drift flags",
                                urgency="routine")
            check("obligated signal passes despite markers",
                  r.get("sent") is True)

            # Contract changed 2026-09-22: this asserted that ANY fire
            # bypassed the gate — including this post-mortem. Combined with
            # fire being inferred from words like "irreversible", that let
            # housekeeping reach Jason through an explicit DND at night.
            # Fire is now a request: a 🚨 on housekeeping content is
            # downgraded to routine, loses its marker, and is then judged
            # like anything else — here, refused.
            mx.sent.clear()
            r = locutus.deliver(db, mx, "🚨 " + HOUSEKEEPING, urgency="fire")
            check("fire on housekeeping is downgraded",
                  bool(r.get("downgraded_from_fire")))
            check("...and then refused like any post-mortem",
                  r.get("refused") == "housekeeping_altitude"
                  and mx.sent == [])

            mx.sent.clear()
            real = ("🚨 The data volume is at 99% and writes will start "
                    "failing within the hour.")
            r = locutus.deliver(db, mx, real, urgency="fire")
            check("a genuine fire still bypasses the gate",
                  r.get("sent") is True and mx.sent == [real])

            # Active conversation: Jason just messaged → his own answers
            # must not be gated away from him.
            mx.sent.clear()
            db.save_message("jason", "what happened with the drift flags?")
            r = locutus.deliver(db, mx, HOUSEKEEPING, urgency="routine")
            check("active conversation bypasses the gate",
                  r.get("sent") is True)
    finally:
        os.remove(path)


def test_altitude_gate_warn_off():
    print("deliver() altitude gate — warn / off:")
    for mode in ("warn", "off"):
        db, path = make_db()
        mx = MockMatrix()
        try:
            db.set_available_until(FAR_FUTURE)
            with gate_mode(mode):
                r = locutus.deliver(db, mx, HOUSEKEEPING, urgency="routine")
                check(f"{mode}: housekeeping still sends", r.get("sent") is True)
        finally:
            os.remove(path)


def test_dedup_collapse():
    print("deliver() dedup — similar send collapses into the draft:")
    db, path = make_db()
    mx = MockMatrix()
    try:
        db.set_available_until(FAR_FUTURE)
        with gate_mode("enforce"):
            r = locutus.deliver(db, mx, REPORT_A, urgency="routine")
            check("first report sends", r.get("sent") is True and len(mx.sent) == 1)

            r = locutus.deliver(db, mx, REPORT_A2, urgency="routine")
            check("similar report NOT re-sent", r.get("sent") is False)
            check("collapsed into draft", r.get("held") is True
                  and db.get_pending_draft() == REPORT_A2)
            check("flush-hold set", db.get_draft_hold_until() is not None)
            check("result names the similar send",
                  (r.get("similar_to") or {}).get("similarity", 0) >= 0.6)

            check("commit under hold does nothing",
                  locutus.commit_pending(db, mx, force=False) is False)
            check("still one outbound message", len(mx.sent) == 1)

            check("force flushes through the hold",
                  locutus.commit_pending(db, mx, force=True) is True)
            check("draft delivered", len(mx.sent) == 2 and REPORT_A2 in mx.sent[1])
            check("hold cleared with the draft",
                  db.get_draft_hold_until() is None)

            # Expired hold: flush proceeds without force.
            r = locutus.deliver(db, mx, REPORT_A, urgency="routine")
            check("similar again → held again", r.get("sent") is False)
            db.set_draft_hold_until(PAST)
            check("expired hold flushes on the poll",
                  locutus.commit_pending(db, mx, force=False) is True)

            # A genuinely new send is unaffected (and there is no draft now).
            mx.sent.clear()
            r = locutus.deliver(db, mx, REPORT_B, urgency="routine")
            check("dissimilar report sends normally",
                  r.get("sent") is True and len(mx.sent) == 1)

            # Short conversational acks never dedup (min-word floor).
            mx.sent.clear()
            locutus.deliver(db, mx, "On it.", urgency="routine")
            locutus.deliver(db, mx, "On it.", urgency="routine")
            check("short acks exempt from dedup", len(mx.sent) == 2)
    finally:
        os.remove(path)


def test_dedup_warn_and_conversation():
    print("deliver() dedup — warn mode + active conversation:")
    db, path = make_db()
    mx = MockMatrix()
    try:
        db.set_available_until(FAR_FUTURE)
        with gate_mode("warn"):
            locutus.deliver(db, mx, REPORT_A, urgency="routine")
            r = locutus.deliver(db, mx, REPORT_A2, urgency="routine")
            check("warn: similar still sends", r.get("sent") is True
                  and len(mx.sent) == 2)
        mx.sent.clear()
        with gate_mode("enforce"):
            db.save_message("jason", "send me the audit status again please")
            locutus.deliver(db, mx, REPORT_A, urgency="routine")
            r = locutus.deliver(db, mx, REPORT_A2, urgency="routine")
            check("active conversation: similar answer still sends",
                  r.get("sent") is True and len(mx.sent) == 2)
    finally:
        os.remove(path)


def test_closed_door_stash_collapse():
    print("closed-door stash — similar held item replaced, not queued:")
    db, path = make_db()
    mx = MockMatrix()
    try:
        db.set_dnd_until(FAR_FUTURE)  # door shut
        with gate_mode("enforce"):
            locutus.deliver(db, mx, REPORT_A, urgency="routine")
            locutus.deliver(db, mx, REPORT_A2, urgency="routine")
            draft = db.get_pending_draft()
            check("one living item, revised",
                  draft == REPORT_A2 and locutus.DRAFT_SEP not in draft)

            locutus.deliver(db, mx, REPORT_B, urgency="routine")
            draft = db.get_pending_draft()
            check("dissimilar item appends",
                  draft.count(locutus.DRAFT_SEP) == 1
                  and REPORT_A2 in draft and REPORT_B in draft)
            check("nothing sent through the shut door", mx.sent == [])
    finally:
        os.remove(path)


def test_draft_tools():
    print("draft read/rewrite tools (#17):")
    db, path = make_db()
    try:
        tools = locutus.make_draft_tools(db)
        read = tools["read_pending_draft"]
        rewrite = tools["rewrite_pending_draft"]

        r = json.loads(read())
        check("no draft → held false", r.get("held") is False)

        db.append_pending_draft("First held report about the audit results.")
        meta_before = db.get_pending_draft_meta()
        r = json.loads(read())
        check("read returns the full content",
              r.get("held") is True
              and r.get("content") == "First held report about the audit results."
              and r.get("chars") == meta_before["chars"])

        with gate_mode("enforce"):
            r = json.loads(rewrite("Refined report: audit results in three "
                                   "sentences, decision requested on scope."))
            check("rewrite ok", r.get("ok") is True)
            check("draft replaced",
                  db.get_pending_draft().startswith("Refined report"))
            meta_after = db.get_pending_draft_meta()
            check("created_at preserved (same held thing)",
                  meta_after["created_at"] == meta_before["created_at"])

            r = json.loads(rewrite(HOUSEKEEPING))
            check("housekeeping rewrite refused",
                  r.get("refused") == "housekeeping_altitude")
            check("draft unchanged after refusal",
                  db.get_pending_draft().startswith("Refined report"))

            r = json.loads(rewrite(None))
            check("None is an error, not a clear",
                  r.get("ok") is False and db.get_pending_draft() is not None)

            r = json.loads(rewrite(""))
            check("empty string clears deliberately",
                  r.get("cleared") is True and db.get_pending_draft() is None)

        # Hold state surfaces in read.
        db.append_pending_draft(REPORT_A)
        db.set_draft_hold_until(FAR_FUTURE)
        r = json.loads(read())
        check("active hold visible in read", r.get("hold_until") == FAR_FUTURE)
    finally:
        os.remove(path)


def test_db_layer():
    print("db draft accessors:")
    db, path = make_db()
    try:
        db.rewrite_pending_draft("created by rewrite")
        check("rewrite creates when absent",
              db.get_pending_draft() == "created by rewrite")
        db.rewrite_pending_draft("")
        check("empty rewrite clears", db.get_pending_draft() is None)

        db.append_pending_draft("something held")
        db.set_draft_hold_until(FAR_FUTURE)
        db.clear_pending_draft()
        check("clearing the draft clears the hold",
              db.get_draft_hold_until() is None)
    finally:
        os.remove(path)


def test_context_hold_surface():
    print("context section — dedup hold named as the door cause:")
    db, path = make_db()
    try:
        from context import ContextBuilder
        db.append_pending_draft(REPORT_A)
        db.set_draft_hold_until(FAR_FUTURE)
        m = ContextBuilder(db).build()
        key = m.resolve_section_name("Held outbound draft")
        body = m.sections[key]["content"] if key else ""
        check("hold named while active", "flush-hold" in body)
        check("tools named in the section", "rewrite_pending_draft" in body)

        db.set_draft_hold_until(PAST)
        db.set_dnd_until(FAR_FUTURE)
        m = ContextBuilder(db).build()
        key = m.resolve_section_name("Held outbound draft")
        body = m.sections[key]["content"] if key else ""
        check("expired hold ignored; DND wins", "availability override" in body)
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_altitude_classifier()
    test_altitude_gate_enforce()
    test_altitude_gate_warn_off()
    test_dedup_collapse()
    test_dedup_warn_and_conversation()
    test_closed_door_stash_collapse()
    test_draft_tools()
    test_db_layer()
    test_context_hold_surface()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
