"""Tests for the 2026-09-22 second-opinion pass on Locutus (OPEN_ITEMS #50).

The first pass (#49) shipped with a green suite and four defects, every one
of them invisible to a test that builds its state by hand and calls one
function — the CLAUDE.md rule "registration is not reachability":

1. The awaiting_human floor was dead in production. The main loop resets
   the project to 'active' BEFORE the inbound call and mutates the root in
   place; the unit test passed because it handed in the pre-reset state.
2. `fire` was inferred from body words ("irreversible", "emergency") and
   skipped every gate, so a post-mortem reached Jason through an explicit
   DND at night. The distress list had the same bare-word hole.
3. Availability / timezone / preference statements stopped reaching the
   brainstormer — the only seat holding the tools that act on them.
4. A chat reply could be held (by dedup for an hour; by a DND Jason set
   before writing again), and `inbound` counted "held" as answered.

So this file checks POSITION and COMPOSITION, not presence: the order of
statements in the real loop, the real reset helper feeding the real router,
and a full evening replayed through the real modules. Only the model is
fake. Run: python3 test_locutus_reachability.py
"""
import ast
import os
import json
import tempfile
import contextlib
import typing
from types import SimpleNamespace

import locutus
import rate_limiter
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


class FakeClient:
    def __init__(self, content=""):
        self.content = content
        self.calls = []
        outer = self

        class _Completions:
            def create(self, **kw):
                outer.calls.append(kw)
                msg = SimpleNamespace(content=outer.content)
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

        self.chat = SimpleNamespace(completions=_Completions())


class _Limiter:
    @contextlib.contextmanager
    def request_slot(self, label="", model=None):
        yield


rate_limiter.get_rate_limiter = lambda: _Limiter()


def chat(reply):
    return FakeClient(json.dumps({"route": "chat", "reply": reply,
                                  "kind": "question", "urgency": "routine"}))


@contextlib.contextmanager
def fresh_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db = MiniDatabase(path)
    db.set_jason_timezone("UTC")
    old = os.environ.get("LEVIATHAN_SALIENCE_GATE")
    os.environ["LEVIATHAN_SALIENCE_GATE"] = "enforce"
    try:
        yield db
    finally:
        if old is None:
            os.environ.pop("LEVIATHAN_SALIENCE_GATE", None)
        else:
            os.environ["LEVIATHAN_SALIENCE_GATE"] = old
        os.remove(path)


def _main_fn():
    src = open("run_cognitive.py", encoding="utf-8").read()
    tree = ast.parse(src)
    return next(n for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name == "main")


HOUSEKEEPING = ("Post-mortem: the reactivation cap is irreversible once hit, "
                "and the drift flags were cleared in the structural pass.")


# ── 1. The awaiting_human floor is reachable ───────────────────────────────

def test_loop_passes_the_pre_reset_flag():
    print("1 · loop position: the flag is captured before the reset destroys it:")
    main = _main_fn()
    assigns = [n for n in ast.walk(main) if isinstance(n, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "was_awaiting_human"
                       for t in n.targets)]
    check("exactly one binding of was_awaiting_human in main()",
          len(assigns) == 1)
    bound_from_helper = (
        assigns and isinstance(assigns[0].value, ast.Call)
        and getattr(assigns[0].value.func, "id", "") == "_reset_awaiting_human")
    check("...bound from _reset_awaiting_human (the one place that knows)",
          bool(bound_from_helper))

    inbound_calls = [
        n for n in ast.walk(main) if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute) and n.func.attr == "inbound"
        and getattr(n.func.value, "id", "") == "locutus"]
    check("exactly one locutus.inbound call in main()", len(inbound_calls) == 1)
    kw = {k.arg: k.value for k in inbound_calls[0].keywords} if inbound_calls else {}
    check("inbound receives awaiting_human=was_awaiting_human",
          isinstance(kw.get("awaiting_human"), ast.Name)
          and kw["awaiting_human"].id == "was_awaiting_human")
    check("the binding comes BEFORE the call",
          bool(assigns and inbound_calls)
          and assigns[0].lineno < inbound_calls[0].lineno)

    # Nobody re-adds an inline reset of the root's status in the loop body —
    # a second reset site ahead of the capture would reopen the hole.
    inline = [n for n in ast.walk(main) if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Subscript)
                      and getattr(t.value, "id", "") == "active_root"
                      for t in n.targets)]
    check("no inline active_root[...] = ... writes left in main()",
          inline == [])


