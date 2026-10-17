"""Tests for conclude-time delivery (GOAL_DAG_REVIEW D2).

A concluded deliberation's obligation — get the answer to Jason — now
actuates inside conclude_deliberation instead of waiting for an idle cycle
that may never come (job 631401: conclude on brainstormer step 40/40,
delivery never fired, Jason read the report out of the DB two days later).

Offline and deterministic: a mock matrix, a temp DB, the real Locutus door
and salience gate. Covers the lead builder, the knob, all four delivery
outcomes, the backward-compatible fallback when no matrix is wired, and the
invariant that matters most — a delivery fault never undoes the conclude.
Run: python3 test_conclude_delivery.py
"""
import contextlib
import json
import os
import tempfile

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


class MockMatrix:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def send_message(self, text):
        if self.fail:
            raise RuntimeError("transport down")
        self.sent.append(text)
        return True


class FakeBrainstormer:
    current_cycle_id = "cycle_test"


@contextlib.contextmanager
def env(**kv):
    old = {k: os.environ.get(k) for k in kv}
    for k, v in kv.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = str(v)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return MiniDatabase(path), path


def tools_for(db, matrix=None):
    return rc._make_deliberation_tools(
        db=db, brainstormer=FakeBrainstormer(), matrix=matrix)


# A report at Jason's altitude: outcomes and a recommendation, no mechanics.
GOOD_REPORT = (
    "Recommendation: build the failure-memory layer before anything else. "
    "The alternative, broadening the benchmark suite first, lost because it "
    "produces numbers we cannot yet act on. Open question only you can "
    "settle: whether the December deadline is real."
)

# Internal housekeeping: trips >= 2 altitude marker categories.
HOUSEKEEPING_REPORT = (
    "Post-mortem on the reactivation loop: the stalled_subtree drift flags "
    "kept re-firing after each reactivation, and the decomposition_status "
    "was marked satisfied with no subtask beneath it."
)


