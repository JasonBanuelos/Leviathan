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
  First-person distress (🛑/🚨, "I'm stuck", "I need you"), ``fire`` urgency,
  and an active conversation (Jason messaged recently — he is steering) are
  exempt from *this gate*. Exempt from the gate is not the same as sent:
  only ``fire`` bypasses the door as well (:func:`urgency_for` decides which
  texts earn it — an emergency or something irreversible, never the ordinary
  "blocked, need you", which is routine by design).
  A second check sits at the same chokepoint: **shorthand**, under its own
  knob ``LEVIATHAN_SHORTHAND_GATE`` (defaults to the salience mode). A
  message leaning on three or more internal references (§57, #19, ④, F3)
  that Jason has not used himself is refused with a plain-language hint. It asks for a
  rewrite, not silence, so it never touches ``fire`` or distress, and it
  skips replies to Jason, which have no retry. It does apply in an active
  conversation, because that is where he reads these messages.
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

Quiet hours default to 20:00–09:00 in Jason's local timezone (env-overridable),
but an ACTIVE CONVERSATION opens the door regardless of the clock: if Jason
messaged inside the door window he is awake and owed an answer now, not at
09:00. Explicit voice-set availability (``set_availability``) overrides both
directions and outranks the conversational window, so "going to bed" wins over
the 30 minutes that saying it creates. An override auto-expires — at the next
9am, or at the horizon Jason named, capped by ``MAX_AVAILABILITY_DAYS`` — so
state never sticks.

Phase 2, inbound half (:func:`inbound`): Jason's messages are classified by
Locutus rather than by a one-word classifier that discarded them. Chat is
answered here, in one call, with no brainstormer cycle; work escalates with an
inbound packet whose verbatim quote is the spec.

This module sits low in the layering: it depends only on :mod:`timeutil` and on
the ``db``/``matrix`` objects passed in — no imports of db.py or run_cognitive.py,
so it introduces no cycles.
"""

import os
import re
import json
from datetime import timedelta, timezone as _timezone

from timeutil import (
    now_utc, to_local, format_clock, in_quiet_hours, next_local_hour, age,
    resolve_timezone,
)

# Door shut during these local hours unless an explicit availability override
# says otherwise. 20:00–09:00 per Jason (LOCUTUS_SPEC §3).
QUIET_START_HOUR = int(os.environ.get("LOCUTUS_QUIET_START", "20"))
QUIET_END_HOUR = int(os.environ.get("LOCUTUS_QUIET_END", "9"))

# Separator between accumulated items in the living draft. The dedup collapse
# needs to recover the individual held items to revise one in place, so the
# boundary must be unambiguous.
#
# TWO separators, deliberately. Storage and presentation used to be the same
# string ("\n\n---\n\n"), which silently corrupted structured content: a
# report whose own body contained a markdown rule was read as two held items,
# and a later revision replaced only the half it resembled — stitching the new
# report's first half onto the old report's second half and delivering the
# result as one coherent-looking message. U+001E RECORD SEPARATOR is a control
# character that no model emits in prose and no HTML/markdown report contains,
# so item boundaries are now unforgeable by construction.
DRAFT_SEP = "\n\n\x1e\n\n"

# What the storage delimiter renders as on the way out to Jason: the
# horizontal rule that makes a multi-item held draft read as separated items.
DRAFT_RENDER_SEP = "\n\n---\n\n"


def render_draft(text: str) -> str:
    """Storage form → what Jason reads.

    Drafts written before the storage/render split carry literal '---' rules
    and pass through untouched: to the collapse logic such a draft is ONE
    opaque item, which is safe (it can still be appended to or replaced
    wholesale, just not sub-segmented) and is exactly the conservative
    direction — no legacy draft can be mis-split by the new code.
    """
    if not text:
        return text
    return text.replace(DRAFT_SEP, DRAFT_RENDER_SEP)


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


def shorthand_gate_mode() -> str:
    """Shorthand check knob (enforce|warn|off). Defaults to the salience
    gate's mode. Its own knob because its threshold is a judgement, not a
    measurement: LEVIATHAN_SHORTHAND_GATE=warn logs what it would refuse
    while the altitude gate keeps enforcing."""
    return os.environ.get(
        "LEVIATHAN_SHORTHAND_GATE", salience_gate_mode()).strip().lower()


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
# Obligated signals are checked FIRST and bypass the altitude classifier
# (§57: genuine distress interrupts any time). 🛑 is the needs_human prefix —
# "I need Jason" must never be eaten (the #19 lesson).
#
# NOTE what this bypass does and does not do: it exempts the text from the
# ALTITUDE classifier, not from the send door. An obligated message still
# waits for the door unless it is also tagged `fire` (see FIRE_MARKER /
# urgency_for). Saying "always passes" without that qualifier is how the
# docs came to promise a delivery guarantee the code never made.
#
# The self-referential patterns require FIRST-PERSON framing on purpose.
# A bare r"\bstuck\b" matched any occurrence of the word, so a three-marker
# housekeeping post-mortem ("the goal was stuck in decomposition", or any
# text quoting the `stuck_iterations` counter) disarmed the gate completely —
# and that is precisely the 618486 shape the gate exists to stop. Tightening
# the trigger to a claim the system makes about ITSELF keeps the #19
# guarantee (a real "I'm stuck" still passes) while closing the accidental
# trip. A model that writes "I'm stuck" purely to dodge the gate has not
# dodged anything useful: it has told Jason it is stuck, in Jason's words,
# which he can see and act on.
#
# "irreversible" and "emergency" were bare words too, with the same hole:
# "the reactivation cap is irreversible once hit" or "no emergency, just an
# update" disarmed the gate (found in the 2026-09-22 second-opinion pass,
# after "stuck" had already been fixed — the rule was applied to one word
# instead of to the list). Both now need the claim to be about something
# actually happening: the system about to do something irreversible, or an
# emergency being declared. Word patterns are also skipped when a negation
# sits in or just before the match ("I'm not going to do anything
# irreversible", "I don't need you to…"). The emoji markers are exempt from
# that check — they are deliberate, not prose.
_OBLIGATED_MARKERS = ("🛑", "🚨")
_OBLIGATED_PATTERNS = [
    r"\bi(?:'m| am)\s+(?:completely\s+|totally\s+|really\s+)?stuck\b",
    r"\bi(?:'ve| have)\s+(?:gotten|got)\s+stuck\b",
    r"\bi(?:'m| am)\s+blocked\b",
    r"\b(?:i'm|i am|i'll|i will|about to|going to)\b[^.!?\n]{0,40}"
    r"\birreversible\b",
    r"\bneed (?:you|your|jason)\b",
    r"\bi(?:'ve| have)\s+gone idle\b",
    r"\bnot sure (?:i|it) (?:built|did|actually)\b",
    r"\b(?:this is|there's|there is|we have|i have)\s+an?\s+emergency\b",
]
_NEGATION_RE = re.compile(r"\b(?:not|never|no|nothing|without)\b|n't\b")


# `fire` — bypass the DOOR as well as the gates — is an EXPLICIT choice: the
# message must LEAD with 🚨 (after an optional needs_human 🛑 prefix).
#
# It used to be inferred from keywords anywhere in the text ("emergency",
# "irreversible"). That matched "no emergency, just an update", "I won't do
# anything irreversible without asking", and a post-mortem noting that a cap
# "is irreversible once hit" — and because `fire` skipped every gate, that
# post-mortem reached Jason at night through an explicit "going to bed".
# Worse than the one-word hole it was added next to, and live even with the
# inbound voice switched off, since handler.py routes through it.
#
# A leading marker is a decision the author has to make, which is the
# property keyword inference could not have. It is still checked: deliver()
# downgrades a 🚨 whose content reads as housekeeping (see _deliver_fire_check).
# 🛑 alone never earns fire — "blocked, need you" is routine by design
# (LOCUTUS_SPEC §8). LOCUTUS_FIRE_ENABLED=off disables the lane entirely.
FIRE_MARKER = "🚨"
_STOP_MARKER = "🛑"
_VS16 = "\ufe0f"   # emoji variation selector some clients append


def _after_stop_marker(text: str) -> str:
    """``text`` with leading whitespace and one leading 🛑 (the needs_human
    prefix) removed — where an author's own leading marker would sit."""
    t = (text or "").lstrip()
    if t.startswith(_STOP_MARKER):
        t = t[len(_STOP_MARKER):].lstrip(_VS16).lstrip()
    return t


def leads_with_fire(text: str) -> bool:
    return _after_stop_marker(text).startswith(FIRE_MARKER)


def _without_fire_marker(text: str) -> str:
    """Remove the leading 🚨 (keeping any 🛑 prefix) — for a downgraded fire,
    which must not arrive in the morning still dressed as an emergency."""
    t = (text or "").lstrip()
    prefix = ""
    if t.startswith(_STOP_MARKER):
        prefix = _STOP_MARKER + " "
        t = t[len(_STOP_MARKER):].lstrip(_VS16).lstrip()
    if t.startswith(FIRE_MARKER):
        t = t[len(FIRE_MARKER):].lstrip(_VS16).lstrip(" :—-").lstrip()
    return prefix + t


def fire_enabled() -> bool:
    return os.environ.get("LOCUTUS_FIRE_ENABLED", "on").strip().lower() not in (
        "off", "0", "false", "no")


def urgency_for(text: str, default: str = "routine") -> str:
    """The urgency a caller should hand :func:`deliver` for ``text``.

    One definition of "this cannot wait for morning", so call sites do not
    each grow their own: 'fire' iff the author LED with 🚨 (see FIRE_MARKER),
    otherwise the caller's default. Never inferred from words in the body.
    """
    if not text or not fire_enabled():
        return default
    return "fire" if leads_with_fire(text) else default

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

# Project shorthand: pointers into the repo's own documents. Briefing and
# spec sections (§57), work-queue items (#19), numbered loop steps (④),
# audit findings (F3). Each is exact to whoever wrote it and opaque to Jason
# reading a message on his phone, because decoding one means opening a
# file. Kept apart from the housekeeping categories on purpose.
# Housekeeping is about WHAT a message says (noise that should never
# send); shorthand is about HOW it says it (content Jason may need, in words
# he can't read). So shorthand never downgrades a 🚨, never discards a
# composed report, and its refusal asks for a rewrite rather than silence.
_SHORTHAND_RE = re.compile(
    r"§\s?\d+[a-z]?"                    # §57, § 4, §1g
    r"|(?<![\w&/])#\d+\b"               # #19; not C#, &#39; or a URL fragment
    r"|[\u2460-\u2473\u2776-\u2793]"    # ①–⑳, ❶–➓
    r"|\bF\d{1,2}\b"                    # F3, F10 (F4_GATE is a log tag)
)
# One or two references can be glossed in passing ("#29, the first
# self-modification milestone"). A message leaning on three is shorthand.
_SHORTHAND_REFUSE_AT = 3


def _is_obligated(text: str) -> bool:
    if any(m in text for m in _OBLIGATED_MARKERS):
        return True
    low = text.lower()
    for pattern in _OBLIGATED_PATTERNS:
        for m in re.finditer(pattern, low):
            # The match itself plus a short lead-in: "I'm not going to do
            # anything irreversible" carries its negation inside the span,
            # "I don't need you to" carries it just before.
            window = low[max(0, m.start() - 15):m.end()]
            if not _NEGATION_RE.search(window):
                return True
    return False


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


def _shorthand_refs(text: str) -> list:
    """Distinct project-shorthand references in ``text``, in order."""
    refs = []
    for m in _SHORTHAND_RE.finditer(text or ""):
        ref = re.sub(r"\s+", "", m.group())
        if ref not in refs:
            refs.append(ref)
    return refs


def _shorthand_verdict(db, text: str, rewritable: bool = True) -> list:
    """The shorthand references that make ``text`` refusable, or [].

    References Jason used himself in recent messages don't count: he asks
    "is #34 done?", and the answer may say #34. What is left is refused at
    ``_SHORTHAND_REFUSE_AT`` distinct references.

    Exempt: first-person distress (never eaten, #19) and anything nobody
    can rewrite (``rewritable=False``). That covers replies to a message
    Jason just sent, since a decide-phase reply has no retry and refusing it
    would leave his question unanswered (the #50 finding-4 shape), and text
    written by code. Those rely on the prompt rule alone. NOT exempt: an
    active conversation. That is where Jason reads these messages most, and
    the brainstormer's matrix_send there sees the refusal and can rewrite in
    the same cycle.
    """
    if not rewritable or _is_obligated(text):
        return []
    refs = _shorthand_refs(text)
    if len(refs) < _SHORTHAND_REFUSE_AT:
        return []
    his = set()
    try:
        for msg in db.get_recent_messages(limit=10):
            if msg.get("sender") == "jason":
                his.update(_shorthand_refs(msg.get("content") or ""))
    except Exception:
        pass
    refs = [r for r in refs if r not in his]
    return refs if len(refs) >= _SHORTHAND_REFUSE_AT else []


def _last_jason_age_s(db, now=None):
    """Seconds since Jason last said anything, or None if unknown.

    ``now`` is honoured because door_open() takes an explicit clock — the
    report cadence asks "would the door be open at 02:00?" about a moment
    that is not wall-clock now, and a recency check measured against the
    real clock would answer a different question than the one asked.
    """
    try:
        ts = db.get_last_message_time("jason")
        if ts is None:
            return None
        return age(ts, now=now).total_seconds()
    except Exception:
        return None


# Function words that say nothing about topic. Small and length-filtered on
# purpose — this is a relevance hint, not a linguistics project.
_STOPWORDS = {
    "the", "and", "with", "that", "this", "what", "was", "were", "for",
    "you", "your", "are", "has", "have", "had", "not", "but", "from",
    "they", "them", "its", "how", "did", "does", "out", "any", "all",
    "can", "get", "got", "now", "still", "just", "about", "there", "here",
    "been", "will", "would", "could", "should", "when", "where", "who",
}


def _content_words(text: str) -> set:
    return {w for w in _significant_words(text) if w not in _STOPWORDS}


def _in_active_conversation(db, text: str = None) -> bool:
    """True when Jason messaged within LOCUTUS_REPLY_WINDOW_S (default 30
    min) AND — when ``text`` is given — what we are about to send is
    plausibly about what he asked.

    The window exists because the altitude contract targets the system's
    *unattended* noise: 618486 blasted while Jason was away all day. When he
    is actively talking he asked for what he's getting and can steer, and
    gating his own answers away from him (he asks about drift flags, the
    answer mentions drift flags) is the false positive that matters most.

    The topical check closes the other end of that hole. A bare time window
    exempts EVERYTHING sent inside it, so an unrelated post-mortem fired at
    01:10 rode a conversation about a benchmark straight through the gate —
    and once the door also opens for an active conversation, riding the
    window means reaching Jason immediately rather than merely being held.
    Overlap with his own words separates "this is the answer he asked for"
    from "this is noise that happened to coincide".

    Unjudgeable cases stay permissive (fewer than two content words in his
    message — "ok", "yes" — tell us nothing about topic), which is the same
    direction the bare window chose.
    """
    window = int(os.environ.get("LOCUTUS_REPLY_WINDOW_S", "1800"))
    elapsed = _last_jason_age_s(db)
    if elapsed is None or elapsed >= window:
        return False
    if text is None:
        return True
    try:
        rows = db.get_recent_messages(limit=10)
    except Exception:
        return True
    asked = set()
    for msg in rows:
        if msg.get("sender") == "jason":
            asked |= _content_words(msg.get("content") or "")
    if len(asked) < 2:
        return True
    threshold = float(os.environ.get("LOCUTUS_TOPIC_OVERLAP", "0.2"))
    shared = asked & _content_words(text)
    # Two shared content words is a strong signal however long his message
    # was; below that, the ratio decides — one shared word out of five ("send
    # me the audit status" → an audit report) is the answer he asked for, one
    # out of twenty is a coincidence.
    if len(shared) >= 2:
        return True
    return (len(shared) / len(asked)) >= threshold


def _door_active_conversation(db, now=None) -> bool:
    """True when Jason is at the keyboard at ``now``, for DOOR purposes.

    Separate knob from the gate-bypass window above because the two answer
    different questions — "did he ask for this?" versus "is he awake?" —
    and a future tuning of one must not silently move the other. Defaults
    to the same 30 minutes: a full brainstormer cycle can take minutes to
    compose the reply to a message, so a tighter window would re-open the
    very hole this exists to close.
    """
    default = os.environ.get("LOCUTUS_REPLY_WINDOW_S", "1800")
    window = int(os.environ.get("LOCUTUS_DOOR_ACTIVE_WINDOW_S", default))
    elapsed = _last_jason_age_s(db, now=now)
    return elapsed is not None and 0 <= elapsed < window


def _altitude_verdict(db, text: str) -> dict:
    """Classify ``text`` against the §57 altitude contract.

    Returns {"housekeeping": bool, "matched": [...], "bypass": str|None}.
    Callers decide what the verdict does (refuse / warn-log) per gate mode.
    """
    if _is_obligated(text):
        return {"housekeeping": False, "matched": [], "bypass": "obligated_signal"}
    if _in_active_conversation(db, text):
        return {"housekeeping": False, "matched": [], "bypass": "active_conversation"}
    matched = _housekeeping_markers(text)
    return {"housekeeping": len(matched) >= 2, "matched": matched, "bypass": None}


_ALTITUDE_HINT = (
    "Altitude contract (§57): internal housekeeping — reactivation "
    "post-mortems, drift-flag churn, decomposition/status mechanics — never "
    "reaches Jason. If this genuinely matters to him, re-express what it "
    "MEANS for him (the outcome, the decision he'd care about, the risk) "
    "without the internal mechanics. If it is ops noise, don't send it — "
    "chronicle or journal it instead. First-person distress ('I'm stuck', "
    "'I need you', 🛑) is never refused by this gate — but passing the gate "
    "is not the same as sending: it still waits for the send door unless it "
    "is genuinely urgent (an emergency, or something irreversible), which "
    "routes immediately."
)

_SHORTHAND_HINT = (
    "Plain language: this leans on internal references Jason would have to "
    "look up — spec or briefing sections (§57), work-queue items (#19), "
    "numbered steps (④), audit findings (F3). The content may be exactly "
    "what he needs; the wording is the problem. Say what each one IS in "
    "ordinary words (what changed, what it means for him, what you need "
    "from him, if anything) and send that. A reference he used himself is "
    "fine to repeat. Nothing was sent or queued."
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


def _wrote_since_dnd(db, now=None) -> bool:
    """True when an explicit DND is active AND Jason has written since it was
    set, recently (inside the door window).

    The distinction that matters: the "going to bed" message that SETS the
    DND predates it and must not reopen anything, but a message sent after
    the DND means he is back at the keyboard, and the reply he is waiting
    for must not sit behind an override he set before asking. Only replies
    use this (see deliver's ``reply_to_jason``); the general stream keeps
    respecting the DND until it expires or is cleared.
    """
    now = now or now_utc()
    try:
        if not _active_until(db.get_dnd_until(), now):
            return False
        set_at = db.get_dnd_set_at()
        last = db.get_last_message_time("jason")
        if not set_at or not last:
            return False
        if to_local(last, "UTC") <= to_local(set_at, "UTC"):
            return False
        return _door_active_conversation(db, now=now)
    except Exception:
        return False


def door_open(db, now=None) -> bool:
    """Whether a routine message may go out right now.

    Precedence, highest first:

    1. An explicit 'available' override opens the door regardless of the clock.
    2. An explicit DND shuts it regardless of the clock — and regardless of
       rule 3. "Going to bed" must beat the 30-minute conversational window
       that saying it necessarily creates, or the system would keep talking
       for half an hour after being told to stop.
    3. An ACTIVE CONVERSATION opens it: Jason messaged within the door window,
       so he is demonstrably awake and waiting on an answer.
    4. Otherwise the inferred quiet-hours window decides.

    Rule 3 closes the hole this door shipped with. `_in_active_conversation`
    exempted a reply from the altitude and dedup gates but not from the door,
    and `commit_pending(force=...)` fires at the top of the poll — BEFORE the
    cycle that composes the reply. The observable result: Jason asked a
    question at 01:00 and the answer sat in the draft until 09:00, reaching
    him only if he messaged again. That is precisely the silence
    `run_cognitive`'s CASUAL fall-through calls "the price of never going
    silent on Jason", collected anyway at the last gate.

    Best-effort: any failure holds the door CLOSED. A delayed message is
    recoverable (commit_pending retries once the fault clears, and nothing is
    lost); a 2am blast is not.
    """
    now = now or now_utc()
    try:
        if _active_until(db.get_available_until(), now):
            return True
        if _active_until(db.get_dnd_until(), now):
            return False
        if _door_active_conversation(db, now=now):
            return True
        tz = db.get_jason_timezone()
        local = to_local(now, tz)
        return not in_quiet_hours(local, QUIET_START_HOUR, QUIET_END_HOUR)
    except Exception as e:
        print(f"⚠️  Locutus door check error (holding): {type(e).__name__}: {e}")
        return False


def deliver(db, matrix, text: str, urgency: str = "routine",
            reply_to_jason: bool = False, rewritable: bool = True) -> dict:
    """Send ``text`` now if the door is open (or ``urgency='fire'``), else stash
    it into the living draft.

    An **open-door** send first flushes any held draft, so nothing is stranded
    behind the new message. A ``fire`` through a **shut** door does not: it
    carries itself alone and the held routine content keeps waiting for
    morning, which is the whole point of having been held.

    Phase 2: the salience gate runs first (OPEN_ITEMS #6). ``fire`` bypasses
    the gates and the door — a genuine emergency must never be eaten or
    merged — but it is a REQUEST, not a right: a fire whose content reads as
    internal housekeeping is downgraded to routine before anything else runs
    (a 🚨 on a post-mortem does not make it an emergency).

    ``reply_to_jason=True`` marks ``text`` as the answer to a message Jason
    just sent. A reply is never collapsed by dedup (holding the answer to his
    own question because it resembles an earlier send is a black hole), and
    it passes an explicit DND that he set BEFORE writing again — the hold
    notice tells him "if you message me, I'll still answer", and this is the
    code keeping that promise. It still passes the altitude gate, and it
    never drags the held draft with it through a door that is not open.

    ``rewritable=False`` marks text written by code, such as handler.py's
    "goal done" notice. Nobody can reword it, so the shorthand check (a
    request to reword) skips it. It still passes the altitude gate.
    """
    if not text or not text.strip():
        return {"ok": False, "error": "empty message"}

    downgraded = None
    if urgency == "fire":
        text, urgency, downgraded = _check_fire(text)

    result = _deliver(db, matrix, text, urgency, reply_to_jason,
                      rewritable=rewritable and not reply_to_jason)
    if downgraded:
        result["downgraded_from_fire"] = downgraded
        result["fire_hint"] = (
            "🚨 is for emergencies at Jason's altitude — something broken or "
            "about to be irreversible, said in his terms. This read as "
            "internal housekeeping, so it was handled as a routine message.")
    return result


def _check_fire(text: str):
    """Downgrade a ``fire`` whose content is housekeeping.

    Markers only, with NO obligated / active-conversation bypass — those
    bypasses exist to decide whether something may be *refused*, and the
    question here is narrower: has this earned the right to skip the door
    and wake Jason? The 🚨 itself is obligated vocabulary, so consulting the
    obligated list would let every fire vouch for itself.

    A downgraded message loses its leading 🚨 (it must not arrive in the
    morning still dressed as an emergency) and then takes the routine path
    like anything else — where a 🛑 needs_human prefix still guarantees it
    is held rather than refused (the #19 "never eat 'I need Jason'" rule).
    Returns (text, urgency, downgraded_markers_or_None).
    """
    mode = salience_gate_mode()
    if mode not in ("enforce", "warn"):
        return text, "fire", None
    markers = _housekeeping_markers(text)
    if len(markers) < 2:
        return text, "fire", None
    if mode == "warn":
        print(f"[SALIENCE:warn] would downgrade fire → routine "
              f"(housekeeping: {', '.join(markers)}): {text[:120]}")
        return text, "fire", None
    print(f"⬇️  [LOCUTUS] fire downgraded to routine — the content reads as "
          f"housekeeping ({', '.join(markers)}): {text[:120]}")
    return _without_fire_marker(text), "routine", markers


def _deliver(db, matrix, text: str, urgency: str,
             reply_to_jason: bool, rewritable: bool = True) -> dict:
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

    # ── Shorthand: content Jason may need, in words he can't read.
    # Refused for a rewrite, not for silence (see _SHORTHAND_RE).
    sh_mode = shorthand_gate_mode()
    if sh_mode in ("enforce", "warn") and urgency != "fire":
        refs = _shorthand_verdict(db, text, rewritable=rewritable)
        if refs:
            if sh_mode == "enforce":
                print(f"⛔ [SALIENCE] refused shorthand send "
                      f"({', '.join(refs)}): {text[:120]}")
                return {"ok": False, "sent": False, "held": False,
                        "refused": "project_shorthand", "matched": refs,
                        "hint": _SHORTHAND_HINT}
            print(f"[SALIENCE:warn] would refuse shorthand send "
                  f"({', '.join(refs)}): {text[:120]}")

    door_is_open = door_open(db)
    reply_through_dnd = (reply_to_jason and not door_is_open
                         and _wrote_since_dnd(db))
    if reply_through_dnd:
        print("💬 [LOCUTUS] reply passes an explicit DND — Jason wrote after "
              "setting it, and the hold notice promised him an answer")
    if urgency == "fire" or door_is_open or reply_through_dnd:
        # ── Dedup: a send similar to one that recently went out does not
        # re-ping Jason — it collapses into the living draft under a short
        # flush-hold, delivering later as one consolidated revision (or
        # immediately if Jason messages / anything genuinely new sends).
        # Bypassed in an active conversation for the same reason as
        # altitude: if Jason just asked, holding the answer because it
        # resembles an earlier one is a conversational black hole.
        if (gated and not reply_to_jason
                and not _in_active_conversation(db, text)):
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
        # Flush any held draft alongside this send so nothing is stranded
        # behind the new message. The draft is cleared only AFTER the
        # transport confirms — clearing first meant a single network blip
        # destroyed a night's accumulated draft with no way to recover it
        # (commit_pending has always had this ordering right; deliver did
        # not, and the two are the same operation).
        #
        # But ONLY when the door is genuinely open. A `fire` bypassing a shut
        # door carries itself and nothing else: it is 3am, the held content is
        # routine content Jason was deliberately spared, and an emergency that
        # arrives with three status updates stapled to it is not the emergency
        # he needs to read. The draft stays held for morning. This was already
        # understood at one call site — make_set_availability_tool sends its
        # hold notice through _raw_send precisely to dodge a fire flush — and
        # that workaround does not scale now that `fire` has real callers, so
        # the rule lives here instead.
        pending = db.get_pending_draft() if door_is_open else None
        outgoing = (pending + DRAFT_SEP + text) if pending else text
        rendered = render_draft(outgoing)
        sent = _raw_send(matrix, rendered)
        if sent:
            if pending:
                db.clear_pending_draft()
            try:
                db.save_message("system", rendered)
            except Exception:
                pass
            return {"ok": True, "sent": True, "urgency": urgency,
                    "flushed_draft": bool(pending)}
        # Transport failed. Stash the new text with the draft rather than
        # dropping it, so the next open-door poll retries the whole thing.
        #
        # A failed FIRE lands in the routine draft too, which silently
        # downgrades its urgency to "next time the door opens". That is still
        # the right trade — reaching Jason in the morning beats never — but a
        # downgraded emergency must not be a silent event, so it is logged as
        # one and named in the result.
        if not pending:
            db.append_pending_draft(text, separator=DRAFT_SEP)
        else:
            db.rewrite_pending_draft(outgoing)
        out = {"ok": False, "sent": False, "held": True,
               "reason": "send_failed_retained", "urgency": urgency}
        if urgency == "fire":
            print("🚨 [LOCUTUS] a FIRE send failed the transport and was "
                  "retained in the routine draft — it now waits for the "
                  "door instead of bypassing it. Retry if it still matters.")
            out["downgraded_from_fire"] = True
        return out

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
    rendered = render_draft(pending)
    if _raw_send(matrix, rendered):
        try:
            db.save_message("system", rendered)
        except Exception:
            pass
        db.clear_pending_draft()
        return True
    return False


# ── Availability horizons (LOCUTUS_SPEC §4.5 `until`) ──────────────────────
# The spec signature is set_availability(state, until=None); the first
# implementation dropped `until` and always expired at the next 9am, while
# the brainstormer prompt still offered "offline until Friday" as a trigger
# for 'unavailable'. That signal silently expired the next morning and the
# system started delivering into a channel Jason had said was dark.

_WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2, "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}
_DUR_RE = re.compile(r"^(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours"
                     r"|d|day|days)$")
_CLOCK_RE = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_DATETIME_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})$")

