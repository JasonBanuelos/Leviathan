"""Tests for LOCUTUS_SPEC Phase 2 — the inbound voice (§4.6).

`locutus.inbound` replaces `run_cognitive.classify_and_route`, which spent a
model call producing a one-word label and then discarded the message. What is
pinned here, all deterministic (the model is a fake client):

- Chat is answered by Locutus alone, through the door, with NO brainstormer
  cycle — the cost win the split exists for.
- Work escalates carrying the §4.6 packet: Jason's verbatim quote labelled as
  the specification, Locutus's read labelled advisory and explicitly losing to
  the quote.
- Every way the router can be wrong lands on 'escalate', because the fallback
  is a full brainstormer cycle that sees the messages — the behaviour this
  replaces, and never a lost request. The failure that must not exist is
  answering chattily and swallowing work (GROUNDING_AUDIT F3).

Run: python3 test_locutus_inbound.py
"""
import os
import json
import tempfile
import contextlib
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
    """Just enough of the OpenAI client surface for the inbound router."""

    def __init__(self, content="", exc=None):
        self.content = content
        self.exc = exc
        self.calls = []
        outer = self

        class _Completions:
            def create(self, **kw):
                outer.calls.append(kw)
                if outer.exc:
                    raise outer.exc
                msg = SimpleNamespace(content=outer.content)
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

        self.chat = SimpleNamespace(completions=_Completions())


class FakeLimiter:
    @contextlib.contextmanager
    def request_slot(self, label="", model=None):
        FakeLimiter.labels.append(label)
        yield


FakeLimiter.labels = []


@contextlib.contextmanager
def fake_limiter():
    orig = rate_limiter.get_rate_limiter
    FakeLimiter.labels = []
    rate_limiter.get_rate_limiter = lambda: FakeLimiter()
    try:
        yield
    finally:
        rate_limiter.get_rate_limiter = orig


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db = MiniDatabase(path)
    db.set_jason_timezone("America/Los_Angeles")
    return db, path


def msgs(*contents):
    return [{"content": c} for c in contents]


def routed_json(route="chat", reply="", framing="", kind="question",
                urgency="routine", goal=None):
    return json.dumps({"route": route, "reply": reply, "framing": framing,
                       "kind": kind, "urgency": urgency, "goal_touched": goal})


# ── The chat lane ──────────────────────────────────────────────────────────

def test_chat_answered_directly():
    print("chat: answered by Locutus, no brainstormer cycle:")
    db, path = make_db()
    mx = MockMatrix()
    client = FakeClient(routed_json(
        route="chat", reply="Morning — everything's running, nothing needs you."))
    try:
        with fake_limiter():
            r = locutus.inbound(db, mx, msgs("morning!"), client=client)
        check("routed conversational", r["route"] == "conversational")
        check("reply actually sent", r["sent"] is True and len(mx.sent) == 1)
        check("no packet built (nothing escalates)", "packet" not in r)
        check("exactly one model call", len(client.calls) == 1)
        check("paced through the shared limiter",
              FakeLimiter.labels == ["locutus_inbound"])
        check("the reply is recorded as a system message",
              any(m["sender"] == "system" for m in db.get_recent_messages(limit=5)))
    finally:
        os.remove(path)


def test_chat_with_no_reply_escalates():
    print("chat with an empty reply escalates rather than going silent:")
    db, path = make_db()
    mx = MockMatrix()
    client = FakeClient(routed_json(route="chat", reply="   "))
    try:
        with fake_limiter():
            r = locutus.inbound(db, mx, msgs("morning!"), client=client)
        check("escalated as work", r["route"] == "work")
        check("nothing sent", mx.sent == [])
    finally:
        os.remove(path)


def test_refused_reply_escalates():
    print("a reply the altitude gate refuses escalates, not drops:")
    db, path = make_db()
    mx = MockMatrix()
    # Locutus composes something that reads as internal housekeeping; the
    # gate refuses it, and Jason is left with nothing — so hand it on.
    client = FakeClient(routed_json(
        route="chat",
        reply=("Post-mortem: the reactivation was capped and the drift "
               "flags were cleared during the structural pass.")))
    try:
        old = os.environ.get("LEVIATHAN_SALIENCE_GATE")
        os.environ["LEVIATHAN_SALIENCE_GATE"] = "enforce"
        with fake_limiter():
            r = locutus.inbound(db, mx, msgs("what happened overnight?"),
                                client=client)
        check("escalated after the refusal", r["route"] == "escalate")
        check("reason names the undelivered reply",
              r["reason"] == "reply_undelivered")
        check("nothing sent", mx.sent == [])
    finally:
        if old is None:
            os.environ.pop("LEVIATHAN_SALIENCE_GATE", None)
        else:
            os.environ["LEVIATHAN_SALIENCE_GATE"] = old
        os.remove(path)


# ── The work lane ──────────────────────────────────────────────────────────