def _open_door(db):
    """Force the send door open regardless of wall-clock time."""
    from timeutil import now_utc
    from datetime import timedelta
    db.set_available_until(
        (now_utc() + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S"))


def _shut_door(db):
    from timeutil import now_utc
    from datetime import timedelta
    db.set_dnd_until(
        (now_utc() + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S"))


# ---------------------------------------------------------------------------
def test_conclusion_lead():
    print("_conclusion_lead:")
    short = rc._conclusion_lead("Pick the next build", "Short answer.")
    check("title is carried", "Pick the next build" in short)
    check("body is carried", "Short answer." in short)
    check("short report is not marked truncated", "Lead only" not in short)

    paras = "\n\n".join(["Paragraph %d of the report." % i for i in range(40)])
    cut = rc._conclusion_lead("T", paras, cap=200)
    check("long report is capped", len(cut) < 400)
    check("truncation is disclosed", "Lead only" in cut)
    check("cut lands on a paragraph boundary, no ellipsis",
          "…" not in cut.split("(Lead only")[0])

    unbroken = "x" * 500
    hard = rc._conclusion_lead("T", unbroken, cap=100)
    check("boundary-less long report hard-truncates with ellipsis",
          "…" in hard and "Lead only" in hard)


def test_knob():
    print("delivery knob:")
    with env(LEVIATHAN_CONCLUDE_DELIVERY=None):
        check("defaults on", rc.conclude_delivery_enabled() is True)
    with env(LEVIATHAN_CONCLUDE_DELIVERY="off"):
        check("off disables", rc.conclude_delivery_enabled() is False)
    with env(LEVIATHAN_CONCLUDE_DELIVERY="OFF"):
        check("case-insensitive", rc.conclude_delivery_enabled() is False)
    with env(LEVIATHAN_CONCLUDE_DELIVERY="on"):
        check("on enables", rc.conclude_delivery_enabled() is True)


def test_sends_when_door_open():
    print("door open → delivered in the same call:")
    db, path = make_db()
    try:
        _open_door(db)
        matrix = MockMatrix()
        did = db.create_deliberation("What to build next", "which?", None)
        out = json.loads(
            tools_for(db, matrix)["conclude_deliberation"](did, GOOD_REPORT))
        check("conclude ok", out["ok"] is True)
        check("exactly one message reached matrix", len(matrix.sent) == 1)
        check("message carries the title",
              "What to build next" in matrix.sent[0])
        check("message carries the recommendation",
              "failure-memory layer" in matrix.sent[0])
        check("result reports it was sent",
              out["delivered"]["outcome"] == "sent")
        check("hint forbids a second send",
              "Do NOT matrix_send another" in out["hint"])
        check("deliberation is concluded in the DB",
              db.get_deliberation(did)["status"] == "concluded")
        check("send is chronicled to messages",
              any(m["sender"] == "system" for m in db.get_recent_messages(5)))
    finally:
        os.remove(path)


def test_holds_when_door_shut():
    print("door shut → held in the living draft, not lost:")
    db, path = make_db()
    try:
        _shut_door(db)
        matrix = MockMatrix()
        did = db.create_deliberation("Horizon scope", "which?", None)
        out = json.loads(
            tools_for(db, matrix)["conclude_deliberation"](did, GOOD_REPORT))
        check("conclude ok", out["ok"] is True)
        check("nothing sent during quiet hours", matrix.sent == [])
        check("result reports it was held",
              out["delivered"]["outcome"] == "held")
        draft = db.get_pending_draft() or ""
        check("summary is in the living draft",
              "failure-memory layer" in draft)
        check("hint points at the draft tools",
              "rewrite_pending_draft" in out["hint"])
        check("deliberation still concluded",
              db.get_deliberation(did)["status"] == "concluded")
    finally:
        os.remove(path)


def test_housekeeping_refused_but_conclude_stands():
    print("housekeeping conclusion → refused by altitude, conclude stands:")
    db, path = make_db()
    try:
        _open_door(db)
        matrix = MockMatrix()
        did = db.create_deliberation("Reactivation post-mortem", "why?", None)
        with env(LEVIATHAN_SALIENCE_GATE="enforce"):
            out = json.loads(tools_for(db, matrix)["conclude_deliberation"](
                did, HOUSEKEEPING_REPORT))
        check("conclude still ok", out["ok"] is True)
        check("nothing reached Jason", matrix.sent == [])
        check("result reports the refusal",
              out["delivered"]["outcome"] == "refused")
        check("matched markers are surfaced",
              len(out["delivered"]["matched"]) >= 2)
        check("hint offers the re-express path",
              "re-express" in out["hint"])
        check("deliberation is concluded regardless",
              db.get_deliberation(did)["status"] == "concluded")
        check("refusal does not stash noise for the morning",
              not (db.get_pending_draft() or "").strip())
    finally:
        os.remove(path)


def test_shorthand_refused_with_rewrite_hint():
    print("shorthand conclusion → refused, hint asks for a plain rewrite:")
    db, path = make_db()
    try:
        _open_door(db)
        matrix = MockMatrix()
        did = db.create_deliberation("Promotion ledger", "which fix?", None)
        report = ("Recommendation: take option 2 of #34, which also closes "
                  "#39; §58 already allows it, and F3 stays intact.")
        with env(LEVIATHAN_SALIENCE_GATE="enforce"):
            out = json.loads(tools_for(db, matrix)["conclude_deliberation"](
                did, report))
        check("conclude still ok", out["ok"] is True)
        check("nothing reached Jason", matrix.sent == [])
        check("refusal reason is surfaced",
              out["delivered"].get("reason") == "project_shorthand")
        check("hint asks for ordinary words, not silence",
              "ordinary words" in out["hint"]
              and "housekeeping" not in out["hint"])
        check("deliberation is concluded regardless",
              db.get_deliberation(did)["status"] == "concluded")
    finally:
        os.remove(path)


def test_no_matrix_falls_back_to_legacy_hint():
    print("no matrix wired → legacy hint path, unchanged behavior:")
    db, path = make_db()
    try:
        did = db.create_deliberation("Something", "which?", None)
        out = json.loads(tools_for(db)["conclude_deliberation"](
            did, GOOD_REPORT))
        check("conclude ok", out["ok"] is True)
        check("no delivery claimed", "delivered" not in out)
        check("legacy hint asks the model to send",
              "matrix_send" in out["hint"])
        check("deliberation concluded",
              db.get_deliberation(did)["status"] == "concluded")
    finally:
        os.remove(path)


def test_knob_off_falls_back():
    print("knob off → legacy hint path even with a matrix:")
    db, path = make_db()
    try:
        _open_door(db)
        matrix = MockMatrix()
        did = db.create_deliberation("Something", "which?", None)
        with env(LEVIATHAN_CONCLUDE_DELIVERY="off"):
            out = json.loads(tools_for(db, matrix)["conclude_deliberation"](
                did, GOOD_REPORT))
        check("nothing auto-sent", matrix.sent == [])
        check("no delivery claimed", "delivered" not in out)
        check("legacy hint restored", "matrix_send" in out["hint"])
    finally:
        os.remove(path)


def test_delivery_fault_never_undoes_the_conclude():
    print("transport failure → conclusion stands, result is honest:")
    db, path = make_db()
    try:
        _open_door(db)
        did = db.create_deliberation("Something", "which?", None)
        out = json.loads(
            tools_for(db, MockMatrix(fail=True))["conclude_deliberation"](
                did, GOOD_REPORT))
        check("conclude ok despite transport failure", out["ok"] is True)
        check("deliberation concluded in the DB",
              db.get_deliberation(did)["status"] == "concluded")
        check("result does not claim Jason was reached",
              out.get("delivered", {}).get("outcome") != "sent")
    finally:
        os.remove(path)


def test_reclassification_survives_the_delivery_paths():
    print("kind_reclassification still attached on a delivery path:")
    db, path = make_db()
    try:
        _open_door(db)
        matrix = MockMatrix()
        db.create_goal("goal_d2", "a goal being retyped")
        did = db.create_deliberation("Classify goal_d2", "which?", "goal_d2")
        with env(LEVIATHAN_KIND_RECLASS="on"):
            out = json.loads(tools_for(db, matrix)["conclude_deliberation"](
                did, GOOD_REPORT,
                {"goal_id": "goal_d2", "to_kind": "direction",
                 "reason": "standing work, no closing observable"}))
        check("conclude ok", out["ok"] is True)
        check("delivery happened", out["delivered"]["outcome"] == "sent")
        check("reclassification reported on the delivery return path",
              out.get("kind_reclassification", {}).get("applied") is True)
        check("kind actually written",
              db.get_goal("goal_d2")["kind"] == "direction")
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_conclusion_lead()
    test_knob()
    test_sends_when_door_open()
    test_holds_when_door_shut()
    test_housekeeping_refused_but_conclude_stands()
    test_shorthand_refused_with_rewrite_hint()
    test_no_matrix_falls_back_to_legacy_hint()
    test_knob_off_falls_back()
    test_delivery_fault_never_undoes_the_conclude()
    test_reclassification_survives_the_delivery_paths()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