# No availability override may outlive this, however it was phrased. The
# auto-expiry is what makes a stuck state self-heal (LOCUTUS_SPEC §8); a
# parser that honoured "until next March" would hand that property back.
MAX_AVAILABILITY_DAYS = int(os.environ.get("LOCUTUS_MAX_AVAILABILITY_DAYS", "14"))


def _parse_until(raw, now, tz):
    """Parse a voice-set availability horizon → (aware UTC datetime, error).

    Accepts durations ('2h', '45m', '3d'), clock times ('3pm', '15:30'),
    weekday names ('friday' → that day at the quiet-hours end hour),
    'tomorrow', dates ('2026-09-30') and datetimes ('2026-09-30 14:00').
    Everything is resolved in Jason's local zone and returned as UTC.

    On failure returns (None, reason) rather than guessing, so the caller can
    fall back to the next-9am default and SAY that it did. A horizon that
    silently lands somewhere other than where Jason said it should is worse
    than not supporting horizons at all.
    """
    if raw is None:
        return None, None
    text = str(raw).strip().lower()
    if not text:
        return None, None
    for prefix in ("until ", "till ", "til ", "through ", "for "):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    if text in ("next 9am", "morning", "tomorrow morning", "9am"):
        return next_local_hour(now, tz, QUIET_END_HOUR), None

    zone = resolve_timezone(tz)
    local_now = now.astimezone(zone)

    def _localize(dt_local):
        return dt_local.replace(tzinfo=zone).astimezone(_timezone.utc)

    m = _DUR_RE.match(text)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if unit.startswith("m"):
            delta = timedelta(minutes=n)
        elif unit.startswith("h"):
            delta = timedelta(hours=n)
        else:
            delta = timedelta(days=n)
        return now + delta, None

    if text == "tomorrow":
        target = (local_now + timedelta(days=1)).replace(
            hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0)
        return _localize(target.replace(tzinfo=None)), None

    if text in _WEEKDAYS:
        ahead = (_WEEKDAYS[text] - local_now.weekday()) % 7
        if ahead == 0:
            ahead = 7
        target = (local_now + timedelta(days=ahead)).replace(
            hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0)
        return _localize(target.replace(tzinfo=None)), None

    m = _DATETIME_RE.match(text)
    if m:
        y, mo, d, hh, mm = (int(g) for g in m.groups())
        try:
            target = local_now.replace(year=y, month=mo, day=d, hour=hh,
                                       minute=mm, second=0, microsecond=0)
        except ValueError:
            return None, f"'{raw}' is not a real date/time"
        return _localize(target.replace(tzinfo=None)), None

    m = _DATE_RE.match(text)
    if m:
        y, mo, d = (int(g) for g in m.groups())
        try:
            target = local_now.replace(year=y, month=mo, day=d,
                                       hour=QUIET_END_HOUR, minute=0,
                                       second=0, microsecond=0)
        except ValueError:
            return None, f"'{raw}' is not a real date"
        return _localize(target.replace(tzinfo=None)), None

    m = _CLOCK_RE.match(text)
    if m:
        hh = int(m.group(1))
        mm = int(m.group(2) or 0)
        ampm = m.group(3)
        if ampm == "pm" and hh < 12:
            hh += 12
        elif ampm == "am" and hh == 12:
            hh = 0
        if hh > 23 or mm > 59:
            return None, f"'{raw}' is not a real clock time"
        target = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= local_now:
            target = target + timedelta(days=1)
        return _localize(target.replace(tzinfo=None)), None

    return None, (f"could not read '{raw}' as a time. Use a duration (2h, "
                  "45m, 3d), a clock time (3pm, 15:30), a weekday (friday), "
                  "or a date (2026-09-30).")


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

    def set_availability_tool(state: str, until=None) -> str:
        s = (state or "").strip().lower()
        now = now_utc()
        tz = db.get_jason_timezone()

        # Horizon: what Jason actually said, else the next-9am default.
        horizon, parse_error = _parse_until(until, now, tz)
        capped = False
        if horizon is None:
            horizon = next_local_hour(now, tz, QUIET_END_HOUR)
        else:
            ceiling = now + timedelta(days=MAX_AVAILABILITY_DAYS)
            if horizon > ceiling:
                horizon, capped = ceiling, True
            elif horizon <= now:
                horizon = next_local_hour(now, tz, QUIET_END_HOUR)
                parse_error = (parse_error or
                               f"'{until}' is already in the past")
        until_str = horizon.strftime("%Y-%m-%d %H:%M:%S")
        local = to_local(horizon, tz)
        until_local = (
            f"{local.strftime('%a %b %-d')} {format_clock(local)} "
            f"{local.strftime('%Z') or tz}"
        ) if (horizon - now) > timedelta(hours=24) else (
            f"{local.strftime('%A')} {format_clock(local)} "
            f"{local.strftime('%Z') or tz}"
        )
        notes = []
        if parse_error:
            notes.append(f"Could not use the horizon you gave ({parse_error}) "
                         f"— fell back to {until_local}.")
        if capped:
            notes.append(f"Horizon capped at {MAX_AVAILABILITY_DAYS} days "
                         f"({until_local}) so the override always self-heals; "
                         f"set it again if the window is genuinely longer.")
        if s in _UNAVAILABLE:
            notice_sent = False
            if matrix is not None:
                # _raw_send, not deliver(urgency='fire'): a fire deliver
                # flushes the living draft with it, and a "going quiet"
                # notice at 2am must not dump held routine content into
                # the quiet hours it is announcing.
                # Wording matches the code (2026-09-22): the old text,
                # "Anything you send reopens the door immediately", was a
                # promise nothing implemented — a reply to a message sent
                # during DND sat behind the DND. Replies now pass it
                # (deliver's reply_to_jason); the general stream still waits.
                notice = (f"⏸️ Holding routine messages until {until_local}. "
                          "If you message me, I'll still answer.")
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
            out = {
                "ok": True, "state": "unavailable", "until_local": until_local,
                "notice_sent": notice_sent,
                "hint": hint,
            }
            if notes:
                out["notes"] = notes
            return json.dumps(out)
        if s in _AVAILABLE:
            db.set_available_until(until_str)
            out = {
                "ok": True, "state": "available", "until_local": until_local,
                "hint": (f"Send door is forced open through quiet hours "
                         f"until {until_local}."),
            }
            if notes:
                out["notes"] = notes
            return json.dumps(out)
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
        # Rendered, not stored: the model should read what Jason will read,
        # and a control character in the middle of the draft is noise to it.
        # A rewrite comes back as ONE item, which is correct — a wholesale
        # rewrite IS one living thing.
        content = render_draft(db.get_pending_draft() or "")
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
        sh_mode = shorthand_gate_mode()
        if sh_mode in ("enforce", "warn"):
            refs = _shorthand_verdict(db, new_text)
            if refs:
                if sh_mode == "enforce":
                    print(f"⛔ [SALIENCE] refused shorthand draft rewrite "
                          f"({', '.join(refs)})")
                    return json.dumps({
                        "ok": False, "refused": "project_shorthand",
                        "matched": refs,
                        "note": "The held draft is unchanged.",
                        "hint": _SHORTHAND_HINT,
                    })
                print(f"[SALIENCE:warn] shorthand draft rewrite "
                      f"({', '.join(refs)})")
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