def test_work_packet():
    print("work: the §4.6 packet:")
    db, path = make_db()
    mx = MockMatrix()
    client = FakeClient(routed_json(
        route="work", framing="He wants a caching layer benchmarked.",
        kind="new_project", goal="performance"))
    try:
        with fake_limiter():
            r = locutus.inbound(
                db, mx,
                msgs("here are the requirements: p99 under 100ms",
                     "go ahead and build it"),
                client=client)
        check("routed work", r["route"] == "work")
        p = r["packet"]
        check("the quote is VERBATIM and WHOLE (F9: not just the tail)",
              "p99 under 100ms" in p["jason_quote"]
              and "go ahead and build it" in p["jason_quote"])
        check("framing carried as advisory",
              p["locutus_framing"] == "He wants a caching layer benchmarked.")
        check("routing meta present",
              p["routing_meta"]["kind"] == "new_project"
              and p["routing_meta"]["goal_touched"] == "performance")
        check("nothing sent to Jason", mx.sent == [])
    finally:
        os.remove(path)


def test_render_packet_marks_precedence():
    print("packet render: the quote is named as the spec:")
    db, path = make_db()
    try:
        p = locutus.build_inbound_packet(
            db, "build me the thing", framing="He means the other thing",
            kind="new_project", floor_markers=["build imperative"])
        text = locutus.render_inbound_packet(p)
        check("quote present", "build me the thing" in text)
        check("quote labelled as the specification",
              "VERBATIM" in text and "specification" in text)
        check("framing labelled advisory and subordinate",
              "ADVISORY" in text and "quote above wins" in text)
        check("routing line present", "kind=new_project" in text)
        check("floor markers surfaced",
              "escalated_by=build imperative" in text)
        check("empty packet renders to nothing",
              locutus.render_inbound_packet(None) == "")
    finally:
        os.remove(path)


# ── The structural floor: work can never be swallowed ──────────────────────

def test_awaiting_human_never_chat():
    print("awaiting_human: no classifier gets a vote (F3):")
    db, path = make_db()
    mx = MockMatrix()
    client = FakeClient(routed_json(route="chat", reply="Great, thanks!"))
    try:
        with fake_limiter():
            r = locutus.inbound(db, mx, msgs("yes"),
                                root_task={"id": "t1", "goal": "x",
                                           "status": "awaiting_human"},
                                client=client)
        check("escalated as work", r["route"] == "work")
        check("decided WITHOUT a model call", len(client.calls) == 0)
        check("the bare 'yes' is preserved verbatim",
              r["packet"]["jason_quote"] == "yes")
        check("marked as the reason it escalated",
              r["packet"]["routing_meta"]["floor_markers"] == ["awaiting_human"])
        check("nothing sent", mx.sent == [])
    finally:
        os.remove(path)


def test_work_floor_overrides_chat():
    print("work floor: overrides a 'chat' verdict, never the reverse:")
    db, path = make_db()
    cases = [
        ("go ahead", "approval/decision"),
        ("can you look at the retry logic", "request framing"),
        ("stop working on that", "direction change"),
        ("please implement the cache", "build imperative"),
        ("that's wrong, redo it", "correction"),
    ]
    try:
        for text, expected in cases:
            mx = MockMatrix()
            client = FakeClient(routed_json(route="chat", reply="Sure!"))
            with fake_limiter():
                r = locutus.inbound(db, mx, msgs(text), client=client)
            check(f"'{text}' escalates ({expected})", r["route"] == "work")
            check(f"...and nothing was sent for '{text[:16]}'", mx.sent == [])

        check("a real greeting is not caught by the floor",
              locutus._work_floor_markers("morning! how's it going") == [])
        check("thanks is not caught",
              locutus._work_floor_markers("nice, thanks") == [])
    finally:
        os.remove(path)


# ── Every fault escalates ──────────────────────────────────────────────────

def test_faults_escalate():
    print("faults: every one lands on 'escalate':")
    db, path = make_db()
    mx = MockMatrix()
    try:
        with fake_limiter():
            r = locutus.inbound(db, mx, msgs("hi"),
                                client=FakeClient("not json at all"))
        check("unparseable response → escalate",
              r["route"] == "escalate" and r["reason"] == "unparseable_response")

        with fake_limiter():
            r = locutus.inbound(db, mx, msgs("hi"),
                                client=FakeClient(exc=RuntimeError("boom")))
        check("model exception → escalate", r["route"] == "escalate")

        r = locutus.inbound(db, mx, [], client=FakeClient(routed_json()))
        check("empty batch → escalate", r["reason"] == "empty_batch")

        r = locutus.inbound(db, mx, msgs("   "), client=FakeClient(routed_json()))
        check("whitespace-only batch → escalate", r["reason"] == "empty_batch")

        old = os.environ.get("LEVIATHAN_LOCUTUS_INBOUND")
        os.environ["LEVIATHAN_LOCUTUS_INBOUND"] = "off"
        try:
            check("kill switch reported", locutus.inbound_enabled() is False)
            r = locutus.inbound(db, mx, msgs("hi"),
                                client=FakeClient(routed_json(route="chat",
                                                              reply="hey")))
            check("kill switch → escalate to the old fast path",
                  r["reason"] == "inbound_disabled")
        finally:
            if old is None:
                os.environ.pop("LEVIATHAN_LOCUTUS_INBOUND", None)
            else:
                os.environ["LEVIATHAN_LOCUTUS_INBOUND"] = old
        check("nothing was ever sent on a fault", mx.sent == [])
    finally:
        os.remove(path)


