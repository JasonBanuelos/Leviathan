"""Worker notes — a lateral channel between workers, carrying its evidence.

Why this exists (2026-09-23). Before this module a worker could reach a
later worker only by a four-hop relay: its result went to the chronicle,
the consolidator (an LLM) rewrote a batch of the chronicle into memory
entries, the brainstormer's FTS retrieval surfaced one if its keywords
matched, and the brainstormer chose to paste it into the next task's
context. Two LLM rewrites and a keyword match, and each hop drops the
thing that matters most here: *how the author knew*. Workers have no
`recall` action (WorkerAction is run_bash/finish/stuck) and their prompt
carries no retrieved memories, so the memory system was never a channel
between workers at all.

A note is short, typed (finding / warning / need), scoped to the goal
(or, for goal-less tasks, to the parent task), and read raw by the next
worker on that scope — no rewrite in between. Notes are also shown to the
brainstormer, which is the only reader who can act on a `need`.

The evidence check is the point (CLAUDE.md: check the artifact, not the
signal). A note cites what it rests on — a file read, a command run, a
DB query, or nothing (`inferred`) — and the citation is checked
MECHANICALLY against the commands the author actually ran in this run,
not taken on the model's word. A citation with no matching command is
stored and shown as UNVERIFIED rather than dropped: surfacing the gap is
more useful than hiding it, and the author is told at post time so it can
fix the note. `verified` is a floor, not a proof — it means a matching
command ran clean, not that the claim follows from its output. Same
Goodhart caveat as the reviewer's probe floor (OPEN_ITEMS #2a); what it
does defeat is a free-text evidence field padded with a command that was
never run.

Rejected alternative: routing notes through memory_entries with a new
category. Memory is consolidated, relevance-pulled and slow — the right
substrate for durable lessons, the wrong one for "the next worker on this
goal needs to know X now". The two stay complementary.

Kill switch: LEVIATHAN_WORKER_NOTES=off disables posting and rendering
without a deploy (read at call time, so a restart is not needed either).
"""

import json
import os
import re
from typing import Callable, Optional

NOTE_KINDS = ("finding", "warning", "need")
EVIDENCE_KINDS = ("read_file", "ran_command", "queried_db", "inferred")

# Caps. A note is a lead, not a report — the deliverables field is for
# evidence dumps. The per-run cap bounds how much of a 30-step budget can
# go to notes and how fast one worker can flood a scope.
NOTES_PER_RUN_CAP = 5
NOTE_CONTENT_CAP = 800
EVIDENCE_REF_CAP = 300
RENDER_LIMIT = 10

# A command reference shorter than this would match nearly any command by
# substring ("ls" is inside "false"), so it cannot identify one.
MIN_COMMAND_REF_LEN = 6
# Same idea for a bare filename matched on its own.
MIN_BASENAME_LEN = 3

_RC_RE = re.compile(r'"returncode"\s*:\s*(-?\d+)')

_WORKER_PREFACE = (
    "Other workers on this goal left these notes (oldest first). They are "
    "leads, not facts. VERIFIED means the author ran a successful command "
    "touching the cited evidence — not that the claim is right. UNVERIFIED "
    "and INFERRED notes rest on nothing checked. Re-check anything your "
    "work depends on before relying on it."
)
_BRAINSTORMER_PREFACE = (
    "Recent notes workers left on this goal (oldest first). A `need` is a "
    "request only you can act on (a decision, access, a missing input). "
    "Evidence tags are mechanical: VERIFIED = a matching command ran clean "
    "in the author's run; UNVERIFIED/INFERRED = nothing checked."
)


def notes_enabled() -> bool:
    return os.environ.get("LEVIATHAN_WORKER_NOTES", "on").strip().lower() != "off"


def observation_returncode(observation: str) -> Optional[int]:
    """The returncode from an env_adapter observation, or None if absent.

    env_adapter.execute returns json.dumps({"returncode", "output", ...});
    the regex fallback covers an observation that is not clean JSON.
    """
    try:
        rc = json.loads(observation).get("returncode")
        return rc if isinstance(rc, int) else None
    except (ValueError, TypeError, AttributeError):
        m = _RC_RE.search(observation or "")
        return int(m.group(1)) if m else None


def _norm(text: str) -> str:
    text = " ".join((text or "").split())
    return text[2:] if text.startswith("$ ") else text


def verify_evidence(evidence_kind: str, evidence_ref: str,
                    executed: list[dict]) -> tuple[str, str]:
    """Check a cited piece of evidence against the commands actually run.

    ``executed`` is the author's own run so far: [{"command", "returncode"}].
    Returns (status, detail), status in verified / unverified / inferred.

    - read_file: some command that ran clean (rc=0) contains the path or
      its basename. A failed `cat` is not a read.
    - queried_db: some command that ran clean contains the cited query
      text. A failed query shows nothing about DB state.
    - ran_command: some command contains the cited text, ANY return code —
      "the build fails" is a finding whose evidence is a failing command.
      The rc is recorded in the detail so the reader sees which.
    """
    if evidence_kind == "inferred":
        return "inferred", "no evidence cited"
    ref = _norm(evidence_ref)
    if not ref:
        return "unverified", f"{evidence_kind} cited with no evidence_ref"

    if evidence_kind == "read_file":
        needles = [ref]
        base = os.path.basename(ref.rstrip("/"))
        if base and base != ref and len(base) >= MIN_BASENAME_LEN:
            needles.append(base)
        matched = [e for e in executed
                   if any(n in _norm(e.get("command", "")) for n in needles)]
        clean = [e for e in matched if e.get("returncode") == 0]
        if clean:
            return "verified", f"author ran: {clean[-1]['command'][:200]}"
        if matched:
            return ("unverified",
                    f"every command touching {ref!r} failed "
                    f"(last rc={matched[-1].get('returncode')})")
        return "unverified", f"no command in the author's run touched {ref!r}"

    if evidence_kind in ("ran_command", "queried_db"):
        if len(ref) < MIN_COMMAND_REF_LEN:
            return ("unverified",
                    f"evidence_ref {ref!r} is too short to identify a command")
        matched = [e for e in executed if ref in _norm(e.get("command", ""))]
        if evidence_kind == "queried_db":
            clean = [e for e in matched if e.get("returncode") == 0]
            if clean:
                return "verified", f"author ran: {clean[-1]['command'][:200]}"
            if matched:
                return ("unverified",
                        f"the matching query failed "
                        f"(rc={matched[-1].get('returncode')})")
            return ("unverified",
                    "no command in the author's run contains that query")
        if matched:
            e = matched[-1]
            return ("verified",
                    f"author ran (rc={e.get('returncode')}): "
                    f"{e['command'][:200]}")
        return ("unverified",
                "no command in the author's run contains that text")

    return "unverified", f"unknown evidence_kind {evidence_kind!r}"