# ── Phase 2: the inbound voice (LOCUTUS_SPEC §4.6) ─────────────────────────
# Replaces run_cognitive.classify_and_route, which spent a model call to
# produce a one-word label and then THREW THE MESSAGE AWAY: CLEAR_TASK built
# a task out of the raw batch with boilerplate success criteria and no
# framing, and CASUAL fell through to a full brainstormer cycle. Locutus
# classifies and — when the message is chat — answers in the SAME call, so
# the common case costs one call instead of one cycle, and work escalates
# carrying a packet instead of a label.
#
# The cost picture, stated correctly (corrected 2026-09-22 — the first
# version claimed "anything this router escalates costs exactly what it
# costs now", which is false):
#
# - Chat: the old path ran a light classifier call AND a full brainstormer
#   cycle (CASUAL fell through). The new path is one Locutus call. Saving.
# - A message the old classifier called CASUAL or AMBIGUOUS but this router
#   escalates: old = classifier call + cycle, new = Locutus call + cycle.
#   Roughly the same. This is the case the floor below trades in, which is
#   why it can afford to be paranoid — a false "this is work" here costs
#   about what it always did, while a false "this is chat" loses a request.
# - A clear task request WITH an active project: the old path made the task
#   directly from the raw batch (classifier call, no cycle). The new path is
#   a Locutus call plus a full cycle. MORE expensive — and a behaviour
#   change, not an added lane: the work route never reaches
#   classify_and_route at all. It is the change the spec asked for (§4.6:
#   the brainstormer plans from Jason's verbatim quote instead of a task
#   stamped with boilerplate success criteria), but it costs a cycle.


