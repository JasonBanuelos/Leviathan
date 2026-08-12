"""Locutus — the system's voice (LOCUTUS_SPEC.md).

Phase 1: the outbound send door + the single living draft. Every Jason-facing
message routes through :func:`deliver`. If the door is open (not quiet hours,
not DND) or the message is tagged ``fire``, it sends immediately — flushing any
held draft with it. Otherwise it stashes into one living draft (slot
``routine``) that accumulates while the door is shut and is flushed by
:func:`commit_pending` when the door next opens (every ~5s idle poll) or when
Jason messages (``force=True``).

Phase 2 (salience-as-code, OPEN_ITEMS #6): the §57 altitude contract enforced
at this chokepoint rather than by prompt discipline. Two mechanical halves,
both governed by the ``LEVIATHAN_SALIENCE_GATE`` knob (enforce|warn|off,
defaulting to the ``LEVIATHAN_DONE_GATE`` ramp):

- **Altitude** — internal housekeeping (reactivation post-mortems, drift-flag
  churn, decomposition mechanics) never reaches Jason: a text carrying two or
  more distinct housekeeping markers is refused with a correctable hint.
  Obligated signals (distress, 🛑/🚨), ``fire`` urgency, and an active
  conversation (Jason messaged recently — he is steering) always pass.
- **Dedup** — a send similar to one that recently went out collapses into the
  living draft *even with the door open*, under a short flush-hold, so Jason
  gets one consolidated revision instead of a drip of near-duplicates (the
  618486 three-post-mortems-in-20-minutes shape). Within the draft itself,
  similar content replaces its earlier version rather than appending (the
  §55 ten-report blob shape).

Plus the draft read/rewrite tools (OPEN_ITEMS #17): the living draft is
editable, not append-only — "refine the held report before morning" is a
:func:`make_draft_tools` call away. A rewrite passes the same altitude gate,
so everything that can reach the outbound pipe is gated exactly once, on the
way in.

Quiet hours default to 20:00–09:00 in Jason's local timezone (env-overridable).
Explicit voice-set availability (``set_availability``) overrides the inferred
window in either direction and auto-expires at the next 9am so state never
sticks.

This module sits low in the layering: it depends only on :mod:`timeutil` and on
the ``db``/``matrix`` objects passed in — no imports of db.py or run_cognitive.py,
so it introduces no cycles.
"""

import os
import re
import json
from datetime import timedelta

from timeutil import (
    now_utc, to_local, format_clock, in_quiet_hours, next_local_hour, age,
)

# Door shut during these local hours unless an explicit availability override
# says otherwise. 20:00–09:00 per Jason (LOCUTUS_SPEC §3).
QUIET_START_HOUR = int(os.environ.get("LOCUTUS_QUIET_START", "20"))
QUIET_END_HOUR = int(os.environ.get("LOCUTUS_QUIET_END", "9"))

# Separator between accumulated items in the living draft. Distinctive on
# purpose: the dedup collapse needs to recover the individual held items to
# revise one in place, and a bare "\n\n" is indistinguishable from a blank
# line inside a single item. Renders as a horizontal rule when flushed —
# a multi-item held draft reads as separated items to Jason.
DRAFT_SEP = "\n\n---\n\n"


def salience_gate_mode() -> str:
    """Salience gate knob (enforce|warn|off). Defaults to the done-gate's
    mode so one env var moves every gate through the warn→enforce deploy
    ramp; override independently via LEVIATHAN_SALIENCE_GATE. Read per-call
    (not cached) so tests and a live flip behave predictably
    (f4_context_gate_mode discipline)."""
    return os.environ.get(
        "LEVIATHAN_SALIENCE_GATE",
        os.environ.get("LEVIATHAN_DONE_GATE", "enforce"),
    ).strip().lower()


