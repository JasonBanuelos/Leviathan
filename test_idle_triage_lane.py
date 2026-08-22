#!/usr/bin/env python3
"""The idle branch must have a 'what should I do?' lane.

Until 2026-08-22 the no-project/no-message branch tried structural, then
deliberation, then fell straight to sleep() — firing ZERO brainstormer
cycles. With all three gates shut the system could not think about what to
take up. Observed live: an active direction, 23 paused destinations it was
allowed to reopen, and zero API calls for ~5 hours. Nothing was broken;
there was simply no cycle in which to notice.

Run: python3 test_idle_triage_lane.py
"""
import os, sys, time

os.environ.setdefault("LEVIATHAN_DONE_GATE", "off")
_failures = []


def check(label, cond):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        _failures.append(label)


def main():
    import run_cognitive as rc

    print("lane exists and is paced:")
    check("_attempt_idle_triage_cycle defined",
          callable(getattr(rc, "_attempt_idle_triage_cycle", None)))
    check("IDLE_TRIAGE_PACE_S present", hasattr(rc, "IDLE_TRIAGE_PACE_S"))
    check("pace is generous (>= 300s — the idle poll is 5s)",
          rc.IDLE_TRIAGE_PACE_S >= 300)
    check("pace is env-tunable",
          "LEVIATHAN_IDLE_TRIAGE_PACE_S" in open("run_cognitive.py").read())

    print("pacing actually gates (this is what stops a 5s hot loop):")
    calls = {"n": 0}

    def _fake_cycle(**kw):
        calls["n"] += 1

    real = rc._run_brainstormer_cycle
    rc._run_brainstormer_cycle = _fake_cycle
    rc._last_idle_triage_at = 0.0
    try:
        kw = dict(db=None, brainstormer=None, context_builder=None,
                  loader=None, matrix=None, worker_runner=None,
                  reviewer_runner=None)
        first = rc._attempt_idle_triage_cycle(**kw)
        second = rc._attempt_idle_triage_cycle(**kw)
        third = rc._attempt_idle_triage_cycle(**kw)
        check("first call dispatches", first is True and calls["n"] == 1)
        check("immediate re-calls are refused", second is False and third is False)
        check("only ONE cycle ran across three attempts", calls["n"] == 1)

        # wind the clock back past the window
        rc._last_idle_triage_at = time.time() - (rc.IDLE_TRIAGE_PACE_S + 1)
        fourth = rc._attempt_idle_triage_cycle(**kw)
        check("dispatches again once the window elapses",
              fourth is True and calls["n"] == 2)

        # a raising cycle must not take the loop down
        def _boom(**kw):
            raise RuntimeError("simulated cycle failure")
        rc._run_brainstormer_cycle = _boom
        rc._last_idle_triage_at = time.time() - (rc.IDLE_TRIAGE_PACE_S + 1)
        try:
            got = rc._attempt_idle_triage_cycle(**kw)
            check("a raising cycle is caught, not propagated", got is True)
        except Exception:
            check("a raising cycle is caught, not propagated", False)
    finally:
        rc._run_brainstormer_cycle = real

    print("ladder order in the idle branch:")
    src = open("run_cognitive.py").read()
    i = src.index("No project, no messages")
    # window must clear the explanatory comment block, or time.sleep falls
    # outside it and the order checks silently compare against -1
    branch = src[i:i + 5000]
    p_struct = branch.find("_attempt_structural_cycle")
    p_delib = branch.find("_attempt_deliberation_cycle")
    p_triage = branch.find("_attempt_idle_triage_cycle")
    p_sleep = branch.find("time.sleep(IDLE_POLL_INTERVAL)")
    check("structural before deliberation", 0 <= p_struct < p_delib)
    check("deliberation before triage", 0 <= p_delib < p_triage)
    check("triage before sleep", 0 <= p_triage < p_sleep)
    check("sleep is still the last resort", p_sleep > 0)

    print("reachability of the tool this lane exists to enable:")
    gate = src.index("if claim_goal_id is not None:",
                     src.index("--- Structural-mode mutation tools"))
    check("resume_goal is registered outside the structural gate, so a "
          "triage cycle can use it",
          src.index('brainstormer.tools["resume_goal"]') < gate)

    print()
    if _failures:
        print(f"FAILED ({len(_failures)}): {', '.join(_failures)}")
        sys.exit(1)
    print("all idle-triage checks passed")


if __name__ == "__main__":
    main()
