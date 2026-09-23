"""Tests for the notices code writes to Jason (OPEN_ITEMS #53).

From the first version of the system, handler.py named things by id in its
own messages ("🎯 Created goal: goal_…", "✅ Marked goal as done: goal_…",
"📋 Created 2 subtasks: task_…, task_…"), and the boot message named
self-changes by ledger id ("…confirmed in effect after restart:
chg_e57aeba0" — sent for real, see PROMOTION_LEDGER_FINDINGS Q3). Now each
names what it is about, the subtask list is not sent at all, and these
notices skip the two checks that would drop them for reasons their wording
can't fix.

Offline: real handlers, real Locutus gate, temp DB, mock matrix.
Run: python3 test_handler_notifications.py
"""
import contextlib
import os
import tempfile

import db as dbmod
from db import MiniDatabase
from agents import BrainstormerOutput, HandlerResult
from matrix_client import MockMatrixClient
import handler
import run_cognitive as rc
from promotion import PromotionLedger, STATE_PROMOTED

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


@contextlib.contextmanager
def env(**kv):
    old = {k: os.environ.get(k) for k in kv}
    for k, v in kv.items():
        os.environ[k] = v
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@contextlib.contextmanager
def done_gate(mode):
    saved = dbmod.DONE_GATE_MODE
    dbmod.DONE_GATE_MODE = mode
    try:
        yield
    finally:
        dbmod.DONE_GATE_MODE = saved


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db = MiniDatabase(path)
    db.set_available_until("2099-01-01 00:00:00")  # door open
    return db, path


# Ten-plus words: long enough for the handler's 10-word-phrase duplicate
# check to see "🎯 New goal: X" and "✅ Goal done: X" as the same message.
GOAL = ("Make the weekly progress report readable on a phone without "
        "opening any other file")


def test_goal_created_then_done():
    print("goal created, then done the same day — both named, both sent:")
    db, path = make_db()
    mx = MockMatrixClient()
    try:
        with env(LEVIATHAN_SALIENCE_GATE="enforce",
                 LEVIATHAN_GOAL_CREATION_GATE="warn"), done_gate("off"):
            out = BrainstormerOutput(mode="set_goal", goal_description=GOAL)
            handler._handle_set_goal(out, db, mx, None, None, None, None)
            check("new goal named by its description",
                  mx._sent == [f"🎯 New goal: {GOAL}"])
            with db._get_connection() as conn:
                goal_id = conn.execute("SELECT id FROM goals").fetchone()[0]

            out = BrainstormerOutput(mode="mark_goal_done",
                                     mark_goal_id=goal_id)
            res = handler._handle_mark_goal_done(out, db, mx, None, None,
                                                 None, None)
            # Locutus sees it as similar to the notice it just sent, so it
            # is held in the draft and delivers later (hold-and-merge, the
            # designed path). The point is that it still reaches Jason.
            done = f"✅ Goal done: {GOAL}"
            check("done notice reaches Locutus, not suppressed",
                  res == HandlerResult.SENT_MESSAGE
                  and (mx._sent[-1] == done
                       or done in (db.get_pending_draft() or "")))
            check("no raw id in either notice",
                  not any(goal_id in m for m in mx._sent)
                  and goal_id not in (db.get_pending_draft() or ""))
            check("the handler's text check would have suppressed it",
                  handler._is_duplicate_message(db, done))
    finally:
        os.remove(path)


def test_new_project_and_complete():
    print("new project and project complete — named:")
    db, path = make_db()
    mx = MockMatrixClient()
    try:
        db.create_goal("goal_p1", "Reports people can read")
        with env(LEVIATHAN_SALIENCE_GATE="enforce"), done_gate("enforce"):
            out = BrainstormerOutput(mode="new_project", goal_id="goal_p1",
                                     project_goal="Rewrite the report summary")
            res = handler._handle_new_project(out, db, mx, None, None, None,
                                              None)
            check("new project named",
                  res == HandlerResult.SWITCHED
                  and mx._sent == ["🆕 New project: Rewrite the report "
                                   "summary"])

            root = db.get_root_tasks()[0]
            out = BrainstormerOutput(mode="project_complete")
            res = handler._handle_project_complete(out, db, mx, None, None,
                                                   None, root)
            check("project complete names the project",
                  res == HandlerResult.PROJECT_COMPLETE
                  and mx._sent[-1] == "✅ Project complete: Rewrite the "
                                      "report summary")
            res = handler._handle_project_complete(out, db, mx, None, None,
                                                   None, None)
            check("no root → the old wording, still sent",
                  mx._sent[-1] == "✅ Project complete!")
    finally:
        os.remove(path)