# ── Altitude classification (§57 contract, salience-as-code) ────────────────
# Keyword/regex matching BY DESIGN (cheap, deterministic, one definition at
# the one chokepoint) — which means enforcement invites vocabulary-dodging:
# a model could re-phrase drift churn without the words "drift" or
# "post-mortem" and slip through (Goodhart). Accepted the same way the F4
# grader accepts it: the mechanical floor catches the observed failure shape
# (618486's post-mortem summaries would hit 2+ markers each), the prompt
# carries the semantic demand, and genuine re-expression at Jason's altitude
# — outcomes and decisions instead of mechanics — is exactly what the
# refusal hint asks for, so most "dodges" are the fix working.
#
# Obligated signals are checked FIRST and always pass (§57: genuine distress
# interrupts any time). 🛑 is the needs_human prefix — "I need Jason" must
# never be eaten (the #19 lesson).
_OBLIGATED_PATTERNS = [
    r"🛑", r"🚨",
    r"\bstuck\b",
    r"\birreversible\b",
    r"\bneed (?:you|your|jason)\b",
    r"\bgone idle\b",
    r"\bnot sure (?:i|it) (?:built|did|actually)\b",
    r"\bemergency\b",
]

# A text is housekeeping when ≥2 DISTINCT categories match. One marker alone
# never refuses — a real report may legitimately mention "the decomposition
# of the work" or name a goal id (the #8 report names three); it takes the
# co-occurrence of internal-mechanics vocabulary to read as internal.
_HOUSEKEEPING_PATTERNS = {
    "post-mortem": r"\bpost[- ]?mortem\b",
    "reactivation mechanics": r"\breactivat(?:ion|ed|es|ing)\b|\bMAX_REACTIVATIONS\b",
    "drift-flag churn": (r"\bdrift[- _]?flags?\b|\bstalled_subtree\b"
                         r"|\borphan(?:ed)?_task\b|\bdirection_unserved\b"),
    "decomposition mechanics": (r"\bdecomposition_status\b|\bdecompos(?:ed|ing|ition)\b"
                                r"|\bsubtask\b"),
    "status/claim mechanics": (r"\bclaim[- _]releas\w*\b|\bmarked? .{0,24}"
                               r"(?:'done'|\"done\"|satisfied)\b"),
    "cycle chatter": (r"\bidle_ack\b|\bstructural (?:cycle|lane)\b"
                      r"|\bbrainstormer\b|\bconsolidat(?:or|ion)\b"),
    "cleanup chatter": (r"\bduplicate (?:deliberation|cleanup)\b|\bdedup\b"
                        r"|\bretired? task\b"),
}

# Bracketed ALL-CAPS log tags ([DONE_GATE], [F4_GATE:warn], …) are internal
# by construction. Case-SENSITIVE on purpose — with IGNORECASE this would
# match any [bracketed] word, including markdown links.
_LOG_TAG_RE = re.compile(r"\[[A-Z0-9_]{3,}(?::[a-z]+)?\]")

# Internal ids count as at most ONE marker regardless of how many appear —
# a legitimate report citing its evidence chain (goal_x → goal_y → goal_z)
# must not self-destruct on its own citations. It takes ≥3 distinct ids to
# count even that one.
_INTERNAL_ID_RE = re.compile(r"\b(?:goal|task|delib|mem)_[0-9a-f]{8}\b")


def _is_obligated(text: str) -> bool:
    low = text.lower()
    return any(re.search(p, low) for p in _OBLIGATED_PATTERNS)


def _housekeeping_markers(text: str) -> list:
    """Names of the distinct housekeeping categories present in ``text``."""
    matched = []
    for name, pattern in _HOUSEKEEPING_PATTERNS.items():
        if re.search(pattern, text, re.IGNORECASE):
            matched.append(name)
    if _LOG_TAG_RE.search(text):
        matched.append("internal log tags")
    if len(set(_INTERNAL_ID_RE.findall(text))) >= 3:
        matched.append("internal ids (3+ distinct)")
    return matched


def _in_active_conversation(db) -> bool:
    """True when Jason messaged within LOCUTUS_REPLY_WINDOW_S (default 30
    min). The altitude contract targets the system's *unattended* noise —
    618486 blasted while Jason was away all day. When he is actively
    talking, he asked for what he's getting and can steer; gating his own
    answers away from him (e.g. he asks about drift flags, the reply
    mentions drift flags) would be the false positive that matters most."""
    window = int(os.environ.get("LOCUTUS_REPLY_WINDOW_S", "1800"))
    try:
        ts = db.get_last_message_time("jason")
        return ts is not None and age(ts).total_seconds() < window
    except Exception:
        return False