def inbound_enabled() -> bool:
    """Kill switch for the Phase 2 inbound path (LEVIATHAN_LOCUTUS_INBOUND).
    Off restores the classify_and_route fast path exactly."""
    return os.environ.get(
        "LEVIATHAN_LOCUTUS_INBOUND", "on"
    ).strip().lower() not in ("off", "0", "false", "no")


# Deterministic floor under the model's routing judgement. Matching ANY of
# these forces the work route no matter what the model said — it can only
# push toward escalation, never toward chat, so a miscalibrated model cannot
# swallow a request. Deliberately includes the approval/decision vocabulary
# that GROUNDING_AUDIT F3 lost ("a short needs_human approval eaten").
_WORK_FLOOR_PATTERNS = {
    "approval/decision": (r"\b(?:go ahead|do it|go for it|approved?|proceed|"
                          r"ship it|send it|sounds good,? (?:do|go)|"
                          r"yes,? (?:do|go|please|build|make|start))\b"),
    "direction change": (r"\b(?:stop|cancel|abort|pause|resume|drop that|"
                         r"switch to|instead of|change of plan|new priority|"
                         r"deprioriti[sz]e|priorit(?:y|ise|ize))\b"),
    "request framing": (r"\b(?:can you|could you|would you|please|i want you|"
                        r"i need you|i'd like you|let's|lets|your task|"
                        r"new project|task for you|work on)\b"),
    "build imperative": (r"\b(?:build|implement|refactor|deploy|rewrite|"
                         r"write up|set up|fix|debug|investigate|research|"
                         r"draft|design|audit|review|migrate)\b"),
    "correction": (r"\b(?:that's wrong|thats wrong|not what i|you misread|"
                   r"redo|try again|revert|undo|you broke)\b"),
    # Statements that change the system's picture of Jason without asking
    # for anything. Before the inbound voice these all reached the
    # brainstormer, which holds set_availability / set_jason_timezone; once
    # Locutus started answering chat itself — with no tools and no memory —
    # "offline until Friday" could get "Enjoy!" and no DND at all. The
    # registration of those tools never moved; their reachability did.
    "availability/location": (
        r"\b(?:going to bed|off to bed|heading to bed|bedtime|good ?night|"
        r"going to sleep|gonna sleep|sleeping|napping|offline|afk|brb|"
        r"away (?:until|till|for|from)|out of (?:office|town)|ooo|"
        r"in (?:a |the )?meetings?|heads? down|busy (?:until|till|all)|"
        r"travel(?:l?ing)|flying|on a (?:plane|flight)|just landed|"
        r"vacation|holiday|i'm back|im back|back online|up late|"
        r"keep talking|still up|still awake|do not disturb|dnd|"
        r"time ?zone|moved to|moving to|"
        r"i(?:'m| am) (?:in|at|visiting) \w+|"
        r"(?:until|till|til) (?:tomorrow|tonight|mon|tue|wed|thu|fri|sat|sun)"
        r"\w*|(?:un)?available)\b|^\s*(?:good\s*)?night\b"),
    "preference/standing instruction": (
        r"\b(?:i prefer|i'd prefer|i would prefer|i'd rather|i would rather|"
        r"from now on|going forward|in (?:the )?future|"
        r"remember (?:that|to|this)|keep in mind|note that|make a note|"
        r"for the record|fyi|btw|by the way|don't ever|never again|"
        r"always (?:use|ask|send|check|run)|"
        r"my (?:preference|timezone|schedule|email|name))\b"),
}


