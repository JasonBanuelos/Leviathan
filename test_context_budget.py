"""Standalone tests for the context budgets derived from the served window
(ENGINEERING_PRACTICE §11, friction rows F1-F5; OPEN_ITEMS #55).

Run: python3 test_context_budget.py
Offline: no API client is ever called. Exit code 0 = all pass.

What is pinned here, and why:
- every family in the model table has a served window, and the derived
  numbers are the documented ones;
- LEVIATHAN_CONTEXT_SIZING=legacy and the per-number pins restore the
  pre-2026-09-24 constants;
- the brainstormer's first API call carries its whole context manifest.
  The old pruner cut messages[1] to 8,000 chars before the first call in
  every normal cycle; that is the regression this file exists to stop;
- legacy mode keeps the same last-10 window the old pruner kept;
- budget pruning cuts to the low-water mark, never touches messages[0:2],
  and counts elided messages across repeated prunes;
- no fixed 80K survives in agents.py outside the named legacy constant.
"""

import ast
import os
import sys

import agents
from agents import (
    AgentRunner,
    HISTORY_LOW_WATER,
    LEGACY_BRAINSTORMER_KEEP_LAST,
    _FAMILY_CONTEXT_TOKENS,
    _MODEL_FAMILIES,
    context_budget_tokens,
    converge_notice_step,
    family_for_model,
    max_steps_for_role,
    prompt_soft_cap_tokens,
    prune_history,
    served_context_tokens,
    step_rhythm,
    worker_action_budget,
)
from prompt_loader import PromptLoader

_ENV_KEYS = [
    "LEVIATHAN_CONTEXT_SIZING", "LEVIATHAN_PROMPT_SOFT_CAP_TOKENS",
    "LEVIATHAN_CONTEXT_BUDGET_TOKENS", "LEVIATHAN_HISTORY_MSG_CHARS",
    "LEVIATHAN_HISTORY_KEEP_LAST", "LEVIATHAN_MAX_STEPS_BRAINSTORMER",
    "LEVIATHAN_MAX_STEPS_WORKER", "LEVIATHAN_STEP_RHYTHM",
    "LEVIATHAN_MODEL_FAMILY", "MINI_VT_MODEL", "MINI_VT_MODEL_BRAINSTORMER",
    "MINI_VT_MODEL_WORKER",
]


class _env:
    """Set env vars for one test and restore everything afterwards."""

    def __init__(self, **values):
        self.values = values

    def __enter__(self):
        self.saved = {k: os.environ.get(k) for k in _ENV_KEYS}
        for k in _ENV_KEYS:
            os.environ.pop(k, None)
        for k, v in self.values.items():
            os.environ[k] = str(v)
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return False


def _runner(role, model="GLM-5.3"):
    # client=object(): the constructor must not need an API key, and any
    # accidental call fails loudly instead of reaching the network.
    return AgentRunner(role=role, prompt_loader=PromptLoader("prompts"),
                       client=object(), model=model)


def _msgs(n_rest, rest_chars=1000, head1_chars=100):
    msgs = [{"role": "system", "content": "S" * 500},
            {"role": "user", "content": "M" * head1_chars}]
    for i in range(n_rest):
        role = "assistant" if i % 2 == 0 else "user"
        msgs.append({"role": role, "content": f"{i:04d}" + "x" * (rest_chars - 4)})
    return msgs


# ── The table and the derived numbers ──────────────────────────────────────

def test_every_family_has_a_served_window():
    assert set(_FAMILY_CONTEXT_TOKENS) == set(_MODEL_FAMILIES), (
        f"families without a window: "
        f"{set(_MODEL_FAMILIES) ^ set(_FAMILY_CONTEXT_TOKENS)}")


def test_soft_cap_per_family():
    with _env():
        assert prompt_soft_cap_tokens("GLM-5.3") == 96_000
        assert prompt_soft_cap_tokens("gpt-oss-120b-thinking-low") == 96_000
        # The 256K ceiling binds only where the served window is larger.
        assert prompt_soft_cap_tokens("DeepSeek-V4.1-Flash") == 256_000