def test_real_reset_feeds_real_router():
    print("1 · composition: the real reset helper feeding the real router:")
    import run_cognitive as rc
    with fresh_db() as db:
        db.create_task("task_root0001", goal="Ship the cache")
        db.update_task_status("task_root0001", "awaiting_human")
        db.save_message("system", "🛑 I need you to pick: Redis or in-process?")
        db.save_message("jason", "yes")
        root = db.get_active_root_task()
        unread = db.get_unread_messages()
        check("fixture: root is awaiting_human",
              root and root["status"] == "awaiting_human")

        was = rc._reset_awaiting_human(db, root, unread)
        check("helper reports it WAS awaiting", was is True)
        check("...and the reset rewrote the dict in place (the trap)",
              root["status"] == "active")

        client = chat("Great, thanks!")
        mx = MockMatrix()
        r = locutus.inbound(db, mx, unread, root_task=root, client=client,
                            awaiting_human=was)
        check("bare 'yes' escalates as work", r["route"] == "work")
        check("...decided with NO model call", client.calls == [])
        check("...and nothing chatty was sent", mx.sent == [])

        # Control: exactly what the loop did before this fix — the router
        # sees only the post-reset dict. The model is consulted and its
        # "chat" verdict stands, eating the answer.
        client2 = chat("Great, thanks!")
        r2 = locutus.inbound(db, MockMatrix(), unread, root_task=root,
                             client=client2)
        check("control: without the flag the model decides (the old bug)",
              len(client2.calls) == 1 and r2["route"] == "conversational")

        check("helper is a no-op without messages",
              rc._reset_awaiting_human(db, {"id": "x", "status":
                                            "awaiting_human"}, []) is False)


# ── 2. fire is explicit, and checked ───────────────────────────────────────

def test_fire_is_explicit():
    print("2 · urgency_for: only a leading 🚨, never body words:")
    for text in (HOUSEKEEPING,
                 "Quick update — no emergency, the nightly backup finished.",
                 "I won't do anything irreversible without asking you first.",
                 "🛑 I need you to pick a database."):
        check(f"routine: {text[:44]}…", locutus.urgency_for(text) == "routine")
    check("leading 🚨 fires",
          locutus.urgency_for("🚨 Writes are failing on the data volume.") == "fire")
    check("🛑 prefix then 🚨 fires (the needs_human shape)",
          locutus.urgency_for("🛑 🚨 About to drop the archive table.") == "fire")
    check("a 🚨 later in the text does not",
          locutus.urgency_for("Status fine. 🚨 was a false alarm.") == "routine")


def test_probe_case_no_longer_wakes_jason():
    print("2 · the probe case: a post-mortem through an explicit DND at night:")
    with fresh_db() as db:
        mx = MockMatrix()
        db.set_dnd_until("2099-01-01 00:00:00")
        r = locutus.deliver(db, mx, HOUSEKEEPING,
                            urgency=locutus.urgency_for(HOUSEKEEPING))
        check("not sent", r.get("sent") is not True and mx.sent == [])
        check("refused as housekeeping (bare 'irreversible' no longer "
              "counts as distress)", r.get("refused") == "housekeeping_altitude")


def test_fire_downgrade():
    print("2 · a 🚨 on housekeeping is downgraded, never eaten:")
    with fresh_db() as db:
        mx = MockMatrix()
        db.set_dnd_until("2099-01-01 00:00:00")
        r = locutus.deliver(db, mx, "🚨 " + HOUSEKEEPING, urgency="fire")
        check("plain 🚨 post-mortem: downgraded and refused",
              r.get("downgraded_from_fire") and r.get("refused")
              and mx.sent == [])

        needs = "🛑 🚨 " + HOUSEKEEPING
        r = locutus.deliver(db, mx, needs, urgency=locutus.urgency_for(needs))
        check("🛑 needs_human version: downgraded but HELD, not refused (#19)",
              r.get("downgraded_from_fire") and r.get("held") is True)
        held = db.get_pending_draft() or ""
        check("held without the 🚨 (not dressed as an emergency at 9am)",
              "🚨" not in held and held.startswith("🛑"))

        real = "🚨 Writes are failing: the data volume is at 99%."
        r = locutus.deliver(db, mx, real, urgency=locutus.urgency_for(real))
        check("a genuine fire still goes through the DND, alone",
              r.get("sent") is True and mx.sent == [real])


def test_obligated_needs_a_real_claim():
    print("2 · distress patterns need an actual first-person claim:")
    cases = [
        ("I'm about to do something irreversible to the archive.", True),
        ("I am going to run an irreversible migration unless you stop me.", True),
        ("I'm not going to do anything irreversible.", False),
        ("The reactivation cap is irreversible once hit.", False),
        ("This is an emergency: writes are failing.", True),
        ("This is not an emergency.", False),
        ("No emergency, just an update.", False),
        ("🛑 I need you to confirm.", True),
        ("I don't need you to do anything tonight.", False),
    ]
    for text, want in cases:
        check(f"{'obligated' if want else 'not obligated'}: {text[:40]}",
              locutus._is_obligated(text) is want)