def _work_floor_markers(text: str) -> list:
    return [name for name, pat in _WORK_FLOOR_PATTERNS.items()
            if re.search(pat, text, re.IGNORECASE)]


_INBOUND_SYSTEM = (
    "You are Locutus, the front-of-house voice of Jason's autonomous system. "
    "You are the only part of the system that talks to Jason directly. Two "
    "jobs, in this order:\n"
    "\n"
    "1. ROUTE the incoming message. 'chat' means you can answer it "
    "completely and truthfully from the context you were given. 'work' means "
    "anything else: a request to do or change something, an answer or "
    "approval that changes what the system should do, a correction, a new "
    "requirement, a decision — or ANY question whose honest answer needs "
    "something not in your context (task state, file contents, what a cycle "
    "concluded, whether something shipped, why something failed).\n"
    "\n"
    "Also 'work': any statement that changes the system's picture of Jason, "
    "even when he asks for nothing — his availability ('going to bed', 'in "
    "meetings till 3', 'offline until Friday', 'up late'), where he is or "
    "his timezone, and preferences or standing instructions ('I prefer X', "
    "'from now on…'). You have no tools and no memory: the system acts on "
    "these only if they reach it. Never reply 'noted' or 'got it' to "
    "something you cannot record.\n"
    "\n"
    "2. If and only if it is chat, WRITE the reply.\n"
    "\n"
    "The routing rule that matters most: you do not have the system's "
    "working memory. You see a conversation excerpt and a one-line project "
    "summary, nothing else. NEVER guess at status, progress, or results to "
    "keep a conversation going — an invented answer is far worse than a "
    "cycle spent fetching the real one. When in doubt, route to work.\n"
    "\n"
    "Style for replies: Jason's altitude — outcomes and decisions, never "
    "internal mechanics (reactivations, drift flags, decomposition, status "
    "chatter, log tags). Brief and plain; he is one person reading a "
    "message, not an audience. No references he would have to look up — "
    "section or item numbers (§57, #19), ids, code or tool names — unless "
    "he used them first. Autonomous with a veto: 'proceeding with X "
    "unless you object', never 'what should I do?'.\n"
    "\n"
    "Respond with ONE JSON object and nothing else:\n"
    '{"route": "chat"|"work", "reply": "<the reply text, chat only>", '
    '"framing": "<one or two sentences: what Jason is actually asking for, '
    'work only>", "kind": "new_project"|"modify_existing"|"question", '
    '"urgency": "routine"|"fire", "goal_touched": "<goal/project name or '
    'null>"}'
)


