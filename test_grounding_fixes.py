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
  - handler._handle_project_complete gate (audit F1)
  - run_cognitive.classify_and_route CASUAL routing (audit F3 —
    2026-07-13: CASUAL falls through to the full brainstormer instead of
    swallowing the batch)
  - structural-cycle terminal mode=mark_goal_done routed through the
    gated close instead of silently dropped (2026-07-13)
  - handler.artifact_precheck + REVIEW_FAILED stamping (audit F2+F6
    cheapest slice, 2026-07-13: the toolless reviewer gets a mechanical
    existence check of claimed artifacts; a reviewer crash/no-output
    stamps the verdict instead of leaving a NULL that reads as reviewed;
    2026-07-19: call sites moved to run_review — the tool-using loop's
    own mechanics are covered in test_reviewer_verification.py)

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


def _make_classifier_brainstormer(verdict):
    """Minimal fake with the .client.chat.completions.create(...) shape
    classify_and_route calls, always returning the given verdict."""
    class _Obj:
        pass
    msg = _Obj(); msg.content = verdict
    choice = _Obj(); choice.message = msg
    resp = _Obj(); resp.choices = [choice]

    class _Completions:
        def create(self, **kwargs):
            return resp

    b = _Obj()
    b.client = _Obj()
    b.client.chat = _Obj()
    b.client.chat.completions = _Completions()
    return b


def test_casual_routes_not_swallows():
    print("CASUAL fast-path routes instead of swallowing (audit F3):")
    from agents import HandlerResult

    db, path = make_db()
    try:
        res = rc.classify_and_route(
            unread_messages=[{"id": 1, "content": "hey, how's it going?"}],
            root_task=None,
            db=db, matrix=None, loader=None,
            worker_runner=None, reviewer_runner=None,
            context_builder=None,
            brainstormer=_make_classifier_brainstormer("CASUAL"),
        )
        check("CASUAL returns None (falls through to full brainstormer)",
              res is None)

        # CLEAR_TASK still fast-paths — and no longer routes through the
        # phantom db.mark_message_read calls (a method that never existed).
        db.create_task("task_root", "the project", parent_id=None)
        root = db.get_task("task_root")
        res = rc.classify_and_route(
            unread_messages=[{"id": 2, "content": "rename the log file"}],
            root_task=root,
            db=db, matrix=None, loader=None,
            worker_runner=None, reviewer_runner=None,
            context_builder=None,
            brainstormer=_make_classifier_brainstormer("CLEAR_TASK"),
        )
        check("CLEAR_TASK still creates work",
              res == HandlerResult.CREATED_WORK)
        check("phantom mark_message_read is gone",
              not hasattr(db, "mark_message_read"))
    finally:
        os.remove(path)


def test_structural_terminal_mark_goal_done_routed():
    print("structural terminal mode=mark_goal_done routes through the gate:")
    import db as dbmod
    from agents import BrainstormerOutput
    from matrix_client import MockMatrixClient

    class _FakeManifest:
        def assemble_user_content(self):
            return "structural cycle content"

    class _FakeBuilder:
        def build(self, **kwargs):
            return _FakeManifest()

    def _fake_brainstormer(out):
        class _B:
            tools = {}
            client = None
            cycle_metrics = {}
            reasoning_history = None

            def run_brainstormer(self, **kwargs):
                return out, ""
        return _B()

    db, path = make_db()
    saved = dbmod.DONE_GATE_MODE
    try:
        dbmod.DONE_GATE_MODE = "enforce"
        db.create_goal("goal_term1", "a goal with no deliverable evidence")
        cycle_id = "cyc_test_terminal_1"
        db.claim_decomposition("goal_term1", cycle_id)

        out = BrainstormerOutput(mode="mark_goal_done",
                                 mark_goal_id="goal_term1")
        res = rc._run_brainstormer_cycle(
            brainstormer=_fake_brainstormer(out),
            context_builder=_FakeBuilder(),
            db=db, loader=None, matrix=MockMatrixClient(),
            worker_runner=None, reviewer_runner=None,
            claim_goal_id="goal_term1", cycle_id=cycle_id,
        )
        check("structural cycle still returns None", res is None)
        check("ungrounded terminal close refused by the gate",
              db.get_goal("goal_term1")["status"] != "done")
        msgs = db.get_recent_messages(5)
        check("[DONE_GATE] chronicle written from the terminal route",
              any("[DONE_GATE]" in (m.get("content") or "") for m in msgs))

        # Terminal close with no mark_goal_id: logged loudly, no crash,
        # nothing closed.
        db.create_goal("goal_term2", "another goal")
        cycle_id2 = "cyc_test_terminal_2"
        db.claim_decomposition("goal_term2", cycle_id2)
        out2 = BrainstormerOutput(mode="mark_goal_done")
        res = rc._run_brainstormer_cycle(
            brainstormer=_fake_brainstormer(out2),
            context_builder=_FakeBuilder(),
            db=db, loader=None, matrix=MockMatrixClient(),
            worker_runner=None, reviewer_runner=None,
            claim_goal_id="goal_term2", cycle_id=cycle_id2,
        )
        check("missing mark_goal_id tolerated", res is None)
        check("nothing closed without an id",
              db.get_goal("goal_term2")["status"] != "done")
    finally:
        dbmod.DONE_GATE_MODE = saved
        os.remove(path)


