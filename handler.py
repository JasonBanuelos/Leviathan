"""
Handler module for processing BrainstormerOutput and executing worker tasks.
"""

import json
import re
import traceback
import unicodedata
import difflib
import time
from datetime import datetime, timedelta
from typing import Optional

from agents import (
    BrainstormerOutput, WorkerAction, HandlerResult,
    grade_subtask_context, f4_context_gate_mode, F4_REQUIRED_ELEMENTS,
)
from db import MiniDatabase, make_id
from prompt_loader import PromptLoader


def safe_matrix_send(matrix, text: str):
    """Safely send a message to Matrix, handling errors gracefully."""
    try:
        matrix.send_message(text)
    except Exception as e:
        print(f"⚠️  Matrix send failed: {type(e).__name__}: {e}")


def safe_matrix_send_file(matrix, filepath: str, filename: str = None):
    """Safely send a file to Matrix, handling errors gracefully."""
    try:
        matrix.send_file(filepath, filename)
    except Exception as e:
        print(f"⚠️  Matrix send_file failed: {type(e).__name__}: {e}")


# ── Reviewer grounding (GROUNDING audit F2+F6) ──────────────────────────────
# The reviewer used to be single-turn and toolless: it graded the worker's
# deliverables TEXT, so rung 2 of the ground-truth ladder ("a done task
# exists") was rung 4 (agent say-so) in costume — task_f567e586 already
# faked checkmarks past it. Two layers now stand between say-so and a pass:
#   (a) artifact_precheck (2026-07-13; +git tracking 2026-07-20, #24.4)
#       injects whether the files the deliverables name exist, with size,
#       age, and git tracking status, checked against the filesystem AT
#       REVIEW TIME — an untracked-on-no-branch file cited as canon is the
#       job-631401 litter shape;
#   (b) run_review (2026-07-19, agents.py) gives the reviewer read-only
#       bash and mechanically refuses passed=true until at least one probe
#       has inspected a claimed artifact's content.
# _stamp_review_failed closes F6: a reviewer crash used to leave the task
# 'done' with reviewer_verdict NULL — indistinguishable afterward from a
# reviewed done (Law 4). Shape (c) — real test execution — remains future
# work (thesis item 1).

# Path-like claims: either something with a directory separator in it, or a
# bare filename with an alphabetic extension (v2.3 / "3.5x" don't match).
_ARTIFACT_TOKEN_RE = re.compile(
    r"(?<![\w/.-])"
    r"(~?/?(?:[\w.-]+/)+[\w.-]+"      # has at least one slash
    r"|[\w-]+\.[A-Za-z][A-Za-z0-9]{1,4})"  # bare file.ext
    r"(?![\w/])"
)


def _humanize_age(seconds: float) -> str:
    if seconds < 90:
        return f"{int(seconds)}s ago"
    if seconds < 5400:
        return f"{int(seconds / 60)}m ago"
    if seconds < 172800:
        return f"{seconds / 3600:.1f}h ago"
    return f"{int(seconds / 86400)}d ago"


def artifact_precheck(deliverables: str, max_paths: int = 15) -> str:
    """Mechanical existence check of every path-like claim in the worker's
    deliverables. Returns a section to append to the reviewer prompt."""
    header = ("\n\n## Artifact pre-check (mechanical — run against the "
              "filesystem at review time, NOT the worker's claim)\n")
    if not deliverables or not deliverables.strip():
        return header + ("The worker provided no deliverables text. There "
                         "is nothing verifiable here; do not pass on "
                         "say-so.\n")

    # URLs and MXC URIs are not filesystem claims — drop them before
    # tokenizing so 'matrix.org/abc' doesn't get statted as a path.
    text = re.sub(r"\w+://\S+", " ", deliverables)

    seen = []
    for m in _ARTIFACT_TOKEN_RE.finditer(text):
        tok = m.group(1).rstrip(".,;:")
        if len(tok) < 4 or tok in seen:
            continue
        seen.append(tok)
        if len(seen) >= max_paths:
            break

    if not seen:
        return header + ("No file paths detected in the deliverables text — "
                         "nothing was mechanically verifiable. Weigh "
                         "unverifiable claims accordingly.\n")

    from provenance import file_provenance
    lines = []
    any_untracked = False
    for tok in seen:
        prov = file_provenance(tok)
        if not prov.get("exists"):
            lines.append(f"- {tok}: MISSING")
            continue
        if prov.get("is_dir"):
            lines.append(f"- {tok}: EXISTS (directory)")
            continue
        # Git tracking status is the load-bearing bit (#24.4): mtime is
        # rewritten wholesale by every deploy checkout, but an untracked
        # file on no branch is provably not part of the reviewed codebase —
        # the job-631401 stray-test shape (litter a worker mistook for a
        # canonical requirement). 'unknown' (outside any work tree, e.g. a
        # /tmp artifact) is NOT flagged — untracked-there is expected.
        #
        # #24.4b: the origin header is the tiebreaker among non-tracked
        # files. An untracked file WITH a Leviathan-Origin header is a
        # self-authored artifact carrying its provenance (a report this
        # task wrote), NOT inherited litter; without one it is
        # indistinguishable from a stray and the litter flag stands. This
        # is the "no header → not citable as canon" rule at the read side.
        tracking = prov.get("tracking")
        origin = prov.get("origin")
        origin_note = f", origin: {origin}" if origin else ""
        if tracking == "tracked":
            tag = "tracked in git"
        elif tracking == "untracked":
            if origin:
                tag = "untracked but self-authored (origin header present)"
            else:
                tag = ("⚠️ UNTRACKED, no origin header — on no branch, "
                       "provenance unknown (possible inherited litter)")
                any_untracked = True
        else:
            tag = "tracking n/a (outside the repo)"
        lines.append(
            f"- {tok}: EXISTS — {prov['size']} bytes, "
            f"modified {_humanize_age(prov['mtime_age_s'])}, "
            f"{tag}{origin_note}"
        )
    guidance = (
        "\nA MISSING artifact that the deliverables claim was created is "
        "grounds to fail the review. An artifact last modified long before "
        "this task ran was not produced by it."
    )
    if any_untracked:
        guidance += (
            "\n⚠️ An UNTRACKED file with no origin header is on no git branch "
            "and carries no provenance — it is not part of the reviewed "
            "codebase and is not citable as canon. If the worker treated such "
            "a file as an authority (a spec/test it changed code to satisfy), "
            "that is inherited litter: fail the review and say so."
        )
    return header + "\n".join(lines) + guidance + "\n"


