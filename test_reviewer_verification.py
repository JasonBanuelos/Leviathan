"""Tests for the tool-using reviewer loop (GROUNDING audit F2 shape (b)).

Covers agents.run_review mechanics:
  - a pass after a successful read-only probe is accepted;
  - a pass with NO successful probe is nudged once, then mechanically
    refused (recorded as a failed review tagged [UNVERIFIED_PASS_REFUSED]);
  - failed (rc!=0) and empty-output probes do not count as verification;
  - a fail verdict needs no verification;
  - an incomplete finish (missing passed/details) is nudged, then treated
    as no-review (None → call sites stamp REVIEW_FAILED);
  - step-budget exhaustion without a finish returns None;
  - a runner built without the bash_readonly tool degrades to the
    single-turn shape-(a) review instead of refusing every pass;
and the call-site wiring:
  - handler.execute_and_review and run_cognitive._execute_existing_task
    both drive run_review and store a verified pass verdict.

Direct evidence for the gate: job 631401 — 21 reviews, 18 passes leaning
on "worker output shows tests passed"; the one fabrication caught was
caught only because the claimed files did not exist.

Run: python3 test_reviewer_verification.py
"""
import json
import os
import tempfile

from db import MiniDatabase
from prompt_loader import PromptLoader
from agents import AgentRunner, ReviewerOutput, WorkerAction

_passed = 0
_failed = 0

REPO = os.path.dirname(os.path.abspath(__file__))


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ✅ {name}")
    else:
        _failed += 1
        print(f"  ❌ {name}")


def make_runner(script, tool=None):
    """AgentRunner over the real reviewer.yaml, offline: dummy client/model,
    _call_api replaced with a scripted sequence of raw JSON responses.
    Records the last message the model saw before each call (nudge probes)."""
    loader = PromptLoader(os.path.join(REPO, "prompts"))
    tools = {"bash_readonly": tool} if tool else {}
    runner = AgentRunner(role="reviewer", prompt_loader=loader,
                         tools=tools, client=object(), model="dummy")
    seq = iter(script)
    seen_last_messages = []

    def fake_call_api(messages, response_format):
        seen_last_messages.append(messages[-1]["content"])
        return next(seq)

    runner._call_api = fake_call_api
    return runner, seen_last_messages


def step_probe(cmd="cat /tmp/claimed.txt"):
    return json.dumps({
        "thought_process": "inspect the claimed artifact's content",
        "action": "run_bash_readonly",
        "bash_command": cmd,
    })


def step_finish(passed=True, details="criterion met; cat showed the fix"):
    return json.dumps({
        "thought_process": "conclude",
        "action": "finish",
        "passed": passed,
        "evaluation_details": details,
    })


def ok_tool(commands=None):
    def tool(cmd):
        if commands is not None:
            commands.append(cmd)
        return json.dumps({"returncode": 0, "output": "the expected content"})
    return tool


def test_verified_pass_accepted():
    print("verified pass accepted:")
    cmds = []
    runner, _ = make_runner([step_probe(), step_finish()], tool=ok_tool(cmds))
    out, _raw = runner.run_review("REVIEW THIS")
    check("returns ReviewerOutput", isinstance(out, ReviewerOutput))
    check("passed=True survives", out is not None and out.passed is True)
    check("details preserved verbatim",
          out is not None and out.evaluation_details ==
          "criterion met; cat showed the fix")
    check("the probe actually ran", cmds == ["cat /tmp/claimed.txt"])


def test_unverified_pass_nudged_then_verified():
    print("unverified pass → nudge → probe → pass:")
    runner, seen = make_runner(
        [step_finish(), step_probe(), step_finish()], tool=ok_tool())
    out, _ = runner.run_review("REVIEW THIS")
    check("pass accepted after post-nudge verification",
          out is not None and out.passed is True)
    check("the refusal nudge was injected",
          any("PASS REFUSED" in m for m in seen))


def test_unverified_pass_refused():
    print("unverified pass insists → mechanically refused:")
    runner, _ = make_runner([step_finish(), step_finish()])
    # No tool at all would trigger the toolless fallback — give it a tool
    # the script never calls.
    runner.tools["bash_readonly"] = ok_tool()
    out, _ = runner.run_review("REVIEW THIS")
    check("refused pass comes back as a FAILED review",
          out is not None and out.passed is False)
    check("verdict carries the refusal tag",
          out is not None and
          out.evaluation_details.startswith("[UNVERIFIED_PASS_REFUSED]"))
    check("the model's claimed details are preserved for the retry",
          out is not None and
          "criterion met; cat showed the fix" in out.evaluation_details)


def test_failed_probe_does_not_count():
    print("rc!=0 probe does not count as verification:")
    def bad_tool(cmd):
        return json.dumps({"returncode": 1, "output": "No such file"})
    runner, _ = make_runner(
        [step_probe(), step_finish(), step_finish()], tool=bad_tool)
    out, _ = runner.run_review("REVIEW THIS")
    check("pass still refused after a failed probe",
          out is not None and out.passed is False and
          out.evaluation_details.startswith("[UNVERIFIED_PASS_REFUSED]"))


def test_empty_output_probe_does_not_count():
    print("rc=0 empty-output probe does not count:")
    def empty_tool(cmd):
        return json.dumps({"returncode": 0, "output": "   "})
    runner, _ = make_runner(
        [step_probe(), step_finish(), step_finish()], tool=empty_tool)
    out, _ = runner.run_review("REVIEW THIS")
    check("pass refused after an empty read",
          out is not None and out.passed is False and
          out.evaluation_details.startswith("[UNVERIFIED_PASS_REFUSED]"))