def test_unknown_model_takes_configured_family_window():
    with _env(LEVIATHAN_MODEL_FAMILY="DeepSeek-V4.1-Flash"):
        assert family_for_model("not-a-served-id") is None
        assert served_context_tokens("not-a-served-id") == 1_000_000


def test_context_budget_is_a_quarter_of_the_cap():
    with _env():
        assert context_budget_tokens("GLM-5.3") == 24_000
        assert context_budget_tokens("DeepSeek-V4.1-Flash") == 64_000


def test_legacy_switch_restores_old_constants():
    with _env(LEVIATHAN_CONTEXT_SIZING="legacy"):
        assert prompt_soft_cap_tokens("GLM-5.3") == 80_000
        assert prompt_soft_cap_tokens("DeepSeek-V4.1-Flash") == 80_000
        assert context_budget_tokens("GLM-5.3") == 8_000


def test_pins_override_derivation():
    with _env(LEVIATHAN_PROMPT_SOFT_CAP_TOKENS="80000",
              LEVIATHAN_CONTEXT_BUDGET_TOKENS="8000"):
        assert prompt_soft_cap_tokens("DeepSeek-V4.1-Flash") == 80_000
        assert context_budget_tokens("DeepSeek-V4.1-Flash") == 8_000
    with _env(LEVIATHAN_PROMPT_SOFT_CAP_TOKENS="not-a-number"):
        assert prompt_soft_cap_tokens("GLM-5.3") == 96_000, \
            "an unparseable pin must fall back to the derivation"


# ── The regression: messages[1] reaches the model whole ────────────────────

def test_prune_never_truncates_the_initial_prompt():
    big = 40_000
    for sizing in ("window", "legacy"):
        with _env(LEVIATHAN_CONTEXT_SIZING=sizing):
            r = _runner("brainstormer")
            msgs = _msgs(30, rest_chars=9_000, head1_chars=big)
            out = r._prune_brainstormer_messages(msgs)
            assert len(out[1]["content"]) == big, (
                f"{sizing}: messages[1] cut to {len(out[1]['content'])}")
            assert out[0]["content"] == msgs[0]["content"]


class _Stop(Exception):
    pass


def test_first_brainstormer_call_carries_the_whole_manifest():
    """End to end through run_brainstormer: capture the first API call."""
    manifest = "## Context manifest\n" + ("m" * 39_000) + "\nNEW MESSAGES FROM JASON: tail"
    with _env():
        r = _runner("brainstormer")
        seen = {}

        def _capture(messages, response_format):
            seen["messages"] = [dict(m) for m in messages]
            raise _Stop()

        r._call_api = _capture
        try:
            r.run_brainstormer(user_content=manifest)
        except _Stop:
            pass
    assert "messages" in seen, "run_brainstormer never reached the API"
    first_user = seen["messages"][1]["content"]
    assert first_user == manifest, (
        f"manifest reached the model at {len(first_user)} of "
        f"{len(manifest)} chars")
    assert first_user.endswith("tail")


# ── History pruning ────────────────────────────────────────────────────────

def _old_prune(messages, keep_last=10, max_user_chars=8000):
    """The pre-2026-09-24 algorithm, minus its messages[1] truncation, for
    comparing the window it kept."""
    n = len(messages)
    if n <= 2 + keep_last:
        return messages[2:]
    return messages[-keep_last:]


def test_legacy_window_matches_the_old_pruner():
    with _env(LEVIATHAN_CONTEXT_SIZING="legacy"):
        r = _runner("brainstormer")
        for n_rest in (0, 5, 10, 11, 23, 40):
            msgs = _msgs(n_rest, rest_chars=500)
            out = r._prune_brainstormer_messages(msgs)
            kept = [m for m in out[2:] if not m["content"].startswith(
                agents.HISTORY_ELIDED_MARKER)]
            expected = _old_prune(msgs)
            assert [m["content"] for m in kept] == [m["content"] for m in expected], (
                f"n_rest={n_rest}: window differs")
    assert LEGACY_BRAINSTORMER_KEEP_LAST == 10