def _altitude_verdict(db, text: str) -> dict:
    """Classify ``text`` against the §57 altitude contract.

    Returns {"housekeeping": bool, "matched": [...], "bypass": str|None}.
    Callers decide what the verdict does (refuse / warn-log) per gate mode.
    """
    if _is_obligated(text):
        return {"housekeeping": False, "matched": [], "bypass": "obligated_signal"}
    if _in_active_conversation(db):
        return {"housekeeping": False, "matched": [], "bypass": "active_conversation"}
    matched = _housekeeping_markers(text)
    return {"housekeeping": len(matched) >= 2, "matched": matched, "bypass": None}


_ALTITUDE_HINT = (
    "Altitude contract (§57): internal housekeeping — reactivation "
    "post-mortems, drift-flag churn, decomposition/status mechanics — never "
    "reaches Jason. If this genuinely matters to him, re-express what it "
    "MEANS for him (the outcome, the decision he'd care about, the risk) "
    "without the internal mechanics. If it is ops noise, don't send it — "
    "chronicle or journal it instead. Genuine distress ('I'm stuck', 'about "
    "to do something irreversible', 🛑) always passes."
)


# ── Dedup / collapse (similar-kind sends become one living revision) ────────

def _significant_words(text: str) -> set:
    """Word set for Jaccard similarity (mirrors db._compute_jaccard_similarity
    — alphanumeric, 3+ chars, lowercased)."""
    return set(w.lower() for w in re.findall(r"\b[a-zA-Z0-9]{3,}\b", text))


def _jaccard(a: str, b: str) -> float:
    wa, wb = _significant_words(a), _significant_words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _dedup_params() -> tuple:
    """(threshold, window_s, hold_s, min_words) — read per-call, env-tunable."""
    return (
        float(os.environ.get("LOCUTUS_DEDUP_JACCARD", "0.6")),
        int(os.environ.get("LOCUTUS_DEDUP_WINDOW_S", "21600")),
        int(os.environ.get("LOCUTUS_DEDUP_HOLD_S", "3600")),
        int(os.environ.get("LOCUTUS_DEDUP_MIN_WORDS", "12")),
    )


def _recent_similar_sent(db, text: str):
    """The most similar recent outbound (sender='system') message within the
    dedup window, as {"head", "similarity", "age_s"} — or None. Texts under
    the min-word floor never match: short conversational acks ("On it",
    "Night — holding till morning") repeat legitimately and Jaccard on them
    is noise."""
    threshold, window_s, _, min_words = _dedup_params()
    if len(_significant_words(text)) < min_words:
        return None
    best = None
    try:
        for msg in reversed(db.get_recent_messages(limit=15)):
            if msg.get("sender") != "system":
                continue
            try:
                if age(msg["created_at"]).total_seconds() > window_s:
                    continue
            except Exception:
                continue
            sim = _jaccard(text, msg.get("content") or "")
            if sim >= threshold and (best is None or sim > best["similarity"]):
                best = {
                    "head": (msg.get("content") or "")[:160],
                    "similarity": round(sim, 3),
                    "age_s": int(age(msg["created_at"]).total_seconds()),
                }
    except Exception as e:
        print(f"⚠️  [SALIENCE] dedup lookup failed (passing): {type(e).__name__}: {e}")
        return None
    return best