def _loads_tolerant(text: str):
    """Parse a JSON object out of a model response that may be fenced or
    carry prose around it. Returns None when nothing parses — the caller
    escalates rather than acting on a guess."""
    if not text:
        return None
    candidate = _strip_code_fences(text.strip())
    try:
        obj = json.loads(candidate)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    start, depth = None, 0
    for i, ch in enumerate(candidate):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                try:
                    obj = json.loads(candidate[start:i + 1])
                    if isinstance(obj, dict):
                        return obj
                except Exception:
                    pass
                start = None
    return None


def _conversation_excerpt(db, limit: int = 8) -> str:
    """Recent turns, oldest first, for the inbound context and the packet."""
    try:
        rows = db.get_recent_messages(limit=limit)
    except Exception:
        return ""
    lines = []
    for msg in rows:
        who = "Jason" if msg.get("sender") == "jason" else "System"
        body = (msg.get("content") or "").strip().replace("\n", " ")
        if not body:
            continue
        lines.append(f"{who}: {body[:400]}")
    return "\n".join(lines)


def build_inbound_packet(db, batch_text: str, framing: str = "",
                         kind: str = "question", urgency: str = "routine",
                         goal_touched=None, floor_markers=None) -> dict:
    """The §4.6 inbound packet handed to an escalating brainstormer cycle.

    ``jason_quote`` is verbatim and authoritative; ``locutus_framing`` is
    advisory and loses to the quote on any conflict. That precedence is the
    whole point of carrying both — the old fast path kept only its own read
    of the message and the message itself was gone.
    """
    return {
        "jason_quote": batch_text,
        "locutus_framing": (framing or "").strip(),
        "conversation_excerpt": _conversation_excerpt(db),
        "routing_meta": {
            "kind": kind if kind in ("new_project", "modify_existing",
                                     "question") else "question",
            "urgency": "fire" if urgency == "fire" else "routine",
            "goal_touched": goal_touched or None,
            "floor_markers": list(floor_markers or []),
        },
    }


