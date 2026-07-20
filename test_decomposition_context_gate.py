"""Tests for the F4 decomposition-context gate (OPEN_ITEMS #24.2).

brainstormer.yaml mandates ≥2 context elements per subtask; job 631401
ignored the mandate 57 times in one night (warn-only), and its thin tasks
correlate with 45% worker step-limit deaths. The gate's teeth, per the
#24.2 design constraints:
  (a) in-cycle reject with a retry path while the brainstormer has steps
      left (agents._f4_reject_message inside run_brainstormer's decide
      branch);
  (b) a FORCED thin code decomposition is refused outright → idle (no
      task beats a thin task);
  (c) enforcement scoped to code-domain subtasks; grading stays the
      shared keyword/regex check (Goodhart caveat lives in the comment).
Plus the handler's creation-time skip as backstop, and the knob
(LEVIATHAN_F4_CONTEXT_GATE, defaulting to the LEVIATHAN_DONE_GATE ramp).

Run: python3 test_decomposition_context_gate.py
"""
import json
import os
import tempfile

from agents import (
    AgentRunner, BrainstormerOutput, SubStrategy,
    grade_subtask_context, f4_context_gate_mode, f4_thin_code_subtasks,
    F4_REQUIRED_ELEMENTS,
)
from db import MiniDatabase

_passed = 0
_failed = 0

REPO = os.path.dirname(os.path.abspath(__file__))

THIN_CONTEXT = "Just fix the parser bug quickly."
RICH_CONTEXT = ("Explored handler.py and found the bug in the token regex; "
                "decided to patch the character class rather than rewrite.")


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ✅ {name}")
    else:
        _failed += 1
        print(f"  ❌ {name}")


class _GateEnv:
    """Set the gate knobs deterministically for a test, restore after."""

    def __init__(self, f4=None, done=None):
        self.values = {"LEVIATHAN_F4_CONTEXT_GATE": f4,
                       "LEVIATHAN_DONE_GATE": done}

    def __enter__(self):
        self.saved = {k: os.environ.get(k) for k in self.values}
        for k, v in self.values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def __exit__(self, *a):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_grader():
    print("grade_subtask_context element detection:")
    c, missing = grade_subtask_context("")
    check("empty context scores 0 with all 5 missing",
          c == 0 and len(missing) == 5)
    c, _ = grade_subtask_context("look at run_cognitive.py and db.py")
    check("file paths detected", c >= 1)
    c, _ = grade_subtask_context("use ```def foo():``` as the shape")
    check("code snippets detected", c >= 1)
    c, _ = grade_subtask_context("we found the cause and decided a fix; "
                                 "rejected the rewrite")
    check("findings+decisions+rejected detected", c == 3)
    c, missing = grade_subtask_context(THIN_CONTEXT)
    check("thin context grades below the bar", c < F4_REQUIRED_ELEMENTS)
    c, missing = grade_subtask_context(RICH_CONTEXT)
    check("rich context grades at/above the bar",
          c >= F4_REQUIRED_ELEMENTS)


def test_gate_mode_resolution():
    print("f4_context_gate_mode knob resolution:")
    with _GateEnv(f4=None, done=None):
        check("default is enforce", f4_context_gate_mode() == "enforce")
    with _GateEnv(f4=None, done="warn"):
        check("follows the done-gate ramp", f4_context_gate_mode() == "warn")
    with _GateEnv(f4="off", done="enforce"):
        check("own knob overrides the ramp", f4_context_gate_mode() == "off")


def test_thin_scoping():
    print("f4_thin_code_subtasks scoping (code-domain only):")
    subs = [
        SubStrategy(goal="thin code", context=THIN_CONTEXT, domain="code"),
        SubStrategy(goal="thin prose", context=THIN_CONTEXT, domain="prose"),
        SubStrategy(goal="rich code", context=RICH_CONTEXT, domain="code"),
    ]
    thin = f4_thin_code_subtasks(subs)
    check("only the thin CODE subtask is an offender",
          len(thin) == 1 and thin[0][0] == 0)
    check("offender carries count and missing elements",
          thin[0][2] < F4_REQUIRED_ELEMENTS and len(thin[0][3]) > 0)


# ---------------------------------------------------------------------------
# run_brainstormer legs — scripted _call_api, no network.
# ---------------------------------------------------------------------------

def _decide(subtask_contexts):
    decision = {
        "mode": "decomposition",
        "subtasks": [
            {"goal": f"subtask {i}", "context": ctx, "domain": "code"}
            for i, ctx in enumerate(subtask_contexts)
        ],
    }
    return json.dumps({
        "thought_process": "decomposing now",
        "action": "decide",
        "decision": json.dumps(decision),
    })


def _explore_step():
    return json.dumps({
        "thought_process": "looking around",
        "action": "run_bash_readonly",
        "bash_command": "ls",
    })


def make_brainstormer(script):
    from prompt_loader import PromptLoader
    loader = PromptLoader(os.path.join(REPO, "prompts"))
    runner = AgentRunner(role="brainstormer", prompt_loader=loader,
                         client=object(), model="dummy")
    seq = iter(script)
    seen_last = []

    def fake_call_api(messages, response_format):
        seen_last.append(messages[-1]["content"])
        return next(seq)

    runner._call_api = fake_call_api
    return runner, seen_last