def _stamp_review_failed(db: MiniDatabase, task_id: str, err) -> None:
    """Stamp a failed/absent review so it is never mistaken for a passed one.
    The task keeps the worker's status; the verdict column records that no
    review happened."""
    try:
        db.update_task_result(
            task_id,
            reviewer_verdict=f"REVIEW_FAILED: {str(err)[:300]}",
        )
        print(f"⚠️  Stamped REVIEW_FAILED on {task_id}")
    except Exception as e2:
        print(f"⚠️  Could not stamp REVIEW_FAILED on {task_id}: {e2}")
    try:
        t = db.get_task(task_id) or {}
        db.record_failure(
            task_id=task_id,
            goal_id=t.get('goal_id'),
            failure_kind='review_absent',
            task_goal=t.get('goal'),
            worker_prompt_excerpt=t.get('worker_prompt'),
            root_cause=str(err),
        )
    except Exception as e:
        print(f"failure capture failed in _stamp_review_failed: {e}")
    try:
        t = db.get_task(task_id) or {}
        goal_id = t.get('goal_id')
        ts = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        db.append_failure_to_scratchpad(goal_id, f'[FAILURE {ts}] source=review_absent task={task_id} :: {str(err)[:500]}')
    except Exception as e:
        print(f'failure scratchpad capture failed in _stamp_review_failed: {e}')

def _compute_strategy_similarity(prompt_a: str, prompt_b: str) -> float:
    """Compute similarity ratio between two prompts using SequenceMatcher."""
    # Handle edge cases: empty prompts
    if not prompt_a and not prompt_b:
        return 1.0  # Both empty means identical
    if not prompt_a or not prompt_b:
        return 0.0  # One empty, one not means completely different
    
    return difflib.SequenceMatcher(None, prompt_a, prompt_b).ratio()



# =====================================================================
# DUPLICATE DETECTION FOR SYSTEM MESSAGES
# =====================================================================

def _get_word_set(text: str) -> set:
    """Extract normalized word set from text for Jaccard similarity."""
    # Normalize: lowercase, remove punctuation, split into words
    normalized = re.sub(r'[^\w\s]', ' ', text.lower())
    words = normalized.split()
    return set(words)


def _jaccard_similarity(text1: str, text2: str) -> float:
    """Calculate Jaccard similarity between two texts."""
    set1 = _get_word_set(text1)
    set2 = _get_word_set(text2)
    
    if not set1 and not set2:
        return 1.0  # Both empty = identical
    if not set1 or not set2:
        return 0.0  # One empty, one not = different
    
    intersection = len(set1 & set2)
    union = len(set1 | set2)
    
    return intersection / union if union > 0 else 0.0


def _has_10_word_phrase_match(text1: str, text2: str) -> bool:
    """Check if any 10-word phrase from text1 appears in text2."""
    # Normalize both texts
    norm1 = re.sub(r'[^\w\s]', ' ', text1.lower())
    norm2 = re.sub(r'[^\w\s]', ' ', text2.lower())
    
    words1 = norm1.split()
    words2 = norm2.split()
    
    if len(words1) < 10:
        return False
    
    # Generate all 10-word phrases from text1
    phrases1 = []
    for i in range(len(words1) - 9):
        phrase = ' '.join(words1[i:i+10])
        phrases1.append(phrase)
    
    # Check if any phrase appears in text2
    text2_str = ' '.join(words2)
    for phrase in phrases1:
        if phrase in text2_str:
            return True
    
    return False


def _is_duplicate_message(db: MiniDatabase, new_content: str) -> bool:
    """
    Check if a message is a duplicate of recent system messages.
    
    Checks:
    - Last 10 'system' messages from database
    - >70% Jaccard similarity OR any 10-word phrase match
    - Only considers messages within 24 hours
    
    Returns True if duplicate should be suppressed, False otherwise.
    """
    try:
        # Get last 10 system messages with timestamps
        with db._get_connection() as conn:
            cursor = conn.execute(
                "SELECT content, created_at FROM messages WHERE sender = 'system' ORDER BY created_at DESC LIMIT 10"
            )
            recent_messages = [(row["content"], row["created_at"]) for row in cursor.fetchall()]
    except Exception as e:
        print(f"⚠️  Failed to fetch recent messages for dedup: {e}")
        return False
    
    if not recent_messages:
        return False
    
    # Calculate cutoff time (24 hours ago)
    cutoff_time = datetime.now() - timedelta(hours=24)
    
    for recent_content, created_at in recent_messages:
        # Parse timestamp - SQLite stores as ISO format or similar
        try:
            if isinstance(created_at, str):
                # Try common formats
                for fmt in ["%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"]:
                    try:
                        msg_time = datetime.strptime(created_at, fmt)
                        break
                    except ValueError:
                        continue
                else:
                    # If no format matched, assume it's recent
                    msg_time = datetime.now()
            else:
                msg_time = datetime.now()
        except Exception:
            msg_time = datetime.now()
        
        # Skip messages older than 24 hours
        if msg_time < cutoff_time:
            continue
        
        # Check for >70% Jaccard similarity
        jaccard = _jaccard_similarity(new_content, recent_content)
        if jaccard > 0.70:
            return True
        
        # Check for 10-word phrase match
        if _has_10_word_phrase_match(new_content, recent_content):
            return True
        if _has_10_word_phrase_match(recent_content, new_content):
            return True
    
    return False


