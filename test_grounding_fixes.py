"""Tests for the §57 cheap-fix batch + creation-side forcing function.

Covers:
  - agents.AgentRunner._coerce_mode_as_action (action='idle_ack' layer
    confusion salvaged without an API retry)
  - consolidation.ConsolidationResponse envelope coercion (bare single
    entry / bare list)
  - run_cognitive._sql_is_readonly_allowed (read-only PRAGMA introspection
    allowed through the database_query validator)
  - db.count_recently_concluded_deliberations + the conditional
    conclude_deliberation send-summary hint (618486 sent three
    near-identical summaries in ~20 minutes off the unconditional hint)
  - run_cognitive._parse_done_condition / _goal_creation_gate_error
    (destinations declare their observable at creation)

Run: python3 test_grounding_fixes.py
"""
import json
import os
import tempfile

from db import MiniDatabase
import run_cognitive as rc
import agents
from consolidation import ConsolidationResponse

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


def test_mode_as_action_coercion():
    print("mode-as-action coercion (agents._coerce_mode_as_action):")
    co = agents.AgentRunner._coerce_mode_as_action

    raw = json.dumps({"thought_process": "quiet day",
                      "action": "idle_ack",
                      "conversational_reply": "nothing new"})
    fixed = co(raw)
    check("idle_ack salvaged", fixed is not None)
    parsed = agents.BrainstormerAction.model_validate_json(fixed)
    check("becomes decide", parsed.action == "decide")
    decision = json.loads(parsed.decision)
    check("decision carries the mode", decision["mode"] == "idle_ack")
    check("reply carried over",
          decision.get("conversational_reply") == "nothing new")

    raw2 = json.dumps({"thought_process": "done", "action": "structural_done"})
    fixed2 = co(raw2)
    check("structural_done salvaged", fixed2 is not None)
    check("structural_done becomes decide",
          json.loads(json.loads(fixed2)["decision"])["mode"] == "structural_done")

    check("valid action untouched", co(json.dumps(
        {"thought_process": "x", "action": "recall", "recall_query": "y"}))
        is None)
    check("other modes not salvaged (recovery path keeps them visible)",
          co(json.dumps({"thought_process": "x", "action": "worker_prompt"}))
          is None)
    check("garbage returns None", co("not json {") is None)


def test_consolidation_envelope_coercion():
    print("ConsolidationResponse envelope coercion:")
    r = ConsolidationResponse.model_validate({"content": "a fact", "tags": "t"})
    check("bare single entry wrapped", len(r.entries) == 1
          and r.entries[0].content == "a fact")
    r = ConsolidationResponse.model_validate(
        [{"content": "x"}, {"content": "y", "category": "pattern"}])
    check("bare list wrapped", len(r.entries) == 2)
    r = ConsolidationResponse.model_validate({"entries": [{"content": "z"}]})
    check("proper envelope unchanged", len(r.entries) == 1)
    failed = False
    try:
        ConsolidationResponse.model_validate({"nonsense": True})
    except Exception:
        failed = True
    check("unrecognized shape still fails", failed)


def test_sql_validator():
    print("read-only SQL validator:")
    ok = rc._sql_is_readonly_allowed
    check("SELECT allowed", ok("SELECT * FROM tasks LIMIT 5"))
    check("lowercase select allowed", ok("select id from goals"))
    check("PRAGMA table_info allowed", ok("PRAGMA table_info(tasks)"))
    check("pragma case-insensitive", ok("pragma table_info(goals)"))
    check("PRAGMA table_list allowed", ok("PRAGMA table_list(main)"))
    check("PRAGMA foreign_key_list allowed",
          ok("PRAGMA foreign_key_list(tasks)"))
    check("write PRAGMA rejected", not ok("PRAGMA journal_mode=DELETE"))
    check("PRAGMA without args rejected", not ok("PRAGMA integrity_check"))
    check("UPDATE rejected", not ok("UPDATE tasks SET status='done'"))
    check("INSERT rejected", not ok("INSERT INTO goals VALUES (1)"))
    check("DROP rejected", not ok("DROP TABLE tasks"))