def render_inbound_packet(packet: dict) -> str:
    """The packet as a context section. The quote is fenced and labelled as
    the spec so no later reader mistakes Locutus's framing for the ask."""
    if not packet:
        return ""
    meta = packet.get("routing_meta") or {}
    lines = [
        "Jason's message, VERBATIM — this is the specification. Where "
        "anything below disagrees with it, it wins:",
        "",
        (packet.get("jason_quote") or "").strip(),
        "",
    ]
    framing = (packet.get("locutus_framing") or "").strip()
    if framing:
        lines += [f"Locutus's read (ADVISORY — the quote above wins on any "
                  f"conflict): {framing}", ""]
    bits = [f"kind={meta.get('kind', 'question')}",
            f"urgency={meta.get('urgency', 'routine')}"]
    if meta.get("goal_touched"):
        bits.append(f"touches={meta['goal_touched']}")
    if meta.get("floor_markers"):
        bits.append("escalated_by=" + ",".join(meta["floor_markers"]))
    lines.append("Routing: " + " | ".join(bits))
    excerpt = (packet.get("conversation_excerpt") or "").strip()
    if excerpt:
        lines += ["", "Recent conversation:", excerpt]
    return "\n".join(lines)


def _inbound_context(db, root_task) -> str:
    parts = []
    if root_task:
        parts.append(f"Active project: {(root_task.get('goal') or '')[:300]} "
                     f"(status: {root_task.get('status', 'unknown')})")
    else:
        parts.append("Active project: none")
    try:
        if db.get_pending_draft():
            parts.append("A held outbound draft exists and delivers as soon "
                         "as the door opens — do not restate its contents.")
    except Exception:
        pass
    excerpt = _conversation_excerpt(db)
    if excerpt:
        parts.append("Recent conversation (oldest first):\n" + excerpt)
    return "\n\n".join(parts)