def _send_system_notification(matrix, db: MiniDatabase, msg: str,
                              reply_to_jason: bool = False,
                              event_notice: bool = False) -> bool:
    """
    Send a system notification with duplicate detection.

    Returns True if message was sent, False if suppressed as duplicate.

    ``event_notice=True`` is for text this module writes about one event
    (a goal created, a goal done). It skips the text-duplicate check, which
    exists for the model repeating itself: once a notice names its goal,
    "✅ Goal done: X" shares X with "🎯 New goal: X" and would be suppressed
    whenever X runs ten words or more. It is also marked not rewritable, so
    the shorthand check can't refuse wording nobody can change. The
    altitude gate and Locutus's own collapse (which holds, never drops)
    still apply.
    """
    # Check for duplicates
    if not event_notice and _is_duplicate_message(db, msg):
        print(f"[DEDUP] Suppressed duplicate message: {msg[:100]}...")
        return False

    # Route through Locutus's send door (LOCUTUS_SPEC Phase 1): sends now if the
    # door is open, else stashes into the living draft for delivery when quiet
    # hours end. deliver() owns the save_message on actual send. A held message
    # still counts as handled (True) — it is not a duplicate to re-emit.
    # urgency_for() decides routine vs fire from one definition rather than
    # this call site growing its own: fire only when the text LEADS with 🚨,
    # never inferred from words in the body. ``reply_to_jason`` marks an
    # answer to a message he just sent (dedup never holds it; a DND he set
    # before writing does not either) — see locutus.deliver.
    import locutus
    result = locutus.deliver(db, matrix, msg,
                             urgency=locutus.urgency_for(msg),
                             reply_to_jason=reply_to_jason,
                             rewritable=not event_notice)
    return bool(result.get("ok"))


def _named(text: str, limit: int = 160) -> str:
    """``text`` on one line, cut at a word boundary. How a notice names a
    goal or project for Jason: by what it is, not by its id."""
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    return t[:limit].rsplit(" ", 1)[0] + "…"


# =====================================================================
# MODE HANDLERS
# =====================================================================

def _normalize_mode(mode: str) -> str:
    """Normalize mode string to handle various formats."""
    if not mode:
        return "idle_ack"
    mode = mode.lower().strip()
    # Remove accents and normalize unicode
    mode = unicodedata.normalize('NFKD', mode).encode('ASCII', 'ignore').decode('ASCII')
    # Replace common variations
    mode = mode.replace(" ", "_").replace("-", "_")
    return mode


def handle_brainstormer_output(
    output: BrainstormerOutput,
    db: MiniDatabase,
    matrix,
    worker_runner,
    reviewer_runner,
    loader: PromptLoader,
    active_root: Optional[dict],
) -> HandlerResult:
    """
    Main dispatch handler for brainstormer output.
    Routes to appropriate mode handler based on output.mode.
    """
    mode = _normalize_mode(output.mode)
    
    handlers = {
        "idle_ack": _handle_idle_ack,
        "needs_human": _handle_needs_human,
        "project_complete": _handle_project_complete,
        "decomposition": _handle_decomposition,
        "worker_prompt": _handle_worker_prompt,
        "new_project": _handle_new_project,
        "switch_project": _handle_switch_project,
        "set_goal": _handle_set_goal,
        "mark_goal_done": _handle_mark_goal_done,
        "restart_system": _handle_restart_system,
    }
    
    handler = handlers.get(mode)
    if handler is None:
        print(f"⚠️  Unknown mode '{output.mode}', treating as idle_ack")
        handler = _handle_idle_ack

    # GROUNDING_AUDIT F4: resolved_task_ids is honored on EVERY mode —
    # matching what the prompt has always advertised — through one gated
    # path (reason required, scoped to the active root's descendants).
    # Runs before mode dispatch so a mode handler crash can't half-apply
    # the batch invisibly.
    try:
        _resolve_tasks(output, db, active_root)
    except Exception as e:
        print(f"⚠️  resolved_task_ids handling failed: "
              f"{type(e).__name__}: {e}")

    return handler(output, db, matrix, worker_runner, reviewer_runner, loader, active_root)