def test_inloop_reject_then_enrich():
    print("in-loop reject → enrich → accept (constraint a):")
    with _GateEnv(f4="enforce"):
        runner, seen = make_brainstormer(
            [_decide([THIN_CONTEXT]), _decide([RICH_CONTEXT])])
        out, trajectory = runner.run_brainstormer("CONTEXT")
    check("enriched decomposition accepted",
          out is not None and out.mode == "decomposition")
    check("accepted decision carries the rich context",
          out is not None and out.subtasks[0].context == RICH_CONTEXT)
    check("rejection message reached the model",
          any("DECOMPOSITION REJECTED" in m for m in seen))
    check("trajectory records the rejection",
          "Decision rejected (F4 gate)" in trajectory)


def test_inloop_warn_lets_thin_through():
    print("warn mode lets a thin decomposition through:")
    with _GateEnv(f4="warn"):
        runner, seen = make_brainstormer([_decide([THIN_CONTEXT])])
        out, _ = runner.run_brainstormer("CONTEXT")
    check("thin decomposition accepted under warn",
          out is not None and out.mode == "decomposition")
    check("no rejection message injected",
          not any("DECOMPOSITION REJECTED" in m for m in seen))


def test_inloop_noncode_not_enforced():
    print("non-code thin subtask not enforced:")
    decision = json.dumps({
        "mode": "decomposition",
        "subtasks": [
            {"goal": "write summary", "context": THIN_CONTEXT,
             "domain": "prose"}
        ],
    })
    step = json.dumps({"thought_process": "deciding", "action": "decide",
                       "decision": decision})
    with _GateEnv(f4="enforce"):
        runner, _ = make_brainstormer([step])
        out, _ = runner.run_brainstormer("CONTEXT")
    check("thin prose decomposition accepted under enforce",
          out is not None and out.mode == "decomposition")


def test_forced_thin_refused():
    print("forced thin code decomposition refused → idle (constraint b):")
    with _GateEnv(f4="enforce"):
        runner, seen = make_brainstormer(
            [_explore_step(), _decide([THIN_CONTEXT])])
        runner.refresh_prompt = lambda: None  # keep max_steps pinned
        runner.max_steps = 1
        out, trajectory = runner.run_brainstormer("CONTEXT")
    check("forced thin decomposition returns None", out is None)
    check("trajectory records the forced refusal",
          "Forced Decision REFUSED" in trajectory)


def test_forced_rich_still_lands():
    print("forced RICH decomposition still lands (regression):")
    with _GateEnv(f4="enforce"):
        runner, _ = make_brainstormer(
            [_explore_step(), _decide([RICH_CONTEXT])])
        runner.refresh_prompt = lambda: None
        runner.max_steps = 1
        out, _ = runner.run_brainstormer("CONTEXT")
    check("forced rich decomposition accepted",
          out is not None and out.mode == "decomposition")


# ---------------------------------------------------------------------------
# Handler creation-time backstop.
# ---------------------------------------------------------------------------

def _run_handler_decomposition(contexts_domains):
    from handler import _handle_decomposition
    from matrix_client import MockMatrixClient

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db = MiniDatabase(path)
    try:
        db.create_task("task_root", "the project", parent_id=None)
        output = BrainstormerOutput(
            mode="decomposition",
            subtasks=[
                SubStrategy(goal=f"sub {i}", context=ctx, domain=dom)
                for i, (ctx, dom) in enumerate(contexts_domains)
            ],
        )
        _handle_decomposition(
            output, db, MockMatrixClient(), None, None, None,
            {"id": "task_root"},
        )
        return [t["goal"] for t in db.get_children("task_root")]
    finally:
        os.remove(path)


def test_handler_enforce_skips_thin_code():
    print("handler backstop: enforce skips thin code, keeps the rest:")
    with _GateEnv(f4="enforce"):
        goals = _run_handler_decomposition([
            (THIN_CONTEXT, "code"),
            (RICH_CONTEXT, "code"),
            (THIN_CONTEXT, "general"),
        ])
    check("thin code subtask NOT created", "sub 0" not in goals)
    check("rich code subtask created", "sub 1" in goals)
    check("thin general subtask still created (warn-only scope)",
          "sub 2" in goals)


def test_handler_warn_creates_thin_code():
    print("handler backstop: warn mode still creates thin code:")
    with _GateEnv(f4="warn"):
        goals = _run_handler_decomposition([(THIN_CONTEXT, "code")])
    check("thin code subtask created under warn", "sub 0" in goals)


if __name__ == "__main__":
    test_grader()
    test_gate_mode_resolution()
    test_thin_scoping()
    test_inloop_reject_then_enrich()
    test_inloop_warn_lets_thin_through()
    test_inloop_noncode_not_enforced()
    test_forced_thin_refused()
    test_forced_rich_still_lands()
    test_handler_enforce_skips_thin_code()
    test_handler_warn_creates_thin_code()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