# ── 3. state-changing statements reach the tools ───────────────────────────

STATE_CHANGING = [
    "going to bed, night!",
    "night",
    "in meetings till 3",
    "offline until friday",
    "I'm in Tokyo this week",
    "up late, keep talking",
    "back online",
    "I prefer Postgres for this kind of thing",
    "from now on send reports in the morning",
    "btw my timezone changed",
]


def test_state_changing_statements_escalate():
    print("3 · availability / location / preference escalate even if the "
          "model says chat:")
    with fresh_db() as db:
        for text in STATE_CHANGING:
            mx = MockMatrix()
            r = locutus.inbound(db, mx, [{"content": text}],
                                client=chat("Enjoy!"))
            markers = (r.get("packet") or {}).get("routing_meta", {}).get(
                "floor_markers", [])
            check(f"escalates: {text!r}",
                  r["route"] == "work" and mx.sent == [] and markers)
        for text in ("morning!", "hi", "nice, thanks", "haha", "cool"):
            check(f"greeting untouched: {text!r}",
                  locutus._work_floor_markers(text) == [])
    check("router prompt forbids acknowledging what it can't record",
          "Never reply 'noted'" in locutus._INBOUND_SYSTEM)


def test_tools_reachable_where_escalation_lands():
    print("3 · reachability: the escalation target actually holds the tools:")
    main = _main_fn()
    runner = next(
        (n for n in ast.walk(main) if isinstance(n, ast.Call)
         and getattr(n.func, "id", "") == "AgentRunner"
         and any(k.arg == "role" and getattr(k.value, "value", "") ==
                 "brainstormer" for k in n.keywords)), None)
    tools = next((k.value for k in runner.keywords if k.arg == "tools"),
                 None) if runner else None
    keys = {getattr(k, "value", None) for k in getattr(tools, "keys", [])}
    check("set_availability in the brainstormer's constructor tools",
          "set_availability" in keys)
    check("set_jason_timezone in the brainstormer's constructor tools",
          "set_jason_timezone" in keys)
    import agents
    actions = typing.get_args(
        agents.BrainstormerAction.model_fields["action"].annotation)
    check("both are actions the brainstormer may emit",
          "set_availability" in actions and "set_jason_timezone" in actions)
    import yaml
    with open("prompts/brainstormer.yaml", encoding="utf-8") as fh:
        prompt = yaml.safe_load(fh)["system_prompt"]
    check("the brainstormer is told to ACT on escalated availability",
          "When one of" in prompt and "ACT on it" in prompt)


# ── 4. a reply is never silently held ──────────────────────────────────────

def test_reply_not_held_by_dedup():
    print("4 · the probe case: an honest answer that repeats an earlier send:")
    with fresh_db() as db:
        mx = MockMatrix()
        db.set_available_until("2099-01-01 00:00:00")
        earlier = ("The caching benchmark finished: p99 latency is 82ms, "
                   "comfortably under the 100ms target, and wiring it into "
                   "the read path is next.")
        locutus.deliver(db, mx, earlier)
        db.save_message("jason", "hey, anything new today?")
        reply = ("The caching benchmark finished: p99 latency is 82ms, "
                 "comfortably under the 100ms target; wiring it into the "
                 "read path is next.")
        r = locutus.inbound(db, mx, [{"content": "hey, anything new today?"}],
                            client=chat(reply))
        check("answered, not held", r["route"] == "conversational"
              and r["sent"] is True and mx.sent[-1] == reply)

        # A non-reply with the same text is still collapsed — dedup itself
        # is intact, it just no longer applies to answers.
        r2 = locutus.deliver(db, mx, reply)
        check("dedup still collapses a non-reply repeat",
              r2.get("reason") == "similar_to_recent_send")