def _handle_idle_ack(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle idle acknowledgment - no action needed."""
    if output.conversational_reply:
        # Use deduplication for conversational replies too
        if _send_system_notification(matrix, db, output.conversational_reply,
                                     reply_to_jason=True):
            return HandlerResult.SENT_MESSAGE
    return HandlerResult.NO_ACTION


def _handle_needs_human(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle needs_human mode - notify Jason and pause project."""
    if not output.message_to_jason:
        print("⚠️  needs_human mode but no message_to_jason provided")
        return HandlerResult.NO_ACTION
    
    msg = f"🛑 {output.message_to_jason}"
    
    # Check for duplicates before sending
    if _is_duplicate_message(db, msg):
        print(f"[DEDUP] Suppressed duplicate message: {msg[:100]}...")
        # Still update task status even if message is suppressed
        if active_root:
            try:
                db.update_task_status(active_root["id"], "awaiting_human")
            except Exception as e:
                print(f"⚠️  Failed to update task status: {e}")
        return HandlerResult.SENT_MESSAGE
    
    # Route through Locutus's send door. A "blocked, need you" note is routine,
    # not fire — it can wait until morning rather than waking Jason (LOCUTUS_SPEC
    # §3), and the 🛑 prefix deliberately does NOT earn fire urgency.
    #
    # `fire` had no emitter anywhere, so distress passed the classifier and
    # then waited thirteen hours behind the door. urgency_for() now gives it
    # one — but only when message_to_jason LEADS with 🚨, an explicit choice
    # (corrected 2026-09-22: it was first inferred from "emergency" /
    # "irreversible" anywhere in the text, which fired on "no emergency" and
    # on post-mortems). Ordinary "blocked, need you" stays routine, and a
    # 🚨 on housekeeping content is downgraded inside deliver().
    import locutus
    locutus.deliver(db, matrix, msg, urgency=locutus.urgency_for(msg))

    if active_root:
        try:
            db.update_task_status(active_root["id"], "awaiting_human")
        except Exception as e:
            print(f"⚠️  Failed to update task status: {e}")
    
    return HandlerResult.SENT_MESSAGE


def _handle_project_complete(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle project_complete mode - mark project as done and notify."""
    # GROUNDING audit F1: this was the ungated sibling of mark_goal_done —
    # the task-tier actuator run 618486 actually used to walk a project to
    # 'done' over incomplete children, and the natural reroute target once
    # the goal-level done-gate is enforced. A project with pending/active/
    # failed/stuck children is not complete; saying so used to be accepted
    # at face value and only caught afterward by the reactivation machinery
    # (a diary, not a gate — Law 2), which §54 showed is itself a
    # resurrection hazard. failed_resolved and done children don't block.
    from db import DONE_GATE_MODE
    if active_root and DONE_GATE_MODE != "off":
        try:
            has_incomplete = db.has_incomplete_tasks(active_root["id"])
        except Exception as e:
            print(f"⚠️  project_complete gate check failed (allowing): {e}")
            has_incomplete = False
        if has_incomplete:
            if DONE_GATE_MODE == "warn":
                print(f"⚠️  [DONE_GATE:warn] project_complete on "
                      f"{active_root['id']} with incomplete children — "
                      f"would refuse under enforce")
            else:
                reason = (
                    f"[DONE_GATE] Refused project_complete on "
                    f"{active_root['id']}: incomplete child tasks remain. "
                    f"Finish them, retire the obsolete ones "
                    f"(failed_resolved with a reason), or use needs_human "
                    f"if the remainder needs Jason's call. A project is "
                    f"not complete while its own children say otherwise."
                )
                print(f"⛔ {reason}")
                try:
                    db.save_message("system", reason)
                except Exception:
                    pass
                return HandlerResult.NO_ACTION

    # Say which project. A bare "Project complete!" also matched the previous
    # one word for word, so a second completion within a day could be
    # suppressed as a duplicate.
    name = _named((active_root or {}).get("goal", ""))
    msg = f"✅ Project complete: {name}" if name else "✅ Project complete!"
    _send_system_notification(matrix, db, msg, event_notice=True)
    return HandlerResult.PROJECT_COMPLETE



def _handle_decomposition(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle decomposition mode - create subtasks from sub-strategies."""
    if not active_root:
        print("⚠️  Decomposition mode but no active project")
        return HandlerResult.NO_ACTION
    
    if not output.subtasks:
        print("⚠️  Decomposition mode but no subtasks provided")
        return HandlerResult.NO_ACTION

    # Dedup against existing children. Re-decomposing the same root (e.g. after
    # a premature-completion reactivation) was creating fresh duplicates of
    # subtasks that already existed — the F1/F4/F5/F8 churn, where the same goal
    # appeared as multiple done/pending children. Skip any subtask whose goal
    # matches an existing child that is still live or already done. Failed /
    # failed_resolved children do NOT block, so a re-decomposition can still
    # legitimately replace a failed attempt.
    def _norm_goal(g: str) -> str:
        return " ".join((g or "").lower().split())

    try:
        existing_children = db.get_children(active_root["id"])
    except Exception as e:
        print(f"⚠️  Could not load existing children for dedup: {e}")
        existing_children = []
    blocking_goals = {
        _norm_goal(c.get("goal", "")) for c in existing_children
        if c.get("status") not in ("failed", "failed_resolved")
    }

    created_tasks = []
    skipped_duplicates = 0
    for subtask in output.subtasks:
        if _norm_goal(subtask.goal) in blocking_goals:
            skipped_duplicates += 1
            print(f"⏭️  Skipping duplicate subtask '{subtask.goal[:50]}...': "
                  f"a live or completed child with the same goal already exists")
            continue
        # F4: Validate decomposition context
        if not subtask.context or len(subtask.context.strip()) == 0:
            print(f"⚠️  Skipping subtask '{subtask.goal[:40]}...': empty context")
            continue

        # Grading is the shared agents.grade_subtask_context so this check
        # cannot drift from the brainstormer's in-loop reject.
        required_elements, _missing = grade_subtask_context(subtask.context)
        # Gate decided 2026-07-19 (OPEN_ITEMS #24.2, superseding the
        # 2026-07-13 warn-only decision): ENFORCE for code-domain subtasks
        # via the LEVIATHAN_F4_CONTEXT_GATE knob (defaults to the done-gate
        # ramp); everything else stays warn-only BY DESIGN. The primary
        # teeth live in the brainstormer's in-loop reject (retry while
        # steps remain — agents._f4_reject_message); this creation-time
        # skip is the backstop for decompositions arriving by other paths.
        # A stray aspirational test tried to ratchet the warn to a blanket
        # hard reject without that retry path (job 631401) — widening the
        # enforcement scope beyond code needs a queue decision, not a test.
        if required_elements < F4_REQUIRED_ELEMENTS:
            if subtask.domain == "code" and f4_context_gate_mode() == "enforce":
                print(f"⛔ [F4_GATE] Skipping code subtask '{subtask.goal[:40]}...': "
                      f"insufficient context ({required_elements}/"
                      f"{F4_REQUIRED_ELEMENTS} required elements; "
                      f"missing: {', '.join(_missing)})")
                continue
            print(f"⚠️  Warning: Subtask '{subtask.goal[:40]}...' has insufficient context (found {required_elements}/5 required elements)")
            print(f"    Context should include: file paths, code snippets, findings, decisions, or rejected approaches")
        
        try:
            task_id = make_id("task")
            db.create_task(
                task_id,
                subtask.goal,
                domain=subtask.domain,
                parent_id=active_root["id"],
                context_blob=subtask.context,
            )
            created_tasks.append(task_id)
            # Guard against duplicates within this same decomposition batch too.
            blocking_goals.add(_norm_goal(subtask.goal))
        except Exception as e:
            print(f"⚠️  Failed to create subtask: {e}")

    if skipped_duplicates:
        print(f"⏭️  Skipped {skipped_duplicates} duplicate subtask(s) already present under {active_root['id']}")

    if created_tasks:
        # Not sent to Jason. How a project was split up is decomposition
        # mechanics, which the altitude contract keeps from him: the gate
        # already refused this at three or more subtasks, and one or two
        # leaked through as bare task ids. Project switches went silent for
        # the same reason.
        print(f"📋 Created {len(created_tasks)} subtask(s) under "
              f"{active_root['id']}: {', '.join(created_tasks)}")
        return HandlerResult.CREATED_WORK

    return HandlerResult.NO_ACTION


def _handle_worker_prompt(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle worker_prompt mode - execute task and review."""
    if not output.task_goal or not output.worker_prompt:
        print("⚠️  worker_prompt mode but missing task_goal or worker_prompt")
        return HandlerResult.NO_ACTION
    
    return execute_and_review(
        output, db, matrix, worker_runner, reviewer_runner, loader, active_root
    )


def _handle_new_project(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle new_project mode - create a new root task."""
    if not output.project_goal:
        print("⚠️  new_project mode but no project_goal provided")
        return HandlerResult.NO_ACTION
    
    # Enforce goal-linking: reject projects without goal_id
    if not output.goal_id:
        print("⚠️  Cannot create project without goal_id. Use set_goal mode first or link to an existing goal.")
        return HandlerResult.NO_ACTION
    
    # Pause current project if requested
    if output.pause_current and active_root:
        try:
            db.update_task_status(active_root["id"], "paused")
        except Exception as e:
            print(f"⚠️  Failed to pause current project: {e}")
    
    # Fetch recent conversation context
    context_blob = ""
    try:
        recent_messages = db.get_recent_messages(limit=20)
        if recent_messages:
            formatted_messages = []
            for msg in recent_messages:
                sender = msg.get("sender", "unknown").capitalize()
                content = msg.get("content", "")
                formatted_messages.append(f"- {sender}: {content}")
            context_blob = "Conversation context: " + " ".join(formatted_messages)
    except Exception as e:
        print(f"⚠️  Failed to fetch recent messages: {e}")
        context_blob = ""  # Fallback to empty string

    # Safeguard: Check for empty/short context
    if len(context_blob) == 0:
        print("⚠️  Warning: context_blob is empty - no conversation context captured")
    elif len(context_blob) < 50:
        print(f"⚠️  Warning: context_blob is suspiciously short ({len(context_blob)} chars)")
    
    # Safeguard: Detect vague referents with limited context
    vague_referents = ['that', 'this', 'it', 'those', 'these']
    goal_lower = output.project_goal.lower()
    if any(ref in goal_lower for ref in vague_referents) and len(context_blob) < 200:
        print("⚠️  Warning: Goal contains vague referents (that/this/it/those/these) with limited context - may need more context")

    # Create new project
    try:
        project_id = make_id("task")
        db.create_task(
            project_id,
            output.project_goal,
            parent_id=None,
            context_blob=context_blob,
            domain="general",
            goal_id=output.goal_id,
        )
        _send_system_notification(
            matrix, db, f"🆕 New project: {_named(output.project_goal)}",
            event_notice=True)
        return HandlerResult.SWITCHED
    except Exception as e:
        print(f"⚠️  Failed to create new project: {e}")
        return HandlerResult.NO_ACTION


def _handle_switch_project(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle switch_project mode - switch to a different project."""
    target_id = output.target_project_id
    
    if target_id == "next" or not target_id:
        # Auto-select next project
        try:
            other_projects = db.get_other_projects_summary(
                exclude_root_id=active_root["id"] if active_root else None
            )
            if other_projects:
                target_id = other_projects[0]["id"]
            else:
                print("⚠️  No other projects to switch to")
                return HandlerResult.NO_ACTION
        except Exception as e:
            print(f"⚠️  Failed to get other projects: {e}")
            return HandlerResult.NO_ACTION
    
    # GROUNDING_AUDIT F7: validate the target BEFORE touching the current
    # project. The old order paused the active root first, so a bogus or
    # terminal target id left NO active project while reporting SWITCHED —
    # the actuator lied about success and stranded the loop. A done /
    # failed_resolved root must go through the reactivation machinery,
    # not be re-activated by a switch.
    try:
        target = db.get_task(target_id)
    except Exception as e:
        print(f"⚠️  switch_project: target lookup failed: {e}")
        return HandlerResult.NO_ACTION
    if target is None:
        print(f"⚠️  [SWITCH_REFUSED] switch_project: no task with id "
              f"{target_id} — nothing switched.")
        return HandlerResult.NO_ACTION
    if target.get("status") not in ("active", "paused", "pending"):
        print(f"⚠️  [SWITCH_REFUSED] switch_project: {target_id} is "
              f"'{target.get('status')}' — a terminal root is not "
              f"switchable; reactivation (or retire_task) is the honest "
              f"path.")
        return HandlerResult.NO_ACTION

    try:
        # Pause current project
        if active_root:
            db.update_task_status(active_root["id"], "paused")

        # Activate target project
        db.update_task_status(target_id, "active")

        # Project switches are silent — Jason found these notifications noise
        # (Locutus Phase 1 follow-up). The switch still happens; no ping.
        return HandlerResult.SWITCHED
    except Exception as e:
        print(f"⚠️  Failed to switch project: {e}")
        return HandlerResult.NO_ACTION


def _handle_set_goal(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle set_goal mode - create a new goal."""
    if not output.goal_description:
        print("⚠️  set_goal mode but no goal_description provided")
        return HandlerResult.NO_ACTION

    # GROUNDING creation-side forcing function, decide-path flavor. The
    # decide is terminal (no in-cycle retry), so under 'enforce' an
    # undeclared goal is refused with a chronicle message the next cycle
    # sees — the same discipline as the done-gate refusal below. The
    # BrainstormerOutput set_goal mode carries no kind/done_condition
    # fields, so a decide-path set_goal is always untyped: it warns under
    # 'warn' and is refused under 'enforce', steering goal creation toward
    # the structural-cycle tool where the declaration is correctable.
    from db import goal_creation_gate_mode
    gate_mode = goal_creation_gate_mode()
    if gate_mode == "enforce":
        reason = (
            f"[CREATION_GATE] Refused decide-mode set_goal ('"
            f"{output.goal_description[:120]}'): new goals must declare "
            f"goal_kind ('destination' or 'direction'), and destinations "
            f"must declare a done_condition. Create the goal from a "
            f"structural cycle with the set_goal ACTION, which carries "
            f"those fields."
        )
        print(f"⛔ {reason}")
        try:
            db.save_message("system", reason)
        except Exception:
            pass
        return HandlerResult.NO_ACTION
    if gate_mode == "warn":
        print("⚠️  [CREATION_GATE:warn] decide-mode set_goal creates an "
              "untyped goal (no kind, no done_condition)")

    try:
        goal_id = make_id("goal")
        db.create_goal(
            goal_id=goal_id,
            description=output.goal_description,
            priority=output.goal_priority,
        )
        
        # Add edges if provided
        for edge in output.edges:
            try:
                db.add_goal_edge(goal_id, edge.to_goal, edge.relation)
            except Exception as e:
                print(f"⚠️  Failed to add goal edge: {e}")
        
        # Link to current project if requested
        if output.link_current_project and active_root:
            try:
                db.update_task_goal(active_root["id"], goal_id)
            except Exception as e:
                print(f"⚠️  Failed to link current project {active_root['id']} to goal {goal_id}: {e}")
        
        _send_system_notification(
            matrix, db, f"🎯 New goal: {_named(output.goal_description)}",
            event_notice=True)
        return HandlerResult.SENT_MESSAGE
    except Exception as e:
        print(f"⚠️  Failed to create goal: {e}")
        return HandlerResult.NO_ACTION


def _handle_mark_goal_done(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle mark_goal_done mode - mark a goal as completed."""
    goal_id = output.mark_goal_id
    if not goal_id:
        print("⚠️  mark_goal_done mode but no mark_goal_id provided")
        return HandlerResult.NO_ACTION
    
    try:
        result = db.update_goal_status(goal_id, "done")
        # GROUNDING_SPEC Part 1: the done-gate can refuse an ungrounded close.
        # Don't report success on a refusal — record why for the chronicle so
        # the next cycle sees it, and take no action.
        if result and result.get("blocked"):
            reason = result.get("reason", "no deliverable evidence")
            print(f"⛔ mark_goal_done refused for {goal_id}: {reason}")
            try:
                extra = ""
                if result.get("post_mortem_deliberation_id"):
                    extra = (
                        f" Post-mortem deliberation "
                        f"{result['post_mortem_deliberation_id']} is open on "
                        f"this goal's fate — advance it instead of retrying."
                    )
                db.save_message(
                    "system",
                    f"[DONE_GATE] Refused to mark goal {goal_id} done: {reason}. "
                    f"A destination needs a real deliverable (a done task, a built "
                    f"artifact) or a satisfied done_condition before it can close. "
                    f"If Jason put this work on hold, PAUSE the goal "
                    f"(pause_goal) — that is the honest flag-silencer; 'done' "
                    f"is not.{extra}",
                )
            except Exception:
                pass
            return HandlerResult.NO_ACTION
        goal = None
        try:
            goal = db.get_goal(goal_id)
        except Exception as e:
            print(f"⚠️  Could not load goal {goal_id} to name it: {e}")
        name = _named((goal or {}).get("description", ""))
        # The id is the fallback only when there is no description to use.
        msg = (f"✅ Goal done: {name}" if name
               else f"✅ Marked goal as done: {goal_id}")
        _send_system_notification(matrix, db, msg, event_notice=True)
        return HandlerResult.SENT_MESSAGE
    except Exception as e:
        print(f"⚠️  Failed to mark goal as done: {e}")
        return HandlerResult.NO_ACTION


def _handle_restart_system(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle restart_system mode - save restart request and notify Jason."""
    reason = output.restart_reason or "System restart requested"
    
    # Save [RESTART_REQUEST] prefixed message to DB — this internal signal
    # drives the actual restart; it is not a Jason-facing notification.
    restart_msg = f"[RESTART_REQUEST] {reason}"
    try:
        db.save_message("system", restart_msg)
    except Exception as e:
        print(f"⚠️  Failed to save restart request: {e}")

    # No Jason ping for restarts — he only wants to know if the system has gone
    # down entirely (the crash-shutdown alert), not routine restarts.
    return HandlerResult.NO_ACTION


def _root_of(db: MiniDatabase, task_id: str, max_hops: int = 100):
    """Walk parent_id up to the root task id (bounded; None on miss)."""
    seen = 0
    current = task_id
    while seen < max_hops:
        t = db.get_task(current)
        if t is None:
            return None
        parent = t.get("parent_id")
        if not parent:
            return current
        current = parent
        seen += 1
    return None


def _resolve_tasks(output, db: MiniDatabase, active_root):
    """Mark tasks failed_resolved — gated (GROUNDING_AUDIT F4).

    The old shape was an ungated bulk silencer: any task id, any project,
    no reason recorded, honored only in worker_prompt mode while the
    prompt advertised it on every mode (phantom actuator elsewhere).
    Now, honored on every mode via handle_brainstormer_output, and gated:

    - requires output.resolved_reason (Law 4 — the WHY lands in each
      task's result_summary, retire_task's [RETIRED] pattern);
    - scoped to strict descendants of the active root (resolving the
      root itself, another project's tasks, or with no active project is
      refused — retire_task.py is the audited tool for those);
    - terminal tasks (done / failed_resolved) refused — rewriting a
      done task's status is history falsification, not resolution;
    - one chronicle line per batch so the next cycle sees what actually
      happened, including refusals.
    """
    ids = list(output.resolved_task_ids or [])
    if not ids:
        return
    reason = (output.resolved_reason or "").strip()

    def _chronicle(text):
        print(f"⚠️  {text}" if "[RESOLVE_REFUSED]" in text else f"✅ {text}")
        try:
            db.save_message("system", text)
        except Exception:
            pass

    if not reason:
        _chronicle(
            f"[RESOLVE_REFUSED] resolved_task_ids ({', '.join(ids[:10])}) "
            f"ignored: no resolved_reason given. Resolution requires the "
            f"WHY — resend with resolved_reason (what superseded them or "
            f"what changed).")
        return
    if not active_root:
        _chronicle(
            f"[RESOLVE_REFUSED] resolved_task_ids ({', '.join(ids[:10])}) "
            f"ignored: no active project to scope them to. Use retire_task "
            f"for out-of-project cleanup.")
        return

    resolved, refused = [], []
    for task_id in ids:
        try:
            t = db.get_task(task_id)
            if t is None:
                refused.append(f"{task_id} (not found)")
                continue
            if t.get("status") in ("done", "failed_resolved"):
                refused.append(f"{task_id} (already terminal "
                               f"'{t.get('status')}')")
                continue
            if task_id == active_root["id"]:
                refused.append(f"{task_id} (is the active root — "
                               f"use project_complete/retire_task)")
                continue
            if _root_of(db, task_id) != active_root["id"]:
                refused.append(f"{task_id} (outside the active project)")
                continue
            db.update_task_status(task_id, "failed_resolved")
            db.update_task_result(
                task_id, result_summary=f"[RESOLVED] {reason}")
            resolved.append(task_id)
            print(f"✅ Resolved task: {task_id}")
        except Exception as e:
            refused.append(f"{task_id} ({type(e).__name__}: {e})")

    summary = (f"[RESOLVED] {len(resolved)} task(s) under "
               f"{active_root['id']}: {', '.join(resolved) or '—'} — "
               f"{reason}")
    if refused:
        summary += (f" | [RESOLVE_REFUSED] {len(refused)}: "
                    f"{'; '.join(refused)}")
    _chronicle(summary)


def execute_and_review(
    output: BrainstormerOutput,
    db: MiniDatabase,
    matrix,
    worker_runner,
    reviewer_runner,
    loader: PromptLoader,
    active_root: Optional[dict],
) -> HandlerResult:
    """
    Execute a worker task and review the results.
    Creates task, runs worker, runs reviewer, updates task status.
    """
    if not active_root:
        print("⚠️  Cannot execute worker: no active project")
        return HandlerResult.NO_ACTION

    # resolved_task_ids is handled centrally in handle_brainstormer_output
    # (GROUNDING_AUDIT F4) — every mode, one gated path, not here.

    # Fetch recent conversation context
    context_blob = ""
    try:
        recent_messages = db.get_recent_messages(limit=20)
        if recent_messages:
            formatted_messages = []
            for msg in recent_messages:
                sender = msg.get("sender", "unknown").capitalize()
                content = msg.get("content", "")
                formatted_messages.append(f"- {sender}: {content}")
            context_blob = "Conversation context: " + " ".join(formatted_messages)
    except Exception as e:
        print(f"⚠️  Failed to fetch recent messages: {e}")
        context_blob = ""  # Fallback to empty string

    # Safeguard: Check for empty/short context
    if len(context_blob) == 0:
        print("⚠️  Warning: context_blob is empty - no conversation context captured")
    elif len(context_blob) < 50:
        print(f"⚠️  Warning: context_blob is suspiciously short ({len(context_blob)} chars)")
    
    # Safeguard: Detect vague referents with limited context
    vague_referents = ['that', 'this', 'it', 'those', 'these']
    goal_lower = output.task_goal.lower()
    if any(ref in goal_lower for ref in vague_referents) and len(context_blob) < 200:
        print("⚠️  Warning: Goal contains vague referents (that/this/it/those/these) with limited context - may need more context")

    # Strategy change gate: Check if retry approach is substantively different
    if output.retry_of_task_id:
        try:
            retry_chain = db.get_retry_chain(output.retry_of_task_id)
            if retry_chain:
                previous_task = retry_chain[-1]
                previous_prompt = previous_task.get("worker_prompt", "") or ""
                current_prompt = output.worker_prompt or ""
                
                similarity = _compute_strategy_similarity(previous_prompt, current_prompt)
                
                if similarity > 0.85:
                    print(f"⚠️  STRATEGY GATE REJECTED: Retry prompt is {similarity:.1%} similar to failed attempt.")
                    print("⚠️  Worker prompt has not changed substantively from previous failed attempt.")
                    print("⚠️  Aborting retry to prevent wasted iteration.")
                    return HandlerResult.NO_ACTION
                elif similarity > 0.5:
                    print(f"⚠️  STRATEGY GATE WARNING: Retry prompt is {similarity:.1%} similar to failed attempt.")
                    print("⚠️  Consider if the new approach is sufficiently different.")
                else:
                    print(f"✓ Strategy change verified: {similarity:.1%} different from failed attempt.")
        except Exception as e:
            print(f"⚠️  Failed to check strategy similarity: {e}")
            # Continue with task creation on error (graceful degradation)
    else:
        retry_chain = None

    # Create the task
    try:
        task_id = make_id("task")
        db.create_task(
            task_id,
            parent_id=active_root["id"],
            goal=output.task_goal,
            context_blob=context_blob,
            domain=output.domain or "general",
            success_criteria=output.success_criteria,
            worker_prompt=output.worker_prompt,
            retry_of=output.retry_of_task_id,
            goal_id=active_root.get("goal_id"),
        )
    except Exception as e:
        print(f"⚠️  Failed to create task: {e}")
        return HandlerResult.NO_ACTION
    
    # Get previous verdict from retry_chain if available
    previous_verdict = None
    if retry_chain:
        previous_verdict = retry_chain[-1].get("reviewer_verdict")
    
    # Worker notes (worker_notes.py) — mirrors run_cognitive's
    # _execute_existing_task; both worker paths must carry both halves.
    from worker_notes import make_note_poster, render_notes
    notes_text = render_notes(
        db, goal_id=active_root.get("goal_id"),
        parent_task_id=active_root["id"], exclude_task_id=task_id)
    note_poster = make_note_poster(
        db, task_id=task_id, goal_id=active_root.get("goal_id"),
        parent_task_id=active_root["id"])

    # Assemble worker prompt
    worker_user_content = loader.assemble_worker_prompt(
        task_goal=output.task_goal,
        task_context=output.worker_prompt or "",
        success_criteria=output.success_criteria or "",
        previous_verdict=previous_verdict,
        worker_notes=notes_text,
    )

    # Run worker
    print(f"🤖 Running worker for task {task_id}...")
    try:
        worker_output, worker_trajectory = worker_runner.run_agentic(
            user_content=worker_user_content,
            response_format=WorkerAction,
            note_poster=note_poster,
        )
    except Exception as e:
        print(f"⚠️  Worker failed: {e}")
        db.update_task_status(task_id, "failed")
        try:
            _t = db.get_task(task_id) or {}
            _goal_id = _t.get('goal_id')
            _ts = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            _summary = f'{type(e).__name__}: {e}'[:500]
            db.append_failure_to_scratchpad(_goal_id, f'[FAILURE {_ts}] source=worker_exception task={task_id} :: {_summary}')
        except Exception as _cap_err:
            print(f'[failure-capture] skipped (worker_exception): {_cap_err}')
        return HandlerResult.NO_ACTION
    
    # Update task with worker results
    try:
        db.update_task_status(task_id, "done" if worker_output.action == "finish" else "failed")
        # Append the per-step reasoning trace to the trajectory log so
        # later analysis (consolidation, hygiene, debugging) can see WHY
        # each decision was made, not just WHAT happened. K2.6 reasoning
        # is verbose but high-signal; preserving it is part of the
        # 1a.5 reasoning-trace work.
        reasoning_blob = ""
        if getattr(worker_runner, "reasoning_history", None):
            reasoning_blob = (
                "\n\n========== REASONING TRACES (per step) ==========\n\n"
                + "\n--- step ---\n".join(
                    r for r in worker_runner.reasoning_history if r
                )
            )
        db.update_task_result(
            task_id,
            result_summary=worker_output.deliverables or "",
            trajectory_log=worker_trajectory + reasoning_blob,
        )
    except Exception as e:
        print(f"⚠️  Failed to update task after worker: {e}")

    if worker_output.action != "finish":
        try:
            _t = db.get_task(task_id) or {}
            _goal_id = _t.get('goal_id')
            _ts = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            _summary = (worker_output.deliverables or '')[:300] + ' [worker did not finish — likely step-limit exhaustion]'
            db.append_failure_to_scratchpad(_goal_id, f'[FAILURE {_ts}] source=worker_no_finish task={task_id} :: {_summary}')
        except Exception as _cap_err:
            print(f'[failure-capture] skipped (worker_no_finish): {_cap_err}')
    
    # Run reviewer if worker finished
    if worker_output.action == "finish":
        print(f"🔍 Running reviewer for task {task_id}...")
        reviewer_user_content = loader.assemble_reviewer_prompt(
            task_goal=output.task_goal,
            success_criteria=output.success_criteria or "",
            worker_deliverables=worker_output.deliverables or "",
        )
        # F2(a): mechanical existence check of every path the deliverables
        # name, injected up front so even a degraded toolless review sees it.
        reviewer_user_content += artifact_precheck(
            worker_output.deliverables or ""
        )

        try:
            # F2(b): tool-using review — read-only bash, pass gated on at
            # least one successful content probe (agents.run_review).
            reviewer_output, _ = reviewer_runner.run_review(
                user_content=reviewer_user_content,
            )

            if reviewer_output:
                try:
                    db.update_task_result(
                        task_id,
                        reviewer_verdict=reviewer_output.evaluation_details,
                    )
                    if not reviewer_output.passed:
                        db.update_task_status(task_id, "failed")
                        try:
                            _t = db.get_task(task_id) or {}
                            _goal_id = _t.get('goal_id')
                            _ts = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
                            _summary = (reviewer_output.evaluation_details or '')[:500]
                            db.append_failure_to_scratchpad(_goal_id, f'[FAILURE {_ts}] source=reviewer_rejected task={task_id} :: {_summary}')
                        except Exception as _cap_err:
                            print(f'[failure-capture] skipped (reviewer_rejected): {_cap_err}')
                except Exception as e:
                    print(f"⚠️  Failed to update reviewer verdict: {e}")
            else:
                # F6: no output is not a pass — mark the review absent.
                _stamp_review_failed(db, task_id,
                                     "reviewer returned no output")
        except Exception as e:
            # F6: a reviewer crash used to leave the task 'done' with a
            # NULL verdict, indistinguishable from a reviewed done.
            print(f"⚠️  Reviewer failed: {e}")
            _stamp_review_failed(db, task_id, f"{type(e).__name__}: {e}")

    return HandlerResult.CREATED_WORK