def test_budget_prune_is_a_noop_under_budget():
    msgs = _msgs(20, rest_chars=1000)
    out = prune_history(msgs, budget_chars=100_000, msg_cap_chars=50_000)
    assert out == msgs


def test_budget_prune_cuts_to_low_water_and_counts():
    msgs = _msgs(40, rest_chars=1000)          # 40K chars of history
    out = prune_history(msgs, budget_chars=30_000, msg_cap_chars=50_000)
    placeholder, kept = out[2], out[3:]
    assert placeholder["content"].startswith(agents.HISTORY_ELIDED_MARKER)
    kept_chars = sum(len(m["content"]) for m in kept)
    assert kept_chars <= 30_000 * HISTORY_LOW_WATER, kept_chars
    dropped = 40 - len(kept)
    assert f"{dropped} earlier" in placeholder["content"]
    # The newest message always survives.
    assert kept[-1]["content"] == msgs[-1]["content"]
    # A second prune after more growth reports the running total.
    grown = out + [{"role": "user", "content": "y" * 20_000}]
    again = prune_history(grown, budget_chars=30_000, msg_cap_chars=50_000)
    count = int(again[2]["content"].split(" ", 2)[1])
    assert count > dropped, (count, dropped)
    assert sum(1 for m in again if m["content"].startswith(
        agents.HISTORY_ELIDED_MARKER)) == 1, "exactly one placeholder"


def test_message_cap_hits_user_history_only():
    msgs = [{"role": "system", "content": "S" * 50_000},
            {"role": "user", "content": "M" * 50_000},
            {"role": "assistant", "content": "A" * 50_000},
            {"role": "user", "content": "U" * 50_000}]
    out = prune_history(msgs, budget_chars=10 ** 9, msg_cap_chars=8_000)
    assert len(out[0]["content"]) == 50_000
    assert len(out[1]["content"]) == 50_000
    assert len(out[2]["content"]) == 50_000, "assistant turns are not capped"
    assert len(out[3]["content"]) <= 8_000


def test_structural_pruning_leaves_the_force_flush_in_charge():
    with _env():
        r = _runner("brainstormer")
        msgs = _msgs(120, rest_chars=6_000)     # ~720K chars, far over budget
        out = r._prune_brainstormer_messages(msgs, structural=True)
        assert len(out) == len(msgs), "structural history must not be dropped"


def test_worker_prunes_by_budget_and_not_in_legacy():
    msgs = _msgs(80, rest_chars=10_000)          # ~800K chars of observations
    with _env():
        out = _runner("worker")._prune_messages(msgs)
        assert len(out) < len(msgs)
        assert out[1]["content"] == msgs[1]["content"]
    with _env(LEVIATHAN_CONTEXT_SIZING="legacy"):
        out = _runner("worker")._prune_messages(msgs)
        assert out == msgs, "legacy workers never pruned"


# ── Step caps, rhythm, and the worker budget in the prompt ─────────────────

def test_step_caps_come_from_yaml_unless_pinned():
    with _env():
        assert _runner("brainstormer").max_steps == 60
        assert _runner("worker").max_steps == 60
    with _env(LEVIATHAN_MAX_STEPS_BRAINSTORMER="40", LEVIATHAN_MAX_STEPS_WORKER="30"):
        assert _runner("brainstormer").max_steps == 40
        assert _runner("worker").max_steps == 30
        assert max_steps_for_role("reviewer", 6) == 6


def test_rhythm_default_and_converge_step():
    with _env():
        assert step_rhythm() == "budget"
    with _env(LEVIATHAN_STEP_RHYTHM="fixed"):
        assert step_rhythm() == "fixed"
    assert converge_notice_step(60) == 53
    assert converge_notice_step(40) == 35
    assert converge_notice_step(12) == 9