def test_fail_verdict_needs_no_verification():
    print("fail verdict accepted without probes:")
    runner, _ = make_runner(
        [step_finish(passed=False, details="claimed file is empty")],
        tool=ok_tool())
    out, _ = runner.run_review("REVIEW THIS")
    check("fail accepted immediately",
          out is not None and out.passed is False)
    check("no refusal tag on an honest fail",
          out is not None and
          "[UNVERIFIED_PASS_REFUSED]" not in out.evaluation_details)


def test_incomplete_finish_nudged():
    print("incomplete finish → nudge → complete finish:")
    incomplete = json.dumps({"thought_process": "done?", "action": "finish"})
    runner, seen = make_runner(
        [incomplete, step_finish(passed=False, details="criteria unmet")],
        tool=ok_tool())
    out, _ = runner.run_review("REVIEW THIS")
    check("completed verdict returned after the nudge",
          out is not None and out.passed is False and
          out.evaluation_details == "criteria unmet")
    check("incomplete-finish nudge was injected",
          any("finish is incomplete" in m for m in seen))


def test_exhaustion_returns_none():
    print("step budget exhausted without a finish → None (F6 stamp path):")
    runner, seen = make_runner([step_probe()] * 12, tool=ok_tool())
    out, _ = runner.run_review("REVIEW THIS")
    check("returns None so the call site stamps REVIEW_FAILED", out is None)
    check("final-step forced-finish nudge was delivered",
          any("FINAL STEP" in m for m in seen))


def test_toolless_fallback():
    print("no bash_readonly tool → shape-(a) single-turn fallback:")
    single_turn = json.dumps(
        {"passed": True, "evaluation_details": "toolless verdict"})
    runner, _ = make_runner([single_turn])  # no tool installed
    out, _ = runner.run_review("REVIEW THIS")
    check("single-turn ReviewerOutput passes through",
          isinstance(out, ReviewerOutput) and out.passed is True and
          out.evaluation_details == "toolless verdict")


# ---------------------------------------------------------------------------
# Call-site wiring — both paths drive run_review and store the verdict.
# ---------------------------------------------------------------------------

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
            deliverables="Created /tmp/wired_9f2.txt with the fix",
        )
        return out, "trajectory"


class _PassReviewer:
    def __init__(self):
        self.last_user_content = None

    def run_review(self, user_content):
        self.last_user_content = user_content
        return ReviewerOutput(
            passed=True, evaluation_details="verified: content matches"), ""


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return MiniDatabase(path), path


def test_call_site_execute_existing_task():
    print("run_cognitive._execute_existing_task drives run_review:")
    import run_cognitive as rc
    from matrix_client import MockMatrixClient

    db, path = make_db()
    try:
        db.create_task("task_root", "the project", parent_id=None)
        db.create_task("task_p2", "make the file", parent_id="task_root",
                       worker_prompt="make it",
                       success_criteria="file exists with the fix")
        db.update_task_status("task_p2", "pending")
        reviewer = _PassReviewer()
        rc._execute_existing_task(
            task=db.get_task("task_p2"), db=db, matrix=MockMatrixClient(),
            loader=_Loader(), worker_runner=_Worker(),
            reviewer_runner=reviewer,
        )
        t = db.get_task("task_p2")
        check("verified pass stored", t.get("reviewer_verdict") ==
              "verified: content matches")
        check("task stays done", t["status"] == "done")
        check("reviewer prompt carried the artifact pre-check",
              reviewer.last_user_content is not None and
              "Artifact pre-check" in reviewer.last_user_content)
    finally:
        os.remove(path)


def test_call_site_execute_and_review():
    print("handler.execute_and_review drives run_review:")
    from agents import BrainstormerOutput
    from handler import execute_and_review
    from matrix_client import MockMatrixClient

    db, path = make_db()
    try:
        db.create_task("task_root", "the project", parent_id=None)
        reviewer = _PassReviewer()
        output = BrainstormerOutput(
            mode="worker_prompt",
            task_goal="make the file",
            worker_prompt="make it",
            success_criteria="file exists with the fix",
        )
        execute_and_review(
            output=output, db=db, matrix=MockMatrixClient(),
            worker_runner=_Worker(), reviewer_runner=reviewer,
            loader=_Loader(), active_root=db.get_task("task_root"),
        )
        tasks = db.get_children("task_root")
        check("exactly one task created", len(tasks) == 1)
        t = tasks[0] if tasks else {}
        check("verified pass stored", t.get("reviewer_verdict") ==
              "verified: content matches")
        check("task stays done", t.get("status") == "done")
        check("reviewer prompt carried the artifact pre-check",
              reviewer.last_user_content is not None and
              "Artifact pre-check" in reviewer.last_user_content)
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_verified_pass_accepted()
    test_unverified_pass_nudged_then_verified()
    test_unverified_pass_refused()
    test_failed_probe_does_not_count()
    test_empty_output_probe_does_not_count()
    test_fail_verdict_needs_no_verification()
    test_incomplete_finish_nudged()
    test_exhaustion_returns_none()
    test_toolless_fallback()
    test_call_site_execute_existing_task()
    test_call_site_execute_and_review()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