def test_tolerant_json():
    print("_loads_tolerant: fenced and prose-wrapped JSON:")
    check("plain", locutus._loads_tolerant('{"route": "chat"}')["route"] == "chat")
    check("fenced",
          locutus._loads_tolerant('```json\n{"route": "work"}\n```')["route"] == "work")
    check("prose around it",
          locutus._loads_tolerant('Here you go: {"route": "chat"} — done'
                                  )["route"] == "chat")
    check("nested braces survive",
          locutus._loads_tolerant('{"route": "work", "routing_meta": {"a": 1}}'
                                  )["routing_meta"]["a"] == 1)
    check("nothing parseable → None", locutus._loads_tolerant("sorry!") is None)
    check("a bare list is not a verdict", locutus._loads_tolerant("[1,2]") is None)
    check("empty → None", locutus._loads_tolerant("") is None)


def test_inbound_flushes_draft():
    print("§4.6: any inbound commits a pending draft:")
    db, path = make_db()
    mx = MockMatrix()
    client = FakeClient(routed_json(route="chat", reply="Morning!"))
    try:
        db.append_pending_draft("Overnight: the deploy is green.",
                                separator=locutus.DRAFT_SEP)
        with fake_limiter():
            locutus.inbound(db, mx, msgs("morning"), client=client)
        check("held draft delivered", any("deploy is green" in m for m in mx.sent))
        check("draft cleared", db.get_pending_draft() is None)
        check("the reply arrived too", any("Morning!" in m for m in mx.sent))
    finally:
        os.remove(path)


# ── Wiring ─────────────────────────────────────────────────────────────────

def test_packet_reaches_the_built_context():
    """The grep above proves the call exists; this proves the section lands.

    (CLAUDE.md: check the artifact, not the signal — "the argument is
    forwarded" is a signal, "the text is in the manifest the model receives"
    is the artifact.)
    """
    print("context: the packet lands in a real built manifest:")
    from context import ContextBuilder
    db, path = make_db()
    try:
        packet = locutus.build_inbound_packet(
            db, "build me a caching layer, p99 under 100ms",
            framing="He wants a benchmark harness.", kind="new_project")
        builder = ContextBuilder(db, token_budget=8000)
        manifest = builder.build(root_task=None, inbound_packet=packet)
        text = manifest.assemble_user_content()
        check("section heading present", "Inbound request from Jason" in text)
        check("the verbatim quote is in the context the model sees",
              "p99 under 100ms" in text)
        check("framing marked advisory", "ADVISORY" in text)

        # And no section when there is no packet.
        plain = builder.build(root_task=None)
        plain_text = plain.assemble_user_content()
        check("absent when nothing escalated",
              "Inbound request from Jason" not in plain_text)
    finally:
        os.remove(path)


def test_wiring():
    print("wiring greps:")
    rc = open("run_cognitive.py", encoding="utf-8").read()
    check("run_cognitive calls locutus.inbound", "locutus.inbound(" in rc)
    check("still falls back to classify_and_route",
          "fast_result = classify_and_route(" in rc)
    check("packet forwarded to the cycle",
          "inbound_packet=inbound_packet," in rc)
    ctx = open("context.py", encoding="utf-8").read()
    check("context.build accepts the packet",
          "inbound_packet: Optional[dict] = None," in ctx)
    check("packet rendered as a protected section",
          'manifest.add_section("Inbound request from Jason"' in ctx)
    ag = open("agents.py", encoding="utf-8").read()
    check("availability_until reaches the tool",
          'tools["set_availability"](state, until)' in ag)
    hd = open("handler.py", encoding="utf-8").read()
    check("handler uses urgency_for", "locutus.urgency_for(msg)" in hd)
    # The loaded prompt, not the raw file: YAML folds the source lines, and
    # what matters is the text the model actually receives.
    import yaml
    with open("prompts/brainstormer.yaml", encoding="utf-8") as fh:
        y = yaml.safe_load(fh)["system_prompt"]
    check("prompt documents the inbound packet",
          "Inbound request from Jason" in y and "the quote wins" in y)
    check("prompt no longer claims distress 'always passes'",
          "always passes" not in y)
    check("prompt documents availability_until", "availability_until" in y)
    check("prompt documents the active-conversation door",
          "the door is OPEN regardless of the clock" in y)


def main():
    test_chat_answered_directly()
    test_chat_with_no_reply_escalates()
    test_refused_reply_escalates()
    test_work_packet()
    test_render_packet_marks_precedence()
    test_awaiting_human_never_chat()
    test_work_floor_overrides_chat()
    test_faults_escalate()
    test_tolerant_json()
    test_inbound_flushes_draft()
    test_packet_reaches_the_built_context()
    test_wiring()
    print(f"\n{_passed} passed, {_failed} failed")
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