def test_conclude_hint_conditional():
    print("conclude_deliberation hint goes conditional:")
    db, path = make_db()
    try:
        class _StubBrainstormer:
            current_cycle_id = None
            tools = {}
        tools = rc._make_deliberation_tools(db, _StubBrainstormer())

        d1 = db.create_deliberation(title="first question",
                                    question="q1?", goal_id=None)
        out1 = json.loads(tools["conclude_deliberation"](d1, "report one"))
        check("first conclude suggests a summary",
              "Send Jason a short summary" in out1["hint"])

        d2 = db.create_deliberation(title="second question",
                                    question="q2?", goal_id=None)
        out2 = json.loads(tools["conclude_deliberation"](d2, "report two"))
        check("second conclude within window warns off",
              "Do NOT send" in out2["hint"])
        check("counter sees the earlier conclusion",
              db.count_recently_concluded_deliberations(
                  30, exclude_id=d2) == 1)
        check("exclude_id works",
              db.count_recently_concluded_deliberations(30) == 2)
    finally:
        os.remove(path)


def test_creation_gate():
    print("creation-side forcing function helpers:")
    pd = rc._parse_done_condition
    check("None passes", pd(None) is None)
    check("empty string passes", pd("  ") is None)
    check("valid JSON parses",
          pd('{"files": ["a.py"]}') == {"files": ["a.py"]})
    check("dict passes through",
          pd({"min_done_tasks": 2}) == {"min_done_tasks": 2})
    for bad in ("not json", '["list"]', '{"unrecognized": 1}'):
        threw = False
        try:
            pd(bad)
        except ValueError:
            threw = True
        check(f"rejects {bad[:20]!r}", threw)

    saved = os.environ.get("LEVIATHAN_GOAL_CREATION_GATE")
    try:
        os.environ["LEVIATHAN_GOAL_CREATION_GATE"] = "enforce"
        err = rc._goal_creation_gate_error(None, None)
        check("missing kind refused under enforce",
              err is not None and "goal_kind" in err)
        err = rc._goal_creation_gate_error("destination", None)
        check("destination without condition refused",
              err is not None and "done_condition" in err)
        err = rc._goal_creation_gate_error("destination", '{"tables": ["t"]}')
        check("declared destination passes", err is None)
        err = rc._goal_creation_gate_error("direction", None)
        check("direction needs no condition", err is None)
        err = rc._goal_creation_gate_error("destination", "not json")
        check("unparseable condition refused (correctable)",
              err is not None and "JSON" in err)

        os.environ["LEVIATHAN_GOAL_CREATION_GATE"] = "warn"
        check("warn passes undeclared",
              rc._goal_creation_gate_error(None, None) is None)
        os.environ["LEVIATHAN_GOAL_CREATION_GATE"] = "off"
        check("off passes undeclared",
              rc._goal_creation_gate_error(None, None) is None)
    finally:
        if saved is None:
            os.environ.pop("LEVIATHAN_GOAL_CREATION_GATE", None)
        else:
            os.environ["LEVIATHAN_GOAL_CREATION_GATE"] = saved


def test_project_complete_gate():
    print("project_complete is gated on incomplete children (audit F1):")
    import db as dbmod
    from agents import BrainstormerOutput, HandlerResult
    from handler import _handle_project_complete
    from matrix_client import MockMatrixClient

    db, path = make_db()
    saved = dbmod.DONE_GATE_MODE
    try:
        dbmod.DONE_GATE_MODE = "enforce"
        matrix = MockMatrixClient()
        db.create_task("task_root", "the project", parent_id=None)
        db.create_task("task_kid", "child work", parent_id="task_root")
        root = db.get_task("task_root")
        out = BrainstormerOutput(mode="project_complete")

        res = _handle_project_complete(out, db, matrix, None, None, None, root)
        check("refused with pending child", res == HandlerResult.NO_ACTION)
        check("root not marked done",
              db.get_task("task_root")["status"] != "done")
        msgs = db.get_recent_messages(3)
        check("[DONE_GATE] chronicle written",
              any("[DONE_GATE]" in (m.get("content") or "") for m in msgs))

        dbmod.DONE_GATE_MODE = "warn"
        res = _handle_project_complete(out, db, matrix, None, None, None, root)
        check("warn lets it through",
              db.get_task("task_root")["status"] == "done")

        # Reset; a fully-resolved tree passes under enforce.
        dbmod.DONE_GATE_MODE = "enforce"
        db.update_task_status("task_root", "active")
        db.update_task_status("task_kid", "failed_resolved")
        res = _handle_project_complete(out, db, matrix, None, None, None, root)
        check("resolved children pass under enforce",
              db.get_task("task_root")["status"] == "done")
    finally:
        dbmod.DONE_GATE_MODE = saved
        os.remove(path)


if __name__ == "__main__":
    test_mode_as_action_coercion()
    test_consolidation_envelope_coercion()
    test_sql_validator()
    test_conclude_hint_conditional()
    test_creation_gate()
    test_project_complete_gate()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
