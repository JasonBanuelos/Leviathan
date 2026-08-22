#!/usr/bin/env python3
"""A crashed structural cycle must release its claim as 'needed', not 'failed'.

Until 2026-08-22 the teardown in _run_brainstormer_cycle wrote 'failed' when
the cycle raised. That conflated "the cycle died" with "this goal cannot be
decomposed as stated". The structural dispatcher only picks up 'needed', and
nothing moves a goal off 'failed', so one transient API fault parked a goal
permanently.

Observed live on goal_b042b18f: chosen by the system's own self-direction
deliberation, claimed by a structural cycle, cycle died on a double
empty-stream fault, goal locked out of dispatch with a drift flag re-firing
forever.

Run: python3 test_crash_release_needed.py
"""
import os, sys, tempfile

os.environ.setdefault("LEVIATHAN_DONE_GATE", "off")
_failures = []


def check(label, cond):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        _failures.append(label)


def main():
    from db import MiniDatabase

    tmp = tempfile.mktemp(suffix=".db")
    db = MiniDatabase(tmp)

    print("db-level contract:")
    db.create_goal(goal_id="goal_x", description="a destination",
                   priority=90, kind="destination")
    db.set_decomposition_status("goal_x", "needed")
    # No claim taken: set_decomposition_status refuses while a claim is
    # in_progress ("use release_decomposition"), and these checks are about
    # which status the crash branch writes, not about claim lifecycle.
    # 'needed' and 'failed' are the two the crash branch chooses between.
    # 'satisfied' is deliberately NOT exercised here: the guard refuses it on
    # a childless goal ("nothing was decomposed") — that is the
    # anti-phantom-completion protection doing its job, and testing around it
    # would mean forcing a state the system correctly prevents.
    for status in ("needed", "failed"):
        db.set_decomposition_status("goal_x", status)
        got = db.get_goal("goal_x")["decomposition_status"]
        check(f"decomposition_status can be set to {status!r}", got == status)

    print("dispatcher reachability:")
    # A goal is only picked up for a structural cycle when it is 'needed'.
    db.set_decomposition_status("goal_x", "failed")
    check("'failed' is NOT 'needed' (so it cannot dispatch)",
          db.get_goal("goal_x")["decomposition_status"] != "needed")
    db.set_decomposition_status("goal_x", "needed")
    check("'needed' is dispatchable",
          db.get_goal("goal_x")["decomposition_status"] == "needed")

    print("the teardown ladder in run_cognitive.py:")
    src = open("run_cognitive.py").read()
    i = src.index("Release a structural claim (if any)")
    block = src[i:i + 3000]
    crash = block.index("if cycle_failed or bs_output is None:")
    after = block[crash:crash + 200]
    check("crash branch releases 'needed', not 'failed'",
          'final_status = "needed"' in after)
    check("crash branch no longer writes 'failed'",
          'final_status = "failed"' not in after)
    check("terminal_status is still honoured (the real 'failed' route)",
          'getattr(bs_output, "terminal_status", None)' in block)
    check("default is still 'satisfied'", '"satisfied"' in block)

    try:
        os.unlink(tmp)
    except OSError:
        pass

    print()
    if _failures:
        print(f"FAILED ({len(_failures)}): {', '.join(_failures)}")
        sys.exit(1)
    print("all crash-release checks passed")


if __name__ == "__main__":
    main()