def test_decomposition_is_silent():
    print("decomposition — work created, nothing sent:")
    db, path = make_db()
    mx = MockMatrixClient()
    try:
        db.create_task("task_root1", "the project", parent_id=None)
        root = db.get_task("task_root1")
        out = BrainstormerOutput(mode="decomposition", subtasks=[
            {"goal": "draft the summary", "domain": "general",
             "context": "file report_digest.py; decision: lead with outcomes"},
            {"goal": "check it on a phone", "domain": "general",
             "context": "file data/reports; finding: tables overflow"},
        ])
        with env(LEVIATHAN_SALIENCE_GATE="enforce"):
            res = handler._handle_decomposition(out, db, mx, None, None,
                                                None, root)
        check("work created", res == HandlerResult.CREATED_WORK
              and len(db.get_children("task_root1")) == 2)
        check("nothing sent to Jason", mx._sent == [])
    finally:
        os.remove(path)


def test_notice_survives_shorthand_and_long_names():
    print("a notice nobody can reword is not refused for its wording:")
    db, path = make_db()
    mx = MockMatrixClient()
    try:
        jargon = "Close #34 and #39 per §58 so F3 holds"
        with env(LEVIATHAN_SALIENCE_GATE="enforce",
                 LEVIATHAN_GOAL_CREATION_GATE="warn"):
            out = BrainstormerOutput(mode="set_goal", goal_description=jargon)
            handler._handle_set_goal(out, db, mx, None, None, None, None)
            check("sent despite 4 references",
                  mx._sent == [f"🎯 New goal: {jargon}"])
            import locutus
            r = locutus.deliver(db, MockMatrixClient(), "Plan: " + jargon)
            check("control: the same text sent by the model is refused",
                  r.get("refused") == "project_shorthand")

        long_desc = "word " * 60
        name = handler._named(long_desc)
        check("long description cut at a word boundary",
              name.endswith("…") and len(name) <= 161
              and not name[:-1].endswith(" "))
        check("short description untouched",
              handler._named("  two\nlines ") == "two lines")
    finally:
        os.remove(path)


def test_self_change_boot_notice():
    print("boot notice names self-changes by file and reason:")
    repo = tempfile.mkdtemp()
    try:
        with open(os.path.join(repo, "handler.py"), "w") as f:
            f.write("old\n")
        os.makedirs(os.path.join(repo, ".staged"))
        with open(os.path.join(repo, ".staged", "handler.py"), "w") as f:
            f.write("new\n")
        ledger = PromotionLedger(repo_root=repo)
        rec = ledger.request_promotion(
            "handler.py", reason="name goals in notices instead of ids")
        check("fixture: promotion requested, needs a restart",
              "error" not in rec and rec.get("requires_restart") is True)
        # What the watchdog does: promote the bytes, mark the record.
        with open(os.path.join(repo, "handler.py"), "w") as f:
            f.write("new\n")

        def _promote(records):
            for r in records:
                if r["id"] == rec["id"]:
                    r["status"] = STATE_PROMOTED
        ledger._mutate(_promote)

        report = ledger.confirm_on_boot()
        check("change confirmed in effect",
              report["in_effect_confirmed"] == [rec["id"]])
        check("report carries file and reason",
              report["in_effect_changes"] == [{
                  "id": rec["id"], "target_path": "handler.py",
                  "reason": "name goals in notices instead of ids"}])
        msg = rc._self_change_notice(report)
        check("notice names the file and why",
              msg == ("📋 Restarted with my own code changes now live: "
                      "handler.py (name goals in notices instead of ids)"))
        check("no ledger id in the notice", rec["id"] not in msg)
        check("nothing confirmed → no notice",
              rc._self_change_notice({"in_effect_changes": []}) is None)
    finally:
        import shutil
        shutil.rmtree(repo, ignore_errors=True)


if __name__ == "__main__":
    test_goal_created_then_done()
    test_new_project_and_complete()
    test_decomposition_is_silent()
    test_notice_survives_shorthand_and_long_names()
    test_self_change_boot_notice()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
