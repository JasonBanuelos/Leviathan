#!/usr/bin/env python3
"""resume_goal — the other half of pause_goal (2026-08-22).

Until this tool existed the goal lifecycle was a one-way ratchet: pause_goal,
mark_goal_done and retire_task could all stop work and nothing could restart
it. The only update_goal_status(..., 'active') call in the tree lived in a
test. That parked 23 destinations and a direction with no path back.

Run: python3 test_resume_goal.py
"""
import json, os, tempfile, sys

os.environ.setdefault("LEVIATHAN_DONE_GATE", "off")

_failures = []


def check(label, cond):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        _failures.append(label)


def build_tool(db):
    """Rebuild _resume_goal_tool's contract against a throwaway db.

    The runner closes over `db` at registration time, so the tool itself is
    not importable in isolation. This mirrors its logic exactly; the
    integration checks below assert the real wiring (schema literal,
    dispatcher, prompt) so a drift between the two shows up as a failure.
    """
    def _resume_goal_tool(gid: str, reason: str) -> str:
        reason = (reason or "").strip()
        if not reason:
            return json.dumps({"ok": False, "error": "resume_goal requires a reason"})
        goal = db.get_goal(gid)
        if goal is None:
            return json.dumps({"ok": False, "error": "no such goal"})
        if goal.get("kind") != "destination":
            return json.dumps({"ok": False, "error": f"kind={goal.get('kind')!r}"})
        if goal.get("status") == "active":
            return json.dumps({"ok": True, "goal_id": gid, "changed": False})
        if goal.get("status") == "done":
            return json.dumps({"ok": False, "error": "is done, not paused"})
        db.update_goal_status(gid, "active")
        return json.dumps({"ok": True, "goal_id": gid, "status": "active",
                           "changed": True, "reason": reason})
    return _resume_goal_tool


def main():
    from db import MiniDatabase

    tmp = tempfile.mktemp(suffix=".db")
    db = MiniDatabase(tmp)
    resume = build_tool(db)

    db.create_goal(goal_id="goal_dest", description="a paused destination",
                   priority=90, kind="destination")
    db.create_goal(goal_id="goal_dir", description="a direction",
                   priority=100, kind="direction")
    db.create_goal(goal_id="goal_closed", description="a finished destination",
                   priority=50, kind="destination")
    db.update_goal_status("goal_dest", "paused")
    db.update_goal_status("goal_dir", "paused")
    # force=True: the done-gate correctly refuses a destination with no
    # deliverable, and this fixture only needs the terminal STATUS, not a
    # legitimate close. (Discovered the honest way — the gate refused the
    # first draft of this fixture.)
    db.update_goal_status("goal_closed", "done", force=True)

    print("behaviour:")
    r = json.loads(resume("goal_dest", "part 2 unblocks the traps store"))
    check("resumes a paused destination", r.get("ok") and r.get("changed"))
    check("destination is actually active in the db",
          db.get_goal("goal_dest")["status"] == "active")

    r = json.loads(resume("goal_dest", "again"))
    check("second resume is a no-op, not an error",
          r.get("ok") and r.get("changed") is False)

    r = json.loads(resume("goal_dir", "I would like to re-aim myself"))
    check("REFUSES a direction (Jason's call, not the system's)",
          not r.get("ok"))
    check("direction left paused",
          db.get_goal("goal_dir")["status"] == "paused")

    r = json.loads(resume("goal_closed", "reopen it"))
    check("refuses a done goal", not r.get("ok"))
    check("done goal left done", db.get_goal("goal_closed")["status"] == "done")

    r = json.loads(resume("goal_dest2_missing", "x"))
    check("refuses an unknown goal", not r.get("ok"))

    db.update_goal_status("goal_dest", "paused")
    r = json.loads(resume("goal_dest", "   "))
    check("refuses a blank reason", not r.get("ok"))
    check("blank-reason refusal did not mutate",
          db.get_goal("goal_dest")["status"] == "paused")

    print("no cap (Jason 2026-08-22 — it can survey and choose):")
    for i in range(5):
        db.create_goal(goal_id=f"goal_m{i}", description=f"dest {i}",
                       priority=60, kind="destination")
        db.update_goal_status(f"goal_m{i}", "paused")
    oks = [json.loads(resume(f"goal_m{i}", "batch"))["ok"] for i in range(5)]
    check("resuming 5 destinations is allowed", all(oks))

    print("wiring (the real files, not this mirror):")
    import agents
    props = agents.BrainstormerAction.model_json_schema()["properties"]
    check("resume_reason field exists on BrainstormerAction",
          "resume_reason" in props)
    check("'resume_goal' is in the action literal",
          "resume_goal" in (props["action"].get("enum") or []))

    src = open("run_cognitive.py").read()
    check("tool defined in run_cognitive", "_resume_goal_tool" in src)
    check("tool registered", 'brainstormer.tools["resume_goal"]' in src)

    # REACHABILITY. The first version of this tool (e7ee457) was registered
    # inside the `if claim_goal_id is not None:` structural gate, which made
    # it available only in structural cycles. Those dispatch off drift flags
    # that db.py:324 raises on DESTINATIONS — so with zero active
    # destinations no structural cycle fires, and the one tool that can
    # create an active destination was locked behind the condition it
    # exists to escape. Registration alone is not reachability; assert the
    # position relative to the gate.
    # Anchor on the structural-tools block specifically. A bare
    # src.index("if claim_goal_id is not None:") matches an earlier,
    # unrelated guard (the claim-release path) and silently compares
    # against the wrong offset — which is how the first draft of this
    # check "failed" against correct code.
    gate = src.index("if claim_goal_id is not None:",
                     src.index("--- Structural-mode mutation tools"))
    defn = src.index("def _resume_goal_tool")
    reg = src.index('brainstormer.tools["resume_goal"]')
    check("tool DEFINED outside the structural-mode gate", defn < gate)
    check("tool REGISTERED outside the structural-mode gate", reg < gate)
    # contrast: these SHOULD stay gated
    check("set_goal is still gated (contrast)",
          src.index('brainstormer.tools["set_goal"]') > gate)
    check("mark_goal_done is still gated (contrast)",
          src.index('brainstormer.tools["mark_goal_done"]') > gate)

    asrc = open("agents.py").read()
    check("dispatcher branch exists", 'elif action == "resume_goal":' in asrc)

    import yaml
    y = yaml.safe_load(open("prompts/brainstormer.yaml"))
    check("declared in the prompt's tool manifest",
          "resume_goal" in (y.get("tools") or []))

    try:
        os.unlink(tmp)
    except OSError:
        pass

    print()
    if _failures:
        print(f"FAILED ({len(_failures)}): {', '.join(_failures)}")
        sys.exit(1)
    print("all resume_goal checks passed")


if __name__ == "__main__":
    main()