def test_artifact_precheck():
    print("artifact pre-check (audit F2, cheapest slice):")
    import tempfile as tf
    from handler import artifact_precheck

    d = tf.mkdtemp()
    real = os.path.join(d, "report.md")
    with open(real, "w") as f:
        f.write("hello\n")

    text = (f"Created {real} with the summary. Also wrote "
            f"{d}/never_made.csv as requested. See "
            f"https://matrix.org/some/page for context. "
            f"This is Leviathan v2.3 work.")
    block = artifact_precheck(text)
    check("existing file reported EXISTS with size",
          f"- {real}: EXISTS — 6 bytes" in block)
    check("missing file reported MISSING",
          f"- {d}/never_made.csv: MISSING" in block)
    check("URLs are not statted as paths", "matrix.org" not in block)
    check("version numbers are not paths", "v2.3" not in block)
    check("verdict guidance included",
          "grounds to fail the review" in block)

    check("empty deliverables called out",
          "no deliverables text" in artifact_precheck(""))
    check("no paths → says nothing was verifiable",
          "No file paths detected"
          in artifact_precheck("I thought about the problem a lot."))
    many = " ".join(f"/tmp/f{i}.txt" for i in range(40))
    capped = artifact_precheck(many)
    check("path list is capped", capped.count(": MISSING") <= 15)


def test_review_failed_stamping():
    print("REVIEW_FAILED stamping + pre-check injection (audit F6/F2):")
    from agents import WorkerAction, ReviewerOutput
    from matrix_client import MockMatrixClient

    class _Loader:
        def assemble_worker_prompt(self, **kw):
            return "WORKER PROMPT"

        def assemble_reviewer_prompt(self, **kw):
            return "REVIEWER PROMPT"

    class _Worker:
        def run_agentic(self, **kw):
            out = WorkerAction(
                thought_process="did it",
                action="finish",
                deliverables="Created /tmp/absolutely_not_a_real_file_9c3.txt",
            )
            return out, "trajectory"

    # The call sites moved from run_single_turn to run_review (F2 shape
    # (b), 2026-07-19) — the fakes implement ONLY run_review so a
    # regression back to the old entry point fails these checks.
    class _CrashReviewer:
        def __init__(self):
            self.last_user_content = None

        def run_review(self, user_content):
            self.last_user_content = user_content
            raise RuntimeError("API blip")

    class _SilentReviewer:
        def run_review(self, user_content):
            return None, ""

    class _FailReviewer:
        def run_review(self, user_content):
            return ReviewerOutput(
                passed=False, evaluation_details="artifact missing"), ""

    def run_case(reviewer, tid):
        db.create_task(tid, "make the file", parent_id="task_root",
                       worker_prompt="make it",
                       success_criteria="file exists")
        db.update_task_status(tid, "pending")
        rc._execute_existing_task(
            task=db.get_task(tid), db=db, matrix=MockMatrixClient(),
            loader=_Loader(), worker_runner=_Worker(),
            reviewer_runner=reviewer,
        )
        return db.get_task(tid)

    db, path = make_db()
    try:
        db.create_task("task_root", "the project", parent_id=None)

        crash = _CrashReviewer()
        t = run_case(crash, "task_rev1")
        check("reviewer crash → REVIEW_FAILED stamped",
              (t.get("reviewer_verdict") or "").startswith(
                  "REVIEW_FAILED: RuntimeError"))
        check("task keeps the worker's status (done), now marked unreviewed",
              t["status"] == "done")
        check("reviewer prompt carried the artifact pre-check",
              crash.last_user_content is not None
              and "Artifact pre-check" in crash.last_user_content
              and "absolutely_not_a_real_file_9c3.txt: MISSING"
              in crash.last_user_content)

        t = run_case(_SilentReviewer(), "task_rev2")
        check("reviewer no-output → REVIEW_FAILED stamped",
              (t.get("reviewer_verdict") or "").startswith("REVIEW_FAILED"))

        t = run_case(_FailReviewer(), "task_rev3")
        check("real verdict still stored (regression)",
              t.get("reviewer_verdict") == "artifact missing")
        check("failed review still fails the task (regression)",
              t["status"] == "failed")
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_mode_as_action_coercion()
    test_consolidation_envelope_coercion()
    test_sql_validator()
    test_conclude_hint_conditional()
    test_creation_gate()
    test_project_complete_gate()
    test_casual_routes_not_swallows()
    test_structural_terminal_mark_goal_done_routed()
    test_artifact_precheck()
    test_review_failed_stamping()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