def inbound(db, matrix, unread_messages, root_task=None, client=None,
            awaiting_human: bool = False) -> dict:
    """Route (and when it is chat, answer) a batch of Jason's messages.

    ``awaiting_human`` must be the project's status as it was BEFORE the
    main loop's reset. The loop flips an awaiting_human root to 'active' the
    moment a message arrives, and mutates ``root_task`` in place — so by the
    time this function runs, ``root_task['status']`` can no longer say
    whether the system was waiting on Jason. The first version read only
    the status, which made the F3 floor below dead code in production while
    its unit test (which built the pre-reset state by hand) passed. The
    caller captures the flag before resetting; see
    run_cognitive._reset_awaiting_human.

    Returns one of:
      {"route": "conversational", "sent": bool, "reply": str, "delivery": {...}}
      {"route": "work", "packet": {...}}
      {"route": "escalate", "reason": str}   ← caller falls back

    Never raises: every fault becomes an 'escalate', because the fallback
    (a full brainstormer cycle that sees the messages) is the behaviour this
    replaces and is always safe. The failure this function must never have
    is answering chattily and losing a request.
    """
    # §4.6: any inbound commits a pending draft. The idle loop already does
    # this at the top of the poll; repeating it here is a no-op then, and
    # makes `inbound` correct when called from anywhere else.
    try:
        commit_pending(db, matrix, force=True)
    except Exception as e:
        print(f"⚠️  [LOCUTUS] inbound draft flush failed: "
              f"{type(e).__name__}: {e}")

    contents = [(m.get("content") or "").strip() for m in (unread_messages or [])]
    contents = [c for c in contents if c]
    if not contents:
        return {"route": "escalate", "reason": "empty_batch"}
    # F9: the WHOLE batch, oldest first. A two-message batch where the first
    # carries the requirements and the second says "go ahead" must not be
    # routed on the second alone.
    batch_text = "\n\n".join(contents)

    if not inbound_enabled():
        return {"route": "escalate", "reason": "inbound_disabled"}

    # ── Structural escalations, decided BEFORE any model call ──────────────
    # An awaiting_human project means the system asked Jason a question and
    # stopped. Whatever he says next is the answer to it, even "yes" — and
    # GROUNDING_AUDIT F3 is precisely the story of that approval being eaten
    # at the front door. No classifier gets a vote here.
    if awaiting_human or (root_task
                          and root_task.get("status") == "awaiting_human"):
        print("📨 [LOCUTUS] escalating: project is awaiting_human, so this "
              "message is an answer to the system's own question")
        return {"route": "work",
                "packet": build_inbound_packet(
                    db, batch_text, framing="", kind="modify_existing",
                    floor_markers=["awaiting_human"])}

    floor = _work_floor_markers(batch_text)

    # ── One model call: route, and compose the reply if it is chat ─────────
    try:
        from agents import get_api_client, get_model_name
        from rate_limiter import get_rate_limiter

        if client is None:
            client = get_api_client()
        prompt = (f"Context:\n{_inbound_context(db, root_task)}\n\n"
                  f"New message(s) from Jason "
                  f"({len(contents)}, oldest first):\n\"\"\"\n{batch_text}\n\"\"\"")
        inbound_model = get_model_name("locutus")
        with get_rate_limiter().request_slot(label="locutus_inbound",
                                             model=inbound_model):
            resp = client.chat.completions.create(
                model=inbound_model,
                messages=[
                    {"role": "system", "content": _INBOUND_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.3,
                max_tokens=int(os.environ.get(
                    "LOCUTUS_INBOUND_MAX_TOKENS", "900")),
            )
        parsed = _loads_tolerant(resp.choices[0].message.content or "")
    except Exception as e:
        print(f"⚠️  [LOCUTUS] inbound routing call failed "
              f"({type(e).__name__}: {e}) — escalating to the brainstormer")
        return {"route": "escalate", "reason": f"{type(e).__name__}"}

    if not parsed:
        print("⚠️  [LOCUTUS] inbound response did not parse — escalating")
        return {"route": "escalate", "reason": "unparseable_response"}

    route = str(parsed.get("route") or "").strip().lower()
    reply = (parsed.get("reply") or "").strip()
    framing = (parsed.get("framing") or "").strip()
    kind = str(parsed.get("kind") or "question").strip().lower()
    urgency = str(parsed.get("urgency") or "routine").strip().lower()
    goal_touched = parsed.get("goal_touched") or None

    if route == "chat" and floor:
        print(f"📨 [LOCUTUS] model said chat; work floor overrides "
              f"(matched: {', '.join(floor)}) — escalating")
        route = "work"
    if route == "chat" and not reply:
        print("📨 [LOCUTUS] chat route with no reply text — escalating")
        route = "work"

    if route == "chat":
        print(f"💬 [LOCUTUS] answering directly (no brainstormer cycle): "
              f"{reply[:100]}")
        # A reply to the message he just sent: dedup must not hold it, and
        # a DND he set before writing must not either (see deliver()).
        result = deliver(db, matrix, reply,
                         urgency=urgency_for(reply, default="routine"),
                         reply_to_jason=True)
        if not result.get("ok") or not result.get("sent"):
            # The gate refused Locutus's own reply, the transport died, or
            # the reply was held — Jason asked and has nothing now, so hand
            # it to the brainstormer rather than report it answered. ("held"
            # used to count as handled: ok=True, sent=False, and Jason got
            # silence for the length of a dedup hold.)
            print(f"⚠️  [LOCUTUS] direct reply not delivered "
                  f"({result}) — escalating instead")
            return {"route": "escalate", "reason": "reply_undelivered"}
        return {"route": "conversational", "sent": bool(result.get("sent")),
                "reply": reply, "delivery": result}

    print(f"📨 [LOCUTUS] escalating as work (kind={kind}"
          + (f", floor={','.join(floor)}" if floor else "") + ")")
    return {"route": "work",
            "packet": build_inbound_packet(
                db, batch_text, framing=framing, kind=kind, urgency=urgency,
                goal_touched=goal_touched, floor_markers=floor)}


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
    "flags, decomposition or status chatter), and no references he would "
    "have to look up (section or item numbers like §57 or #19, ids, code "
    "names). Name things by what they are. Ground every claim in the "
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
        with get_rate_limiter().request_slot(label="locutus_report", model=mdl):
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