def test_reply_passes_a_dnd_he_set_before_writing():
    print("4 · the hold notice's promise, kept:")
    with fresh_db() as db:
        mx = MockMatrix()
        db.save_message("jason", "going to bed")
        tool = locutus.make_set_availability_tool(db, mx)
        tool("unavailable")
        check("notice promises answers", "I'll still answer" in mx.sent[-1])
        check("his 'going to bed' does NOT count as writing after the DND",
              locutus._wrote_since_dnd(db) is False)
        r = locutus.deliver(db, mx, "Night!", reply_to_jason=True)
        check("...so a late 'Night!' reply is held", r.get("held") is True)
        db.clear_pending_draft()

        # He comes back. Timestamps are second-resolution, so push the DND
        # write a second into the past rather than sleeping.
        with db._get_connection() as conn:
            conn.execute("UPDATE system_state SET updated_at = "
                         "datetime('now', '-5 seconds') "
                         "WHERE key = 'locutus_dnd_until'")
            conn.execute("UPDATE messages SET created_at = "
                         "datetime('now', '-10 seconds') WHERE sender='jason'")
            conn.commit()
        db.save_message("jason", "actually one more thing — what was the p99?")
        check("a message after the DND counts", locutus._wrote_since_dnd(db))

        db.append_pending_draft("Routine: docs rebuilt.",
                                separator=locutus.DRAFT_SEP)
        before = len(mx.sent)
        r = locutus.inbound(db, mx, [{"content": "what was the p99?"}],
                            client=chat("p99 landed at 82ms."))
        # inbound force-flushes the held draft first (§4.6), so count only
        # what the reply itself did.
        check("his answer arrives through the DND",
              r["route"] == "conversational" and r["sent"] is True
              and mx.sent[-1] == "p99 landed at 82ms.")
        check("the general stream still respects the DND",
              locutus.deliver(db, mx, "Routine: lint is clean.").get("held"))
        check("DND itself untouched", db.get_dnd_until() is not None)
        check("exactly the flush and the reply went out",
              len(mx.sent) - before == 2)


def test_held_reply_escalates():
    print("4 · a held reply is not an answer:")
    with fresh_db() as db:
        db.save_message("jason", "q?")
        db.set_dnd_until("2099-01-01 00:00:00")   # set after he wrote
        r = locutus.inbound(db, MockMatrix(), [{"content": "q?"}],
                            client=chat("An answer."))
        check("escalated instead of reported as answered",
              r["route"] == "escalate" and r["reason"] == "reply_undelivered")


def test_handler_reply_flag():
    print("4 · the brainstormer's conversational reply is marked too:")
    import handler
    seen = {}
    orig = locutus.deliver

    # Mirrors deliver()'s signature; rewritable was added 2026-09-23 (#62).
    def spy(db, matrix, text, urgency="routine", reply_to_jason=False,
            rewritable=True):
        seen["reply_to_jason"] = reply_to_jason
        seen["rewritable"] = rewritable
        return {"ok": True, "sent": True}

    locutus.deliver = spy
    try:
        with fresh_db() as db:
            out = SimpleNamespace(conversational_reply="Morning — all quiet.")
            handler._handle_idle_ack(out, db, MockMatrix(), None, None, None,
                                     None)
    finally:
        locutus.deliver = orig
    check("idle_ack conversational_reply → reply_to_jason=True",
          seen.get("reply_to_jason") is True)
    check("...and it is model text, so not marked as code-written",
          seen.get("rewritable") is True)


# ── The evening, end to end ─────────────────────────────────────────────────

def test_evening_replay():
    print("replay: one evening through the real modules (model faked):")
    with fresh_db() as db:
        mx = MockMatrix()
        db.set_dnd_until("2099-01-01 00:00:00")          # asleep, explicitly
        locutus.deliver(db, mx, "Routine: benchmark done, p99 82ms.")
        check("routine held while he sleeps", mx.sent == [])

        r = locutus.deliver(db, mx, HOUSEKEEPING,
                            urgency=locutus.urgency_for(HOUSEKEEPING))
        check("post-mortem with 'irreversible' does not wake him",
              mx.sent == [] and r.get("sent") is not True)

        db.clear_availability()
        db.save_message("jason", "offline until friday")
        r = locutus.inbound(db, mx, [{"content": "offline until friday"}],
                            client=chat("Enjoy the time off!"))
        check("'offline until friday' escalates instead of 'Enjoy!'",
              r["route"] == "work"
              and "Enjoy the time off!" not in mx.sent)
        # The brainstormer, which now actually sees it, uses its tool:
        locutus.make_set_availability_tool(db)("unavailable", "friday")
        check("...and the DND it sets runs to Friday",
              db.get_dnd_until() is not None)

        emergency = "🚨 Writes are failing: the data volume is at 99%."
        locutus.deliver(db, mx, emergency,
                        urgency=locutus.urgency_for(emergency))
        check("a real emergency still reaches him, alone",
              mx.sent[-1] == emergency)


def main():
    test_loop_passes_the_pre_reset_flag()
    test_real_reset_feeds_real_router()
    test_fire_is_explicit()
    test_probe_case_no_longer_wakes_jason()
    test_fire_downgrade()
    test_obligated_needs_a_real_claim()
    test_state_changing_statements_escalate()
    test_tools_reachable_where_escalation_lands()
    test_reply_not_held_by_dedup()
    test_reply_passes_a_dnd_he_set_before_writing()
    test_held_reply_escalates()
    test_handler_reply_flag()
    test_evening_replay()
    print(f"\n{_passed} passed, {_failed} failed")
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