def make_note_poster(db, task_id: str, goal_id: Optional[str],
                     parent_task_id: Optional[str]) -> Optional[Callable]:
    """A per-run `post_note` handler for AgentRunner.run_agentic.

    Returns None when notes are disabled; run_agentic then answers a
    post_note step with "not available" and the worker carries on. Every
    failure comes back as an observation, never an exception — a note is
    never worth killing a worker run over.
    """
    if not notes_enabled():
        return None
    state = {"posted": 0}

    def post_note(parsed, executed: list[dict]) -> str:
        if state["posted"] >= NOTES_PER_RUN_CAP:
            return json.dumps({"error": (
                f"note cap reached ({NOTES_PER_RUN_CAP} per run). Put "
                f"anything else in your deliverables.")})
        kind = (getattr(parsed, "note_kind", None) or "").strip().lower()
        content = (getattr(parsed, "note_content", None) or "").strip()
        ev_kind = (getattr(parsed, "evidence_kind", None) or "").strip().lower()
        ev_ref = (getattr(parsed, "evidence_ref", None) or "").strip()

        errors = []
        if kind not in NOTE_KINDS:
            errors.append(f"note_kind must be one of {list(NOTE_KINDS)}")
        if not content:
            errors.append("note_content is empty")
        if ev_kind not in EVIDENCE_KINDS:
            errors.append(f"evidence_kind must be one of {list(EVIDENCE_KINDS)}")
        if errors:
            return json.dumps({"error": "note not posted: " + "; ".join(errors)})

        truncated = len(content) > NOTE_CONTENT_CAP
        content = content[:NOTE_CONTENT_CAP]
        ev_ref = ev_ref[:EVIDENCE_REF_CAP]
        status, detail = verify_evidence(ev_kind, ev_ref, executed)
        try:
            note_id = db.add_worker_note(
                task_id=task_id, goal_id=goal_id,
                parent_task_id=parent_task_id, note_kind=kind,
                content=content, evidence_kind=ev_kind,
                evidence_ref=ev_ref or None, evidence_status=status,
                evidence_detail=detail,
            )
        except Exception as e:
            print(f"⚠️  [worker_notes] note not stored: {e}")
            return json.dumps({
                "error": f"note not stored: {type(e).__name__}: {e}"})
        state["posted"] += 1

        result = {"posted": note_id, "evidence_status": status,
                  "detail": detail}
        if truncated:
            result["truncated_to"] = NOTE_CONTENT_CAP
        if status == "unverified":
            result["note"] = (
                "Readers will see this marked UNVERIFIED. To fix it, run "
                "the command that establishes the claim, then post again "
                "citing that command.")
        print(f"      [WorkerNote] #{note_id} {kind} evidence={ev_kind}:"
              f"{status} task={task_id}")
        return json.dumps(result)

    return post_note


def _tag(n: dict) -> str:
    kind = n.get("note_kind", "?")
    ev_kind = n.get("evidence_kind", "?")
    ref = n.get("evidence_ref") or ""
    status = n.get("evidence_status", "?")
    if status == "inferred":
        return f"[{kind} · INFERRED — no evidence cited]"
    cite = f"{ev_kind} `{ref[:120]}`" if ref else ev_kind
    if status == "verified":
        return f"[{kind} · VERIFIED · {cite}]"
    return (f"[{kind} · UNVERIFIED · cited {cite} — "
            f"{(n.get('evidence_detail') or '')[:160]}]")


def render_notes(db, goal_id: Optional[str], parent_task_id: Optional[str],
                 exclude_task_id: Optional[str] = None,
                 limit: int = RENDER_LIMIT,
                 audience: str = "worker") -> str:
    """Notes on a scope as prompt text, or "" if none / disabled / error.

    Never raises: a failed read costs the reader a lead, not the run.
    """
    if not notes_enabled():
        return ""
    try:
        notes = db.get_worker_notes(
            goal_id=goal_id, parent_task_id=parent_task_id,
            exclude_task_id=exclude_task_id, limit=limit)
    except Exception as e:
        print(f"⚠️  [worker_notes] read failed (non-fatal): {e}")
        return ""
    if not notes:
        return ""
    lines = [_BRAINSTORMER_PREFACE if audience == "brainstormer"
             else _WORKER_PREFACE, ""]
    for n in notes:
        author = n.get("task_id") or "?"
        if n.get("author_status"):
            author += f" ({n['author_status']})"
        lines.append(f"- {_tag(n)} from {author} at {n.get('created_at', '?')}")
        for line in (n.get("content") or "").splitlines() or [""]:
            lines.append(f"  {line}")
    return "\n".join(lines)