def _collapse_into_draft(db, text: str) -> dict:
    """Merge ``text`` into the living draft: if an already-held item is
    similar, the new text REPLACES it (the draft is one living revision per
    kind of thing, not a queue — LOCUTUS_SPEC §3; prevents the §55
    ten-near-identical-reports blob). Otherwise it appends as a new item."""
    threshold, _, _, min_words = _dedup_params()
    pending = db.get_pending_draft()
    if pending and len(_significant_words(text)) >= min_words:
        segments = pending.split(DRAFT_SEP)
        best_i, best_sim = None, 0.0
        for i, seg in enumerate(segments):
            sim = _jaccard(text, seg)
            if sim >= threshold and sim > best_sim:
                best_i, best_sim = i, sim
        if best_i is not None:
            segments[best_i] = text
            db.rewrite_pending_draft(DRAFT_SEP.join(segments))
            return {"collapsed": True, "replaced_item": best_i + 1,
                    "similarity": round(best_sim, 3)}
    db.append_pending_draft(text, separator=DRAFT_SEP)
    return {"collapsed": False}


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
    nothing is left stranded behind the new message.

    Phase 2: the salience gate runs first (OPEN_ITEMS #6). ``fire`` bypasses
    everything — a genuine emergency must never be eaten or merged."""
    if not text or not text.strip():
        return {"ok": False, "error": "empty message"}

    mode = salience_gate_mode()
    gated = mode in ("enforce", "warn") and urgency != "fire"

    # ── Altitude: housekeeping never sends — and never stashes either
    # (a stashed refusal would just deliver the same noise at 9am).
    if gated:
        verdict = _altitude_verdict(db, text)
        if verdict["housekeeping"]:
            matched = ", ".join(verdict["matched"])
            if mode == "enforce":
                print(f"⛔ [SALIENCE] refused housekeeping send "
                      f"(matched: {matched}): {text[:120]}")
                return {"ok": False, "sent": False, "held": False,
                        "refused": "housekeeping_altitude",
                        "matched": verdict["matched"],
                        "hint": _ALTITUDE_HINT}
            print(f"[SALIENCE:warn] would refuse housekeeping send "
                  f"(matched: {matched}): {text[:120]}")

    if urgency == "fire" or door_open(db):
        # ── Dedup: a send similar to one that recently went out does not
        # re-ping Jason — it collapses into the living draft under a short
        # flush-hold, delivering later as one consolidated revision (or
        # immediately if Jason messages / anything genuinely new sends).
        # Bypassed in an active conversation for the same reason as
        # altitude: if Jason just asked, holding the answer because it
        # resembles an earlier one is a conversational black hole.
        if gated and not _in_active_conversation(db):
            similar = _recent_similar_sent(db, text)
            if similar:
                if mode == "enforce":
                    _, _, hold_s, _ = _dedup_params()
                    merged = _collapse_into_draft(db, text)
                    hold_until = None
                    try:
                        hold_until = (now_utc() + timedelta(seconds=hold_s)
                                      ).strftime("%Y-%m-%d %H:%M:%S")
                        db.set_draft_hold_until(hold_until)
                    except Exception as e:
                        print(f"⚠️  [SALIENCE] hold set failed: {e}")
                    print(f"[SALIENCE] similar to a send {similar['age_s']}s "
                          f"ago (jaccard {similar['similarity']}) — collapsed "
                          f"into the living draft, hold until {hold_until}")
                    return {"ok": True, "sent": False, "held": True,
                            "reason": "similar_to_recent_send",
                            "similar_to": similar, "hold_until": hold_until,
                            "collapsed": merged.get("collapsed", False),
                            "hint": ("A very similar message already reached "
                                     "Jason. This one is merged into the held "
                                     "draft and will deliver once, later — do "
                                     "NOT re-send or re-phrase it now.")}
                print(f"[SALIENCE:warn] would collapse (similar to a send "
                      f"{similar['age_s']}s ago, jaccard "
                      f"{similar['similarity']}): {text[:120]}")
        pending = db.get_pending_draft()
        if pending:
            text = pending + DRAFT_SEP + text
            db.clear_pending_draft()
        sent = _raw_send(matrix, text)
        if sent:
            try:
                db.save_message("system", text)
            except Exception:
                pass
        return {"ok": sent, "sent": sent, "urgency": urgency}

    # ── Door shut → stash. In enforce mode the stash collapses (similar
    # held item replaced, not duplicated); warn/off keep the plain append.
    if mode == "enforce":
        merged = _collapse_into_draft(db, text)
    else:
        db.append_pending_draft(text, separator=DRAFT_SEP)
        merged = {"collapsed": False}
    out = {"ok": True, "sent": False, "held": True,
           "reason": "quiet_hours_or_dnd"}
    if merged.get("collapsed"):
        out["collapsed"] = True
        out["note"] = ("Replaced a similar already-held item in the living "
                       "draft (one revision, not a queue).")
    return out


def commit_pending(db, matrix, force: bool = False) -> bool:
    """Flush the held draft if the door is open (or ``force=True``, used when
    Jason messages — he's clearly available). Returns True if something was
    sent. On a transport failure the draft is left intact to retry.

    A dedup flush-hold (set when a similar-to-recent send collapsed into the
    draft) keeps the door-open 5s poll from re-pinging Jason with the very
    near-duplicate the collapse just absorbed. ``force`` overrides it — Jason
    messaging means he's engaged, and the consolidated revision goes with the
    reply. The hold is cleared alongside the draft (db.clear_pending_draft)."""
    pending = db.get_pending_draft()
    if not pending:
        return False
    if not force:
        if not door_open(db):
            return False
        try:
            if _active_until(db.get_draft_hold_until(), now_utc()):
                return False
        except Exception:
            pass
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


# Read tool caps content at this many chars (a pathological blob must not
# blow the brainstormer's context); true size always rides in the meta.
DRAFT_READ_CAP = int(os.environ.get("LOCUTUS_DRAFT_READ_CAP", "12000"))


def make_draft_tools(db):
    """Brainstormer tools: read and rewrite the living draft (OPEN_ITEMS #17).

    The draft was append-only — "refine the held report before morning" was
    impossible (§55). Now: ``read_pending_draft`` returns the full held
    content + state; ``rewrite_pending_draft`` replaces it wholesale (empty
    string = clear). A rewrite passes the same altitude gate as deliver(),
    preserving the invariant that everything that can reach the outbound
    pipe was gated exactly once on the way in — so the flush stays a
    deterministic send, never a re-judgment (LOCUTUS_SPEC §3 commit
    pressure)."""

    def read_pending_draft() -> str:
        meta = db.get_pending_draft_meta()
        if not meta:
            return json.dumps({
                "held": False,
                "note": "No outbound draft is currently held.",
            })
        content = db.get_pending_draft() or ""
        out = {
            "held": True,
            "chars": meta["chars"],
            "created_at": meta["created_at"],
            "updated_at": meta["updated_at"],
            "door_open": door_open(db),
            "content": content[:DRAFT_READ_CAP],
        }
        try:
            hold = db.get_draft_hold_until()
            if _active_until(hold, now_utc()):
                out["hold_until"] = hold
        except Exception:
            pass
        if len(content) > DRAFT_READ_CAP:
            out["truncated"] = True
            out["note"] = (f"Content truncated at {DRAFT_READ_CAP} of "
                           f"{len(content)} chars. A draft this large should "
                           f"probably be rewritten shorter anyway.")
        return json.dumps(out)

    def rewrite_pending_draft(new_text) -> str:
        if new_text is None:
            return json.dumps({
                "ok": False,
                "error": ("rewrite_pending_draft requires draft_text — the "
                          "full replacement content. Pass an empty string "
                          "only if you mean to clear the draft entirely."),
            })
        if not new_text.strip():
            existed = db.get_pending_draft() is not None
            db.clear_pending_draft()
            return json.dumps({
                "ok": True, "cleared": True,
                "note": ("Held draft cleared — nothing is queued for Jason "
                         "now." if existed else
                         "No draft was held; nothing to clear."),
            })
        mode = salience_gate_mode()
        if mode in ("enforce", "warn"):
            verdict = _altitude_verdict(db, new_text)
            if verdict["housekeeping"]:
                matched = ", ".join(verdict["matched"])
                if mode == "enforce":
                    print(f"⛔ [SALIENCE] refused housekeeping draft rewrite "
                          f"(matched: {matched})")
                    return json.dumps({
                        "ok": False, "refused": "housekeeping_altitude",
                        "matched": verdict["matched"],
                        "note": "The held draft is unchanged.",
                        "hint": _ALTITUDE_HINT,
                    })
                print(f"[SALIENCE:warn] housekeeping draft rewrite "
                      f"(matched: {matched})")
        db.rewrite_pending_draft(new_text)
        do = door_open(db)
        hold_active = False
        try:
            hold_active = _active_until(db.get_draft_hold_until(), now_utc())
        except Exception:
            pass
        if do and not hold_active:
            note = ("The door is OPEN — this draft delivers within seconds. "
                    "Rewrite before the door opens if you want revision time.")
        elif hold_active:
            note = ("Draft rewritten; it stays held by a dedup flush-hold "
                    "and delivers when the hold expires or Jason messages.")
        else:
            note = ("Draft rewritten; it delivers when the door opens "
                    "(morning) or the moment Jason messages.")
        return json.dumps({
            "ok": True, "chars": len(new_text), "door_open": do,
            "note": note,
        })

    return {
        "read_pending_draft": read_pending_draft,
        "rewrite_pending_draft": rewrite_pending_draft,
    }


# ── Report narrative composer (LOCUTUS_SPEC §4.7 — Phase 3 continuation) ────
# The first real caller of report_digest.compose_narrative's LLM seam: a
# single plain-text model call that writes the report's opening summary at
# Jason's altitude, over the deterministic digest. Report *authoring* is
# front-of-house work, so the composer lives here rather than in agents.py —
# but it deliberately reuses the shared plumbing (API client, per-role model
# resolution, the global rate limiter) instead of growing its own.

_REPORT_COMPOSER_SYSTEM = (
    "You are Locutus, the front-of-house voice of Jason's autonomous system, "
    "writing the opening summary of a periodic progress report to him. Plain "
    "prose at supervisor altitude: outcomes, decisions made, and anything he "
    "should weigh in on — never internal mechanics (reactivations, drift "
    "flags, decomposition or status chatter). Ground every claim in the "
    "digest you are given; invent nothing it does not contain. Output the "
    "summary text only: no markdown headers, no code fences, no JSON, no "
    "preamble."
)

# A model that wraps its answer in a markdown fence anyway gets unwrapped
# rather than rejected — the fence is formatting noise, not a content fault.
_FENCE_RE = re.compile(r"^```[A-Za-z0-9_-]*[ \t]*\n(.*?)\n?```$", re.DOTALL)


def _strip_code_fences(text: str) -> str:
    m = _FENCE_RE.match(text.strip())
    return m.group(1).strip() if m else text.strip()


def make_report_composer(client=None, model=None):
    """Composer callable for ``report_digest.compose_narrative`` — pure text
    in, text out; no db, no matrix.

    Construction is side-effect-free (no client build, no env reads), so
    call sites pass ``composer=make_report_composer()`` unconditionally: the
    API client is created lazily on first use and cached, and any failure —
    missing MINI_VT_API_KEY, network, empty response — surfaces to
    ``compose_narrative``, whose contract already maps exceptions and empty
    strings to the deterministic lead. The report can therefore never be
    lost to a composer fault, only get plainer.

    The composed prose is checked against the same §57 altitude classifier
    deliver() uses: ≥2 housekeeping-marker categories and the narrative is
    discarded (return "" → deterministic lead), because a supervisor
    report's summary reeking of internal mechanics is the exact §57 shape
    even when the report itself is a first-class deliverable. Markers only,
    no obligated/active-conversation bypass BY DESIGN — those are
    delivery-time decisions about whether something may *send*; this is a
    composition-time style check, and discarding the prose loses nothing
    (the ground-truth sections carry every fact).
    """
    state = {"client": client}

    def composer(prompt: str) -> str:
        # Lazy imports: locutus stays importable without pydantic/openai
        # (the module's layering note), and no cycle either way — agents
        # never imports locutus.
        from agents import get_api_client, get_model_name
        from rate_limiter import get_rate_limiter

        if state["client"] is None:
            state["client"] = get_api_client()
        mdl = model or get_model_name("locutus")
        # Same global limiter as every role — a report compose is one more
        # call against ARC's concurrency/burst ceiling, not a side door.
        with get_rate_limiter().request_slot(label="locutus_report"):
            resp = state["client"].chat.completions.create(
                model=mdl,
                messages=[
                    {"role": "system", "content": _REPORT_COMPOSER_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
                # Short grounded prose over an already-deterministic digest
                # is the non-thinking shape (role default in agents.py);
                # Moonshot recommends ~0.6 for instant/non-thinking runs.
                temperature=0.6,
                max_tokens=int(os.environ.get(
                    "LOCUTUS_COMPOSER_MAX_TOKENS", "800")),
            )
        text = _strip_code_fences(
            (resp.choices[0].message.content or "").strip())
        if not text:
            return ""
        markers = _housekeeping_markers(text)
        if len(markers) >= 2:
            print(f"[SALIENCE] composed report narrative read as "
                  f"housekeeping (matched: {', '.join(markers)}) — "
                  f"discarded, deterministic lead stands")
            return ""
        print(f"🖋️  [locutus] report narrative composed "
              f"({len(text)} chars, model={mdl})")
        return text

    return composer