def _notice_steps(rhythm_env):
    """Drive run_brainstormer to its cap with a stub that never decides and
    return {notice: first step whose call carried it}."""
    import json
    with _env(**rhythm_env):
        r = _runner("brainstormer")
        first_seen = {}
        step = {"n": 0}

        def _fake(messages, response_format):
            step["n"] += 1
            for m in messages:
                if m["role"] != "user":
                    continue
                for key in ("END OF PHASE", "⏳", "FINAL STEP APPROACHING"):
                    if key in m["content"] and key not in first_seen:
                        first_seen[key] = step["n"]
            return json.dumps({"thought_process": "t", "action": "get_current_time"})

        r._call_api = _fake
        r.run_brainstormer(user_content="ctx")
        return first_seen, r.max_steps


def test_budget_rhythm_sends_only_the_two_notices():
    seen, cap = _notice_steps({})
    assert cap == 60
    assert "END OF PHASE" not in seen, "fixed phase nudges leaked into budget mode"
    assert seen.get("⏳") == converge_notice_step(60) == 53, seen
    assert seen.get("FINAL STEP APPROACHING") == 59, seen


def test_fixed_rhythm_restores_the_old_nudges():
    seen, cap = _notice_steps({"LEVIATHAN_STEP_RHYTHM": "fixed",
                               "LEVIATHAN_MAX_STEPS_BRAINSTORMER": "40"})
    assert cap == 40
    assert seen.get("END OF PHASE") == 5, seen
    assert "⏳" not in seen
    assert seen.get("FINAL STEP APPROACHING") == 39, seen


def test_worker_action_budget_keeps_the_old_ratio():
    assert worker_action_budget(30) == 8, "the old prompt's ~8 for 30 steps"
    assert worker_action_budget(60) == 16


def test_brainstormer_prompt_reads_the_worker_cap():
    with _env():
        text = _runner("brainstormer").system_prompt
        assert "@@" not in text, "an unrendered token reached the model"
        assert "HARD 60-step" in text and "~16 substantive" in text
    with _env(LEVIATHAN_MAX_STEPS_WORKER="30"):
        text = _runner("brainstormer").system_prompt
        assert "HARD 30-step" in text and "~8 substantive" in text


def test_prompts_carry_no_fixed_step_ranges():
    # The budget rhythm has no step numbers for the prose to fall out of
    # step with (the 2026-05-28 bring-up failure).
    import yaml
    text = yaml.safe_load(open("prompts/brainstormer.yaml"))["system_prompt"]
    for stale in ("Steps 1-5", "Steps 6-28", "Steps 29-35", "Steps 36-40",
                  "You have 40 steps total", "80,000-token", "pct_80k"):
        assert stale not in text, f"stale step/cap prose in the prompt: {stale!r}"
    addendum = yaml.safe_load(open("prompts/brainstormer.yaml"))["structural_mode_addendum"]
    assert "pct_80k" not in addendum and "80,000" not in addendum


def test_no_fixed_80k_left_in_agents():
    src = open("agents.py").read()
    tree = ast.parse(src)
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and node.value in (80_000, 80000.0):
            offenders.append(node.lineno)
    legacy_line = next(i + 1 for i, line in enumerate(src.splitlines())
                       if line.startswith("LEGACY_PROMPT_SOFT_CAP_TOKENS"))
    assert offenders == [legacy_line], (
        f"80K literals outside LEGACY_PROMPT_SOFT_CAP_TOKENS: {offenders}")
    assert "pct_80k =" not in src and "live_pct_80k" not in src


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ✅ {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  ❌ {t.__name__}: {e}")
        except Exception as e:
            failed += 1
            print(f"  💥 {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{'❌ FAIL' if failed else '✅ PASS'} — "
          f"{len(tests) - failed}/{len(tests)} tests passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
