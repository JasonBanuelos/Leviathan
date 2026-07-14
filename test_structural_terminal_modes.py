"""Tests for structural-cycle terminal decide-mode routing.

Live evidence designed against (job 627421, 2026-07-13/14 warn soak):
every brainstormer cycle of the 18.5h run was structural, and the
structural lane silently dropped every terminal decide-mode except
mark_goal_done — 7×worker_prompt, 2×new_project, 2×needs_human and
1×project_complete vanished without a log line. The model re-planned
the same work three times believing it had staffed it, and its two
"I need Jason" escalations never reached Jason (F4-class phantom
actuators, GROUNDING_AUDIT).

_route_structural_terminal under test:

  1. inert terminals (idle_ack, structural_done) — no chronicle, no
     drop line; the designed way to end a structural cycle stays silent
  2. mark_goal_done — still routed through the gated close (2026-07-13
     fix preserved); refusal recorded, goal status untouched; a missing
     mark_goal_id warns and closes nothing
  3. needs_human — routed through the ordinary needs_human handler to
     Locutus's door (routine urgency); never dropped; a deliver failure
     is contained, never raises into the cycle path
  4. every other project/task mode — refused LOUDLY: [STRUCTURAL_DROP]
     runtime line + system chronicle message naming the mode, so the
     next cycle's context says the intent was NOT actuated

Run: python3 test_structural_terminal_modes.py
"""
import contextlib
import io
import os
import tempfile

from db import MiniDatabase
from run_cognitive import _route_structural_terminal, _STRUCTURAL_INERT_TERMINALS
import locutus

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


def _exec(db, sql, params=()):
    with db._get_connection() as conn:
        conn.execute(sql, params)
        conn.commit()


def _insert_goal(db, gid, kind=None, status="active"):
    _exec(db,
          "INSERT INTO goals (id, description, status, kind)"
          " VALUES (?, ?, ?, ?)",
          (gid, f"desc {gid}", status, kind))


def _system_messages(db):
    with db._get_connection() as conn:
        cur = conn.execute(
            "SELECT content FROM messages WHERE sender = 'system'"
            " ORDER BY created_at")
        return [row["content"] for row in cur.fetchall()]


class StubOutput:
    """Minimal stand-in for BrainstormerOutput: only the fields the
    routing function and the two routed handlers actually read."""

    def __init__(self, mode, mark_goal_id=None, message_to_jason=None):
        self.mode = mode
        self.mark_goal_id = mark_goal_id
        self.message_to_jason = message_to_jason


def _route(db, output, cycle_id="cyc_test_1_0"):
    """Call the router with captured stdout; returns what was printed."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        _route_structural_terminal(
            output, db, None, None, None, None, cycle_id=cycle_id)
    return buf.getvalue()


# ---------------------------------------------------------------------------
print("\n[1] Inert terminals stay silent")
db, path = make_db()
for mode in _STRUCTURAL_INERT_TERMINALS:
    out = _route(db, StubOutput(mode))
    check(f"{mode}: no [STRUCTURAL_DROP] line", "[STRUCTURAL_DROP]" not in out)
check("no chronicle rows written", _system_messages(db) == [])
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[2] mark_goal_done still routes through the gated close")
db, path = make_db()
_insert_goal(db, "goal_empty01", kind="destination")
out = _route(db, StubOutput("mark_goal_done", mark_goal_id="goal_empty01"))
check("routing announced", "routing it through the done-gate" in out)
with db._get_connection() as conn:
    row = conn.execute(
        "SELECT status FROM goals WHERE id = 'goal_empty01'").fetchone()
check("ungrounded close refused: status still active",
      row["status"] == "active")
check("refusal chronicled",
      any("[DONE_GATE]" in m for m in _system_messages(db)))
out = _route(db, StubOutput("mark_goal_done", mark_goal_id=None))
check("missing mark_goal_id warns, nothing closed",
      "no mark_goal_id" in out)
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[3] needs_human reaches Locutus's door")
db, path = make_db()
delivered = []
_real_deliver = locutus.deliver
locutus.deliver = lambda db_, matrix_, msg, urgency=None: delivered.append(
    (msg, urgency))
try:
    out = _route(db, StubOutput(
        "needs_human", message_to_jason="Every subtree is paused; "
        "the TDD goals need your call on scope."))
    check("deliver called once", len(delivered) == 1)
    check("message text carried through",
          delivered and "TDD goals need your call" in delivered[0][0])
    check("routine urgency (can wait until morning)",
          delivered and delivered[0][1] == "routine")
    check("not treated as a drop", "[STRUCTURAL_DROP]" not in out)

    delivered.clear()
    out = _route(db, StubOutput("needs_human", message_to_jason=None))
    check("no message_to_jason: warns, deliver not called",
          "no message_to_jason" in out and not delivered)

    def _boom(db_, matrix_, msg, urgency=None):
        raise RuntimeError("door jammed")
    locutus.deliver = _boom
    try:
        out = _route(db, StubOutput(
            "needs_human", message_to_jason="different text this time"))
        check("deliver failure contained, cycle path never sees it",
              "needs_human from structural terminal failed" in out)
    except Exception:
        check("deliver failure contained, cycle path never sees it", False)
finally:
    locutus.deliver = _real_deliver
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[4] Project/task modes are refused loudly, never silently")
db, path = make_db()
dropped_modes = ("worker_prompt", "new_project", "decomposition",
                 "project_complete", "switch_project")
for i, mode in enumerate(dropped_modes):
    out = _route(db, StubOutput(mode), cycle_id=f"cyc_test_{i}_0")
    check(f"{mode}: [STRUCTURAL_DROP] printed",
          "[STRUCTURAL_DROP]" in out and f"mode='{mode}'" in out)
msgs = _system_messages(db)
check("one chronicle row per drop", len(msgs) == len(dropped_modes))
check("chronicle names the mode and says nothing was dispatched",
      all("[STRUCTURAL_DROP]" in m and "Nothing was dispatched" in m
          for m in msgs))
check("chronicle points at the honest escalation verb",
      all("needs_human" in m for m in msgs))
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[5] A broken chronicle write is contained")
db, path = make_db()
_real_save = db.save_message
db.save_message = lambda *a, **k: (_ for _ in ()).throw(
    RuntimeError("disk full"))
try:
    out = _route(db, StubOutput("worker_prompt"))
    check("drop still printed", "[STRUCTURAL_DROP]" in out)
    check("save failure logged, not raised",
          "Failed to chronicle structural drop" in out)
except Exception:
    check("save failure logged, not raised", False)
finally:
    db.save_message = _real_save
os.unlink(path)


# ---------------------------------------------------------------------------
print(f"\n{'='*50}")
print(f"PASSED: {_passed}  FAILED: {_failed}")
if _failed:
    raise SystemExit(1)
print("All structural terminal-mode tests passed.")
