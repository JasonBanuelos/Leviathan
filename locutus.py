"""Locutus — the system's voice (LOCUTUS_SPEC.md).

Phase 1: the outbound send door + the single living draft. Every Jason-facing
message routes through :func:`deliver`. If the door is open (not quiet hours,
not DND) or the message is tagged ``fire``, it sends immediately — flushing any
held draft with it. Otherwise it stashes into one living draft (slot
``routine``) that accumulates while the door is shut and is flushed by
:func:`commit_pending` when the door next opens (every ~5s idle poll) or when
Jason messages (``force=True``).

Quiet hours default to 20:00–09:00 in Jason's local timezone (env-overridable).
Explicit voice-set availability (``set_availability``) overrides the inferred
window in either direction and auto-expires at the next 9am so state never
sticks.

This module sits low in the layering: it depends only on :mod:`timeutil` and on
the ``db``/``matrix`` objects passed in — no imports of db.py or run_cognitive.py,
so it introduces no cycles.
"""

import os
import json

from timeutil import (
    now_utc, to_local, format_clock, in_quiet_hours, next_local_hour,
)

# Door shut during these local hours unless an explicit availability override
# says otherwise. 20:00–09:00 per Jason (LOCUTUS_SPEC §3).
QUIET_START_HOUR = int(os.environ.get("LOCUTUS_QUIET_START", "20"))
QUIET_END_HOUR = int(os.environ.get("LOCUTUS_QUIET_END", "9"))


def _raw_send(matrix, text: str) -> bool:
    """Emit a message to Matrix, swallowing transport errors."""
    try:
        matrix.send_message(text)
        return True
    except Exception as e:
        print(f"⚠️  Locutus send failed: {type(e).__name__}: {e}")
        return False


def _active_until(stored, now) -> bool:
    """True if a stored UTC 'until' timestamp is set and still in the future."""
    if not stored:
        return False
    try:
        return now < to_local(stored, "UTC")
    except Exception:
        return False


def door_open(db, now=None) -> bool:
    """Whether a routine message may go out right now.

    Precedence: an explicit 'available' override opens the door regardless of
    the clock; an explicit DND shuts it regardless of the clock; otherwise the
    inferred quiet-hours window decides. Best-effort — any failure defaults to
    *open* so a state bug silences the system rather than the reverse... except
    that would risk the 2am blast, so on a clock-read failure we treat it as the
    safe direction (open only outside a hard error) — see the try/except below.
    """
    now = now or now_utc()
    try:
        if _active_until(db.get_available_until(), now):
            return True
        if _active_until(db.get_dnd_until(), now):
            return False
        tz = db.get_jason_timezone()
        local = to_local(now, tz)
        return not in_quiet_hours(local, QUIET_START_HOUR, QUIET_END_HOUR)
    except Exception as e:
        # A bug here should not strand messages forever, but also must not blast
        # at 2am. Hold (closed) on error: commit_pending will retry once the
        # fault clears, and nothing is lost.
        print(f"⚠️  Locutus door check error (holding): {type(e).__name__}: {e}")
        return False


def deliver(db, matrix, text: str, urgency: str = "routine") -> dict:
    """Send ``text`` now if the door is open (or ``urgency='fire'``), else stash
    it into the living draft. An open-door send first flushes any held draft so
    nothing is left stranded behind the new message."""
    if not text or not text.strip():
        return {"ok": False, "error": "empty message"}

    if urgency == "fire" or door_open(db):
        pending = db.get_pending_draft()
        if pending:
            text = pending + "\n\n" + text
            db.clear_pending_draft()
        sent = _raw_send(matrix, text)
        if sent:
            try:
                db.save_message("system", text)
            except Exception:
                pass
        return {"ok": sent, "sent": sent, "urgency": urgency}

    db.append_pending_draft(text)
    return {"ok": True, "sent": False, "held": True, "reason": "quiet_hours_or_dnd"}


def commit_pending(db, matrix, force: bool = False) -> bool:
    """Flush the held draft if the door is open (or ``force=True``, used when
    Jason messages — he's clearly available). Returns True if something was
    sent. On a transport failure the draft is left intact to retry."""
    pending = db.get_pending_draft()
    if not pending:
        return False
    if not force and not door_open(db):
        return False
    if _raw_send(matrix, pending):
        try:
            db.save_message("system", pending)
        except Exception:
            pass
        db.clear_pending_draft()
        return True
    return False


def make_set_availability_tool(db, matrix=None):
    """Brainstormer/Locutus tool: set Jason's availability by voice.

    "going to bed" → hold routine sends until next 9am local. "I'm back" / "up
    late" → force the door open through quiet hours until next 9am. Both
    auto-expire so the state never gets stuck. Mirrors the set_jason_timezone
    tool surface.

    When ``matrix`` is provided, going 'unavailable' sends Jason a one-line
    hold notice at fire urgency BEFORE the door shuts. Mechanical on purpose:
    the old hint asked the model to confirm the change itself, but a
    confirmation composed after the flip is held behind the very door it
    announces — in run 617798 the system went silent for hours with Jason
    given no signal that it had.
    """
    _UNAVAILABLE = {"unavailable", "dnd", "sleeping", "asleep", "bed",
                    "going to bed", "away", "busy", "do_not_disturb", "offline"}
    _AVAILABLE = {"available", "awake", "back", "up", "online", "here"}
    _DEFAULT = {"default", "clear", "auto", "reset", "normal"}

    def set_availability_tool(state: str) -> str:
        s = (state or "").strip().lower()
        now = now_utc()
        tz = db.get_jason_timezone()
        until = next_local_hour(now, tz, QUIET_END_HOUR)
        until_str = until.strftime("%Y-%m-%d %H:%M:%S")
        local = to_local(until, tz)
        until_local = (
            f"{local.strftime('%A')} {format_clock(local)} "
            f"{local.strftime('%Z') or tz}"
        )
        if s in _UNAVAILABLE:
            notice_sent = False
            if matrix is not None:
                # _raw_send, not deliver(urgency='fire'): a fire deliver
                # flushes the living draft with it, and a "going quiet"
                # notice at 2am must not dump held routine content into
                # the quiet hours it is announcing.
                notice = (f"⏸️ Holding routine messages until {until_local}. "
                          "Anything you send reopens the door immediately.")
                try:
                    notice_sent = _raw_send(matrix, notice)
                    if notice_sent:
                        try:
                            db.save_message("system", notice)
                        except Exception:
                            pass
                except Exception:
                    notice_sent = False
            db.set_dnd_until(until_str)
            hint = ("Routine messages are now held until then. "
                    + ("A hold notice was already sent to Jason — do not "
                       "send another confirmation." if notice_sent else
                       "Confirm back briefly (e.g. 'Night — I'll hold "
                       "anything non-urgent till morning')."))
            return json.dumps({
                "ok": True, "state": "unavailable", "until_local": until_local,
                "notice_sent": notice_sent,
                "hint": hint,
            })
        if s in _AVAILABLE:
            db.set_available_until(until_str)
            return json.dumps({
                "ok": True, "state": "available", "until_local": until_local,
                "hint": "Send door is open through quiet hours until morning.",
            })
        if s in _DEFAULT:
            db.clear_availability()
            return json.dumps({"ok": True, "state": "default"})
        return json.dumps({
            "ok": False,
            "error": (f"Unknown availability '{state}'. Use 'available', "
                      "'unavailable', or 'default'."),
        })

    return set_availability_tool
