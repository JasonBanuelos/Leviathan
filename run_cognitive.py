"""
Cognitive Pipeline Main Loop — v2.3.1 (Fast-Path Dispatcher Patch)

Design principle: the main loop NEVER crashes. Every external call (API, Matrix, DB)
is wrapped in try/except. Failures are logged and the loop continues.

Iteration sequence:
  ① Consolidate memory (small batch, every iteration)
  ② Walltime check (self-resubmit if near limit)
  ③ Poll Matrix (save new messages to DB)
  ④ Retrieve memories + build brainstormer context
  ⑤ Route: find active project, check messages, dispatch by priority
  ⑥ Handle brainstormer output (mode-first, unified handler)
  ⑦ Write results to chronicle
  ↻ Loop back to ①

Changes from v2.0:
  - Consolidation step at top of every iteration
  - Context built via ContextBuilder (replaces assemble_brainstormer_prompt)
  - Unified handler — no more duplicate dispatch in no-project branch
  - HandlerResult enum drives caller behavior
  - stuck_iterations tracking
  - just_sent_conversational_reply flag removed (HandlerResult replaces it)
  - seed_best_practices removed (migrated to memory_entries)
"""

import json
import re
import os
import subprocess
import sys
import time
import traceback
from typing import Optional

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

from db import MiniDatabase, make_id
from db import STALE_LEAF_MAX_AGE_D as _STALE_LEAF_MAX_AGE_D
from rate_limiter import get_rate_limiter
from prompt_loader import PromptLoader
from promotion import PromotionLedger, restart_watchdog, _role_for_target
from matrix_client import SimpleMatrixClient, MockMatrixClient
from context import ContextBuilder, ContextManifest, ContextTools
from consolidation import ConsolidationEngine
import locutus


def _capture_failure(db, goal_id, source, task_id, summary):
    """FAILURE_MEMORY_SPEC Part 1: append-only mechanical failure capture.
    Best-effort: NEVER raises. Appends one line to the goal's scratchpad."""
    try:
        if not goal_id:
            return
        ts = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        line = f'[FAILURE {ts}] source={source} task={task_id} :: {summary}'
        db.append_failure_to_scratchpad(goal_id, line)
    except Exception as e:
        print(f'[failure-capture] skipped: {e}')


# =====================================================================
# Configuration
# =====================================================================
# Default matches run_cognitive.sh / watchdog.sh ($SUBMIT_DIR/data/...).
# The old bare "cognitive_run.db" default made a foreground smoke from the
# checkout root silently create-and-boot a FRESH empty DB (2026-07-16
# deploy, caught at step 9) — the smoke validated nothing DB-side while
# looking healthy. Relative to CWD is still imperfect; set MINI_DB_PATH
# absolutely in .env for belt-and-braces.
DB_PATH = os.environ.get("MINI_DB_PATH", "data/cognitive_run.db")
PROMPTS_DIR = os.environ.get("MINI_PROMPTS_DIR", "prompts")
ENABLE_MATRIX = os.environ.get("MINI_ENABLE_MATRIX", "true").lower() == "true"
SLURM_WALLTIME = int(os.environ.get("MINI_SLURM_WALLTIME", "172800"))
SLURM_SCRIPT = os.environ.get("MINI_SLURM_SCRIPT", None)
IDLE_POLL_INTERVAL = 5
RESUBMIT_BUFFER = 1800
# P4 re-strategize damper: once a full re-strategize has run for a given
# failed/stuck-task set, don't run another for the SAME set within this
# window — give the slot to structural/deliberation lanes instead. Run
# 617798 burned most of its iterations re-litigating the same 2-3 stale
# May failures in full 40-step cycles every ~6 minutes.
RESTRATEGIZE_COOLDOWN_S = int(
    os.environ.get("LEVIATHAN_RESTRATEGIZE_COOLDOWN_S", "7200"))
# Stale-leaf gate (§54 candidate 1): one confirmation cycle per unchanged
# stale-leaf set per cooldown. Between reviews the gate simply refuses to
# dispatch the stale leaves — no flywheel, no execution. Long by design:
# these leaves are already ≥ STALE_LEAF_MAX_AGE_D days old.
STALE_LEAF_REVIEW_COOLDOWN_S = int(
    os.environ.get("LEVIATHAN_STALE_LEAF_REVIEW_COOLDOWN_S", "21600"))
# Don't start a brainstormer cycle unless this much walltime remains,
# otherwise the cycle dies mid-thought when Slurm kills the job. The fixed
# 105 min assumed "K2.6 brainstormer cycles can run 60-90 min", a premise
# whose per-call basis ENGINEERING_PRACTICE §10 falsified (2.0 s median per
# call). It is now measured from this system's own recent cycles
# (_cycle_walltime_buffer, §11 F6); 6300 remains the fallback until there
# are enough rows, and LEVIATHAN_CYCLE_WALLTIME_BUFFER_S=6300 restores it.
BRAINSTORMER_CYCLE_WALLTIME_BUFFER = 6300  # 105 min (1h 45m) — fallback
WALLTIME_BUFFER_SAMPLE = 200        # recent cycle_summary rows read
WALLTIME_BUFFER_MIN_ROWS = 20       # below this, use the fallback
WALLTIME_BUFFER_MARGIN = 1.25       # × the longest plausible cycle
WALLTIME_BUFFER_PAD_S = 300         # + 5 min for the resubmit itself
WALLTIME_BUFFER_CEILING_S = 4 * 3600


def _cycle_walltime_buffer(db) -> int:
    """Seconds of walltime a new brainstormer cycle needs before it starts.

    max(p99 of the last WALLTIME_BUFFER_SAMPLE cycles, the longest of the
    last 20) × margin + pad, clamped to [RESUBMIT_BUFFER, 4h]. The last-20
    term lets the buffer rise within a day when cycles get longer (a new
    model, bigger budgets) instead of waiting for the p99 to catch up.
    Keys on this system's measured cycle times, not on a model's reputation.
    Never raises: any failure returns the fixed fallback.
    """
    raw = os.environ.get("LEVIATHAN_CYCLE_WALLTIME_BUFFER_S")
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            print(f"⚠️  LEVIATHAN_CYCLE_WALLTIME_BUFFER_S={raw!r} is not an "
                  f"integer — measuring instead.")
    try:
        walls = db.recent_cycle_wall_seconds(WALLTIME_BUFFER_SAMPLE)
    except Exception as e:
        print(f"⚠️  walltime buffer: cycle history unreadable ({e}); "
              f"using {BRAINSTORMER_CYCLE_WALLTIME_BUFFER}s")
        return BRAINSTORMER_CYCLE_WALLTIME_BUFFER
    if len(walls) < WALLTIME_BUFFER_MIN_ROWS:
        return BRAINSTORMER_CYCLE_WALLTIME_BUFFER
    ordered = sorted(walls)
    p99 = ordered[max(0, -(-99 * len(ordered) // 100) - 1)]
    recent_max = max(walls[:20])
    longest = max(p99, recent_max)
    buffer_s = int(longest * WALLTIME_BUFFER_MARGIN + WALLTIME_BUFFER_PAD_S)
    return max(RESUBMIT_BUFFER, min(WALLTIME_BUFFER_CEILING_S, buffer_s))
MAX_CONSECUTIVE_ERRORS = 10

# Structural-cycle prioritization (briefing §16.6: structural >
# worker_dispatch). Structural (DAG-cleanup) cycles outrank ordinary
# task servicing when structural debt exists, but are budgeted so task
# work is not starved: at most STRUCTURAL_MAX_PER_WINDOW dispatches per
# STRUCTURAL_WINDOW_ITERS main-loop iterations. BOOT_STRUCTURAL_MAX_CYCLES
# bounds the one-time pre-loop drain (recursive decomposition can keep
# minting 'needed' children, so "drain until empty" is unsafe).
STRUCTURAL_MAX_PER_WINDOW = int(os.environ.get("LEVIATHAN_STRUCTURAL_MAX_PER_WINDOW", "3"))
STRUCTURAL_WINDOW_ITERS = int(os.environ.get("LEVIATHAN_STRUCTURAL_WINDOW_ITERS", "10"))
BOOT_STRUCTURAL_MAX_CYCLES = int(os.environ.get("LEVIATHAN_BOOT_STRUCTURAL_MAX_CYCLES", "8"))
# §55 "drift-flag structural flywheel" damper: one flag-driven structural
# inspection per goal per cooldown while its flag set is unchanged. Chronic
# flags (a stalled meta-root, a never-decomposed orphan the brainstormer
# declines to act on) otherwise dispatch a no-op structural cycle EVERY
# idle iteration — 617798 burned ~100 calls/hr this way, and 618459
# livelocked on it once the reactivation caps froze all three projects.
# The window bounds the attention tax to ~1 look/goal/hr; any change in
# the goal's flag set re-dispatches immediately.
STRUCTURAL_FLAG_COOLDOWN_S = int(
    os.environ.get("LEVIATHAN_STRUCTURAL_FLAG_COOLDOWN_S", "3600"))

# Set in main(); referenced by walltime helpers in cycle helpers.
_PROCESS_START_TIME: Optional[float] = None

# Set in main() once the Matrix client exists; the entry point's finally
# closes it on ANY exit (Ctrl-C, consecutive-errors sys.exit, walltime),
# so nio's aiohttp session/connector don't warn at interpreter teardown.
_MATRIX_FOR_SHUTDOWN = None

# Set at the top of each brainstormer cycle; lets get_current_time report how
# long the *current* cycle has been deliberating (the static Work-timing anchor
# is ~0 at build, so the live read is the staleness fix — spec §4 Layer 3).
_CYCLE_START_TIME: Optional[float] = None


def _walltime_remaining() -> Optional[float]:
    """Seconds remaining in this Slurm allocation, or None if start
    time isn't initialized yet."""
    if _PROCESS_START_TIME is None:
        return None
    return SLURM_WALLTIME - (time.time() - _PROCESS_START_TIME)


def _cycle_elapsed() -> Optional[float]:
    """Seconds since the current brainstormer cycle began, or None if unset."""
    if _CYCLE_START_TIME is None:
        return None
    return time.time() - _CYCLE_START_TIME

# =====================================================================
# Helpers
# =====================================================================

def classify_and_route(
    unread_messages,
    root_task,
    db, matrix, loader,
    worker_runner, reviewer_runner,
    context_builder, brainstormer
):
    """
    Fast-path dispatcher: lightweight classification before full brainstormer.
    
    Returns HandlerResult or None if full brainstormer needed.
    """
    from agents import HandlerResult, BrainstormerOutput, get_model_name
    from handler import handle_brainstormer_output

    if not unread_messages:
        return None

    # GROUNDING_AUDIT F9: the whole unread batch drives the fast path, not
    # just the tail message. get_unread_messages already flipped read=1 at
    # fetch, so anything not carried into the classification and the task
    # is silently dropped — the F3 residue: a two-message batch where the
    # first message holds the requirements and the second says "go ahead"
    # used to classify and act on "go ahead" alone.
    contents = [(m.get("content") or "").strip() for m in unread_messages]
    contents = [c for c in contents if c]
    if not contents:
        return None
    batch_text = "\n\n".join(contents)

    # Lightweight classification prompt (temperature 0.1 for consistency).
    # Tail-truncated for the classifier only — the newest content decides
    # actionability; the task itself gets the full batch below.
    classification_prompt = f"""Classify this message batch from Jason. Respond with ONLY ONE word:
- CASUAL: casual conversation, greetings, acknowledgments, questions about your status
- CLEAR_TASK: specific actionable task with clear requirements
- COMPLEX: multi-step project requiring decomposition
- AMBIGUOUS: unclear, needs strategic analysis

Messages ({len(contents)} unread, oldest first):
\"{batch_text[-1500:]}\"

Classification:"""

    try:
        # One-word routing decision: runs on the classifier role's model —
        # the model family's "light" tier, so there is minimal reasoning
        # pass and the fast-path is actually fast (agents._ROLE_TIERS;
        # override via MINI_VT_MODEL_CLASSIFIER).
        # request_slot paces the call and holds an in-flight slot like every
        # other LLM call — this site previously bypassed the limiter.
        _classifier_model = get_model_name("classifier")
        with get_rate_limiter().request_slot(label="classifier",
                                             model=_classifier_model):
            response = brainstormer.client.chat.completions.create(
                model=_classifier_model,
                messages=[
                    {"role": "system", "content": "You are a message classifier. Respond with exactly one word."},
                    {"role": "user", "content": classification_prompt},
                ],
                temperature=0.1,
                max_tokens=10,
            )
        content = response.choices[0].message.content
        if content is None:
            return None
        classification = content.strip().upper()
    except Exception as e:
        print(f"⚠️  Classification failed: {e}")
        return None  # Fall back to full brainstormer
    
    print(f"🔍 Fast-path classification: {classification}")
    
    # Route based on classification
    if "CASUAL" in classification:
        # GROUNDING_AUDIT F3: this branch used to swallow the batch — mark
        # everything read, return NO_ACTION, no reply, nothing reaches the
        # mind (Law 3: the sensor silenced with the goal unachieved; the
        # §57 daily channel severed at the front door; a short needs_human
        # approval eaten). CASUAL now ROUTES: fall through to the full
        # brainstormer, which sees the batch under "New messages from
        # Jason" and owes idle_ack a conversational_reply. The fast-path
        # keeps its win on CLEAR_TASK/COMPLEX; a greeting costs one full
        # cycle, which is the price of never going silent on Jason.
        return None
    
    elif "CLEAR_TASK" in classification and root_task:
        # Create a worker_prompt task directly. F9: the FULL batch goes
        # into the goal — the goal is the requirement record every later
        # reader (reviewer, done-gate baseline, post-mortem) consults;
        # latest_msg[:200] left the actual requirements behind.
        task_goal = batch_text
        task_id = make_id("task")

        # Build simple worker prompt
        worker_prompt_text = f"""Task from Jason ({len(contents)} message(s), oldest first):
{batch_text}

Execute this task directly. Use available tools as needed.
If you need clarification, use matrix_send to ask Jason."""

        try:
            db.create_task(
                task_id,
                goal=task_goal,
                parent_id=root_task["id"],
                domain="general",
                worker_prompt=worker_prompt_text,
                # F9: the old default ("...or Jason confirms satisfaction")
                # was unfalsifiable — F2's reviewer graded against mush.
                # The template can't know the task's specific observable,
                # so it demands the worker name one, which the artifact
                # pre-check and reviewer can then verify.
                success_criteria=(
                    "Complete Jason's request AND name at least one "
                    "verifiable observable in the deliverables: a "
                    "created/modified file path, a command with its "
                    "output, or a message actually sent. A completion "
                    "claim naming no checkable observable does not meet "
                    "these criteria."
                ),
            )
            db.update_task_status(task_id, "pending")

            # No mark-read here: get_unread_messages() already flipped
            # read=1 at fetch. (The loop this replaces called
            # db.mark_message_read, a method that has never existed — the
            # AttributeError vanished into a bare except.)
            print(f"✅ Fast-path created task: {task_goal[:60]}")
            return HandlerResult.CREATED_WORK
        except Exception as e:
            print(f"⚠️  Fast-path task creation failed: {e}")
            return None
    
    elif "COMPLEX" in classification and root_task:
        # Create a decomposition task. F9: full batch into the goal here
        # too — the decomposer plans from the goal text, and a 200-char
        # truncation planned from a fragment of the requirements.
        task_goal = batch_text
        task_id = make_id("task")
        
        try:
            db.create_task(
                task_id,
                goal=task_goal,
                parent_id=root_task["id"],
                domain="general",
                context_blob="This task requires decomposition into sub-tasks."
            )
            db.update_task_status(task_id, "pending")

            # No mark-read here either — see the CLEAR_TASK note above.
            print(f"✅ Fast-path created decomposition task: {task_goal[:60]}")
            return HandlerResult.CREATED_WORK
        except Exception as e:
            print(f"⚠️  Fast-path decomposition failed: {e}")
            return None
    
    # AMBIGUOUS or any other case - fall back to full brainstormer
    return None


def _reset_awaiting_human(db, active_root, unread) -> bool:
    """Flip an awaiting_human root back to 'active' when Jason writes, and
    return whether it WAS awaiting_human.

    The reset is right — Jason answering unblocks the project — but it
    destroys the only record that the system had asked him something, and
    it mutates ``active_root`` in place. Locutus's F3 floor ("a message to
    an awaiting_human project is the answer to the system's question, even
    a bare 'yes', and never gets routed to chat") read that status AFTER
    this reset and so never fired in production; its unit test passed
    because it built the pre-reset state by hand. Returning the flag from
    the one place that knows it is what makes the floor reachable.
    test_locutus_inbound.py asserts the loop binds this return value before
    the inbound call and passes it through.
    """
    was = bool(active_root and unread
               and active_root.get("status") == "awaiting_human")
    if was:
        try:
            db.update_task_status(active_root["id"], "active")
            active_root["status"] = "active"
            print("🔄 Reset awaiting_human → active (new message)")
        except Exception as e:
            print(f"⚠️  DB error resetting status: {e}")
    return was


def safe_matrix_send(matrix, text: str):
    try:
        matrix.send_message(text)
    except Exception as e:
        print(f"⚠️  Matrix send failed: {type(e).__name__}: {e}")


def _self_change_notice(boot_report: dict) -> Optional[str]:
    """The boot message for self-changes a restart confirmed live, or None.

    Names each change by the file it touched and why, not by its ledger
    id. It used to read "…confirmed in effect after restart: chg_e57aeba0".
    """
    changes = boot_report.get("in_effect_changes") or []
    if not changes:
        return None
    parts = []
    for c in changes:
        part = c.get("target_path") or c.get("id") or "?"
        reason = " ".join((c.get("reason") or "").split())
        if reason:
            if len(reason) > 100:
                reason = reason[:100].rsplit(" ", 1)[0] + "…"
            part += f" ({reason})"
        parts.append(part)
    return ("📋 Restarted with my own code changes now live: "
            + "; ".join(parts))

def format_project_state(tasks: list[dict]) -> str:
    if not tasks:
        return "(no tasks yet)"
    lines = []
    for t in tasks:
        emoji = {"pending": "⏳", "active": "🔧", "done": "✅",
                 "failed": "❌", "stuck": "🚧", "awaiting_human": "⏸️",
                 "failed_resolved": "🔄", "paused": "💤"}.get(t["status"], "❓")
        line = f"{emoji} [{t['status']}] {t['id']}: {t['goal']}"
        if t.get("retry_of"):
            line += f" (retry of {t['retry_of']}, attempt {t.get('attempt', '?')})"
        if t.get("reviewer_verdict"):
            line += f"\n   Verdict: {t['reviewer_verdict'][:200]}"
        if t.get("stuck_iterations") and t["stuck_iterations"] > 0:
            line += f"\n   stuck_iterations: {t['stuck_iterations']}"
        if t.get("reactivated_at") and t.get("parent_id") is None:
            line += f"\n   🔁 Reactivated at: {t['reactivated_at']}"
        lines.append(line)
    return "\n".join(lines)


def worker_action_outcome(action: str) -> tuple[str, str]:
    """Map a worker's terminal action to (task status, failure_kind).

    WorkerAction allows 'finish' and 'stuck' (agents.py:841). Both used to
    land in the same else-branch here, so every stuck worker was written as
    'failed' with failure_kind='worker_no_finish' — and tasks.status 'stuck'
    had no writer anywhere in the tree, which is why that state could never
    occur despite being in db.py's CHECK, rendered with its own icon, and
    read by run_cognitive.py:1164 (docs/audit/STATE_TRANSITION_AUDIT §5b,
    proposal #45).

    A worker that declares itself stuck is telling us something a worker
    that merely ran out of steps is not, and the distinction was being
    discarded at the point it arrived.

    Kept module-level and pure so it can be tested without a worker runner;
    see test_worker_stuck_status.py. Note that 'stuck' counts as a failed
    task for goals.detect_goal_failures rule (a) — the two must agree or
    marking a task stuck would quietly remove it from goal-failure
    detection.
    """
    if action == "finish":
        return "done", ""
    if action == "stuck":
        return "stuck", "worker_stuck"
    return "failed", "worker_no_finish"


def _execute_existing_task(task, db, matrix, loader, worker_runner, reviewer_runner):
    """
    Execute an existing leaf task directly (P2 priority path).
    
    Unlike execute_and_review in handler.py (which creates a new task from
    BrainstormerOutput), this runs a task that already exists in the DB with
    its goal, worker_prompt, and success_criteria pre-populated.
    """
    from agents import WorkerAction
    from handler import safe_matrix_send

    task_id = task["id"]

    # Mark as active
    try:
        db.update_task_status(task_id, "active")
    except Exception as e:
        print(f"⚠️  Failed to mark task active: {e}")

    # Get previous verdict if this is a retry
    previous_verdict = None
    if task.get("retry_of"):
        try:
            retry_chain = db.get_retry_chain(task["retry_of"])
            if retry_chain:
                previous_verdict = retry_chain[-1].get("reviewer_verdict")
        except Exception:
            pass

    # Worker notes (worker_notes.py): read the scope's notes into the
    # prompt, and hand the run a poster scoped to this task. Mirrored in
    # handler.execute_and_review — both worker paths must carry both, or
    # the channel is registered but unreachable from one of them.
    from worker_notes import make_note_poster, render_notes
    notes_text = render_notes(
        db, goal_id=task.get("goal_id"), parent_task_id=task.get("parent_id"),
        exclude_task_id=task_id)
    note_poster = make_note_poster(
        db, task_id=task_id, goal_id=task.get("goal_id"),
        parent_task_id=task.get("parent_id"))

    # Assemble worker prompt
    worker_user_content = loader.assemble_worker_prompt(
        task_goal=task.get("goal", ""),
        task_context=task.get("worker_prompt", "") or task.get("context_blob", ""),
        success_criteria=task.get("success_criteria", ""),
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
            db.record_failure(
                task_id=task_id,
                goal_id=task.get("goal_id"),
                failure_kind='worker_exception',
                task_goal=task.get("goal", ""),
                worker_prompt_excerpt=worker_user_content,
                verdict_excerpt=f"{type(e).__name__}: {e}",
            )
        except Exception as capture_err:
            print(f"⚠️ failure capture failed: {capture_err}")
        return

    # Update task status based on worker result
    try:
        _status, _kind = worker_action_outcome(worker_output.action)
        db.update_task_status(task_id, _status)
        if _status != "done":
            try:
                _traj_len = len(worker_trajectory) if isinstance(worker_trajectory, list) else "unknown"
                # The note only guesses at step-limit exhaustion for a worker
                # that simply stopped. A worker that said 'stuck' told us why
                # itself, and overwriting that with a guess was the old
                # behaviour's second cost.
                _note = (
                    f"\n[worker declared itself stuck; trajectory steps: {_traj_len}]"
                    if _status == "stuck" else
                    f"\n[worker did not finish — likely step-limit exhaustion; trajectory steps: {_traj_len}]"
                )
                db.record_failure(
                    task_id=task_id,
                    goal_id=task.get("goal_id"),
                    failure_kind=_kind,
                    task_goal=task.get("goal", ""),
                    worker_prompt_excerpt=worker_user_content,
                    verdict_excerpt=(
                        (getattr(worker_output, 'deliverables', '') or '') + _note
                    ),
                )
            except Exception as capture_err:
                print(f"⚠️ failure capture failed: {capture_err}")
        db.update_task_result(
            task_id,
            result_summary=getattr(worker_output, "deliverables", "") or "",
            trajectory_log=worker_trajectory,
        )
    except Exception as e:
        print(f"⚠️  Failed to update task after worker: {e}")

    # Run reviewer if worker finished
    if worker_output.action == "finish":
        from handler import artifact_precheck, _stamp_review_failed

        print(f"🔍 Running reviewer for task {task_id}...")
        reviewer_user_content = loader.assemble_reviewer_prompt(
            task_goal=task.get("goal", ""),
            success_criteria=task.get("success_criteria", ""),
            worker_deliverables=getattr(worker_output, "deliverables", "") or "",
        )
        # F2(a): mechanical existence check of every path the deliverables
        # name (same as handler.py's execute_and_review site).
        reviewer_user_content += artifact_precheck(
            getattr(worker_output, "deliverables", "") or ""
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
                            db.record_failure(
                                task_id=task_id,
                                failure_kind='reviewer_rejected',
                                task_goal=task.get("goal", ""),
                                verdict_excerpt=reviewer_output.evaluation_details,
                            )
                        except Exception as e:
                            print(f"⚠️ failure capture failed: {e}")
                        try:
                            _capture_failure(
                                db,
                                task.get('goal_id'),
                                'reviewer_rejected',
                                task_id,
                                (reviewer_output.evaluation_details or '')[:200],
                            )
                        except Exception as e:
                            print(f"⚠️ scratchpad failure capture failed: {e}")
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


# =====================================================================
# Main Loop
# =====================================================================

def main():
    global _PROCESS_START_TIME, _MATRIX_FOR_SHUTDOWN
    start_time = time.time()
    _PROCESS_START_TIME = start_time
    print("🚀 Cognitive Pipeline v2.3 starting up...")

    # --- Initialize core components ---
    db = MiniDatabase(DB_PATH)
    loader = PromptLoader(PROMPTS_DIR)
    loader.db = db

    # --- Matrix ---
    if ENABLE_MATRIX:
        print("📱 Connecting to Matrix...")
        try:
            matrix = SimpleMatrixClient()
            matrix.login()
            print("✅ Matrix connected.")
        except Exception as e:
            print(f"⚠️  Matrix connection failed: {e}")
            matrix = MockMatrixClient()
    else:
        matrix = MockMatrixClient()
    _MATRIX_FOR_SHUTDOWN = matrix

    # --- Crash recovery ---
    db.reset_stale_active_tasks()

    # --- Git-log boot ingest (OPEN_ITEMS #24.3) ---
    # Design decisions land as commits (Jason+Claude sessions), which the
    # consolidator never sees. Ingest commits since the last-seen sha into
    # memories so "why is this the way it is?" is recall-answerable at the
    # point of edit. Best-effort: a boot step must never take the pipeline
    # down, so ingest_new_commits swallows its own errors.
    try:
        import git_ingest
        git_ingest.ingest_new_commits(db)
    except Exception as e:
        print(f"⚠️  git-log boot ingest error (non-fatal): "
              f"{type(e).__name__}: {e}")

    # --- Initialize agents ---
    try:
        from agents import AgentRunner, BrainstormerOutput, HandlerResult
        from agents import context_budget_tokens, prompt_soft_cap_tokens
        from handler import handle_brainstormer_output, execute_and_review, safe_matrix_send as _
        from env_adapter import MiniSWEEnvAdapter, ReadOnlyEnvAdapter
        from minisweagent.environments.local import LocalEnvironment

        raw_env = LocalEnvironment()
        env_adapter = MiniSWEEnvAdapter(raw_env)
        readonly_adapter = ReadOnlyEnvAdapter(env_adapter)

        # Per-step heartbeat hook: the watchdog's staleness threshold fires
        # during single long API calls or full brainstormer cycles (60-90 min
        # under K2.6, far past the iteration-top heartbeat at line 448).
        # Writing a heartbeat at the start of every agent step keeps the
        # watchdog honest. The bumped WATCHDOG_HEARTBEAT_TIMEOUT (900s) is
        # the belt; this is the suspenders.
        #
        # §30 design decision accepts a 30-75 min parent-heartbeat gap
        # during scout fanout, relying on scouts beating into the SAME
        # cognitive_pipeline row to keep the watchdog satisfied. The
        # `_scout_heartbeat_seen` flag logs a one-time confirmation on
        # first-boot the very first time a scout role beats, so the
        # design's empirical premise is visibly verified in the logs
        # rather than assumed.
        _scout_heartbeat_seen = {"done": False}

        def _agent_heartbeat(role: str, step: int) -> None:
            try:
                db.write_heartbeat(
                    "cognitive_pipeline",
                    metadata={"agent": role, "agent_step": step},
                )
                if role == "knowledge_scout" and not _scout_heartbeat_seen["done"]:
                    _scout_heartbeat_seen["done"] = True
                    print(
                        f"✅ Scout heartbeat verified: role={role} step={step} "
                        f"wrote to cognitive_pipeline row (watchdog-readable). "
                        f"§30 parent-gap-during-fanout design confirmed empirically."
                    )
            except Exception as e:
                print(f"⚠️  Agent heartbeat error (non-fatal): {e}")

        brainstormer = AgentRunner(
            role="brainstormer", prompt_loader=loader,
            tools={
                "bash_readonly": readonly_adapter.execute,
                "database_query": _make_db_query_tool(db),
                "matrix_send": lambda msg: _matrix_send_tool(matrix, db, msg),
                "search_jason_messages": _make_search_jason_tool(db),
                "read_jason_message": _make_read_jason_tool(db),
                "set_jason_timezone": _make_set_timezone_tool(db),
                "get_current_time": _make_get_current_time_tool(db),
                "set_availability": locutus.make_set_availability_tool(db, matrix),  # (state, until=None)
                # Living-draft read/rewrite (OPEN_ITEMS #17): the held draft
                # is editable, not append-only — refine a report before it
                # goes out. Rewrites pass the salience altitude gate.
                **locutus.make_draft_tools(db),
            },
            stream=True,
            heartbeat_callback=_agent_heartbeat,
        )
        # Knowledge-scout dispatch (Stage 1 sub-stage 1e). Installed after
        # construction so the factory can pass the brainstormer's client
        # through to each scout (shared client = thread-safe httpx, one
        # connection pool for the fanout; each scout resolves its own role
        # model). Available in both task-planning and structural cycles —
        # the addendum and base prompt both reference spawn_scouts in their
        # tool manifests.
        brainstormer.tools["spawn_scouts"] = _make_spawn_scouts_tool(
            loader=loader,
            readonly_adapter=readonly_adapter,
            db=db,
            parent_brainstormer=brainstormer,
            heartbeat_callback=_agent_heartbeat,
        )
        # Extended-deliberation tools (DELIBERATION_SPEC Part 2). Installed
        # after construction so the closures can read the brainstormer's
        # current_cycle_id for journal provenance (same pattern as
        # spawn_scouts). Available in every cycle — continuing an active
        # deliberation is a valid use of an idle/assessment cycle.
        for _name, _tool in _make_deliberation_tools(
            db=db, brainstormer=brainstormer, matrix=matrix,
        ).items():
            brainstormer.tools[_name] = _tool
        # Promote-and-confirm self-modification tools (PROMOTE_CONFIRM_MVP_SPEC).
        # Available in every cycle (self-mod isn't structural-only). The ledger
        # is the ephemeral coordination sidecar; the watchdog + git are the
        # durable promote path.
        promotion_ledger = PromotionLedger(
            repo_root=os.path.dirname(os.path.abspath(__file__))
        )
        # Phase-2 confirm-on-boot: evaluate promoted code changes against the
        # live on-disk hashes captured at process start. Must run BEFORE the
        # ContextBuilder is constructed so _ledger_loaded_hash can serve code
        # targets from the boot snapshot.
        try:
            boot_report = promotion_ledger.confirm_on_boot()
            print(
                f"📋 Self-change ledger: "
                f"{len(boot_report['in_effect_confirmed'])} code change(s) confirmed in effect, "
                f"{len(boot_report['rejected'])} orphaned staged record(s) rejected"
            )
            _boot_msg = _self_change_notice(boot_report)
            if _boot_msg:
                safe_matrix_send(matrix, _boot_msg)
                db.save_message("system", _boot_msg)
        except Exception as _boot_err:
            print(f"⚠️  Self-change ledger confirm_on_boot failed (boot continues): {_boot_err}")
        for _name, _tool in _make_promotion_tools(
            ledger=promotion_ledger, loader=loader, db=db, matrix=matrix,
            brainstormer=brainstormer,
        ).items():
            brainstormer.tools[_name] = _tool
        worker_runner = AgentRunner(
            role="worker", prompt_loader=loader,
            tools={"bash": env_adapter.execute},
            stream=True,
            heartbeat_callback=_agent_heartbeat,
        )
        # F2 shape (b): the reviewer gets the same read-only bash the
        # brainstormer/scouts use, so run_review can demand a content
        # probe before any pass. Without this tool run_review degrades
        # (loudly) to the toolless single-turn review.
        reviewer_runner = AgentRunner(
            role="reviewer", prompt_loader=loader,
            tools={"bash_readonly": readonly_adapter.execute},
            stream=True,
            heartbeat_callback=_agent_heartbeat,
        )
        # Consolidation runs single-turn under its OWN role so it gets the
        # consolidator system prompt + ConsolidationResponse-shaped output.
        # Previously this reused the brainstormer runner, which meant every
        # consolidation call ran under the brainstormer system prompt and
        # toolset — the model emitted brainstormer-style {"action": ...}
        # JSON that failed ConsolidationResponse validation ("entries
        # Field required") on every batch. Mirrors reviewer_runner (no
        # tools; single-turn).
        consolidator_runner = AgentRunner(
            role="consolidator", prompt_loader=loader,
            stream=True,
            heartbeat_callback=_agent_heartbeat,
        )

        # Consolidation engine
        consolidator = ConsolidationEngine(
            db=db, prompt_loader=loader, agent_runner=consolidator_runner,
        )

        # Context builder — surfaces pending self-changes each cycle via the
        # promotion ledger (PROMOTE_CONFIRM_MVP_SPEC §5.6). The loaded-hash
        # resolver lets list_open() compute live in_effect state for prompts.
        def _ledger_loaded_hash(target_path: str):
            role = _role_for_target(target_path)
            if role is not None:
                return loader.get_loaded_hash(role)
            return promotion_ledger.boot_snapshot_hash(target_path)

        # Budgets derived from the brainstormer's served window, not the old
        # 8K / 80K constants (ENGINEERING_PRACTICE §11 F4/F5). Printed so a
        # boot log shows what this run plans against.
        _bs_budget = context_budget_tokens(brainstormer.model)
        _bs_soft_cap = prompt_soft_cap_tokens(brainstormer.model)
        print(f"📐 Context sizing: model={brainstormer.model} "
              f"soft_cap={_bs_soft_cap} manifest_budget={_bs_budget} "
              f"(LEVIATHAN_CONTEXT_SIZING="
              f"{os.environ.get('LEVIATHAN_CONTEXT_SIZING', 'window')})")
        context_builder = ContextBuilder(
            db=db,
            token_budget=_bs_budget,
            soft_cap_tokens=_bs_soft_cap,
            promotion_provider=lambda: promotion_ledger.list_open(
                loaded_hash_fn=_ledger_loaded_hash
            ),
        )

        agents_available = True
        print("🤖 Agent runners initialized.")
    except ImportError as e:
        print(f"⚠️  Agent dependencies not available: {e}")
        traceback.print_exc()
        agents_available = False
        consolidator = None
        context_builder = None

    # --- Startup notification ---
    safe_matrix_send(matrix, "🚀 Cognitive pipeline v2.3 is online.")
    db.save_message("system", "🚀 Cognitive pipeline v2.3 is online.")

    # --- Boot-time structural drain ---
    # Clean up DAG debt before grinding on task work, so the system's
    # first act is to improve its own goal structure (§7 construction-
    # quality slice). Bounded; bails if Jason messages.
    if agents_available and context_builder is not None:
        try:
            _boot_structural_drain(
                db=db, brainstormer=brainstormer,
                context_builder=context_builder,
                loader=loader, matrix=matrix,
                worker_runner=worker_runner,
                reviewer_runner=reviewer_runner,
                max_cycles=BOOT_STRUCTURAL_MAX_CYCLES,
            )
        except Exception as e:
            print(f"⚠️  Boot structural drain error (non-fatal): {type(e).__name__}: {e}")

    iteration = 0
    consecutive_errors = 0
    # True when the PREVIOUS iteration raised. Drives the top-of-loop reset
    # below; see the comment there for why the reset cannot live at the
    # bottom of the try block.
    last_iteration_failed = False
    # Per-window structural-cycle budget so in-loop structural prioritization
    # (PRIORITY 1.5 below) can outrank task work without starving it.
    structural_budget = {"window_start": 0, "count": 0}
    # Initialized before the loop so the top-of-iteration heartbeat block
    # can read it on iteration 1 — active_root isn't assigned until later
    # in the loop body, and reading it unbound raised the "cannot access
    # local variable 'active_root'" heartbeat error seen at 2026-05-28
    # startup. None is the correct pre-loop value (no project claimed yet).
    active_root = None

    while True:
        # Clear the consecutive-error counter here, at the TOP, rather than
        # at the bottom of the try block. The loop body has 17 `continue`
        # statements (idle, structural, deliberation and message lanes all
        # exit that way), and every one of them skips the bottom of the try
        # — so a reset placed there is only reachable on the P4 path. That
        # made `consecutive_errors` a ratchet instead of a consecutive
        # count: healthy non-P4 iterations never cleared it, and occasional
        # transient API faults accumulated until the MAX_CONSECUTIVE_ERRORS
        # shutdown fired on a system that was not actually failing.
        # Observed live on job 719112 (2026-08-21): iteration 2 succeeded
        # between two stream faults and the counter still went 1 → 2.
        # Keying off the previous iteration's outcome restores the intended
        # semantics without touching all 17 exit points.
        if not last_iteration_failed:
            consecutive_errors = 0
        last_iteration_failed = False
        try:
            iteration += 1

            # Bump the persistent cumulative iteration counter; this is
            # what the consolidator reads for drift-flag detection
            # (§1g item 5). Local `iteration` is process-local and resets
            # on restart, useful for cycle_id synthesis; the persistent
            # counter is what enforces the N/M-cycle thresholds across
            # restarts.
            try:
                db.increment_main_loop_iteration()
            except Exception as e:
                print(f"⚠️  increment_main_loop_iteration error (non-fatal): {e}")

            # =============================================================
            # HEARTBEAT: Signal watchdog that pipeline is alive
            # =============================================================
            try:
                current_task = None
                if active_root:
                    current_task = active_root.get("id")
                db.write_heartbeat("cognitive_pipeline", task_id=current_task, metadata={"iteration": iteration})
            except Exception as e:
                print(f"⚠️  Heartbeat error (non-fatal): {e}")

            # =============================================================
            # 1d RATE SNAPSHOT — once-per-iteration pulse of the global
            # request-rate state so steady-state burst behaviour is readable
            # in the log (§38.5 "measure the distribution before building
            # against it"). The per-call [RateLimit] lines show *when* we
            # throttle; this shows how close we run to the ceiling even when
            # we don't.
            # =============================================================
            try:
                _rl = get_rate_limiter().snapshot()
                print(
                    f"      [RateLimit] iter={iteration} "
                    f"last_min={_rl['last_min']}/{_rl['effective_burst']} "
                    f"last_hour={_rl['last_hour']}/{_rl['hourly_limit']} "
                    f"paced_total={_rl['total_wait_s']}s"
                )
            except Exception as e:
                print(f"⚠️  RateLimit snapshot error (non-fatal): {e}")

            # =============================================================
            # HOT-RELOAD PROMPTS — refresh-every-cycle (PROMOTE_CONFIRM_MVP §5.1)
            # Clears the loader's cache + hashes so each agent's
            # refresh_prompt() re-reads the live YAML from disk this cycle. A
            # promoted prompt change therefore takes effect next cycle with no
            # restart. Cheap: clears dicts; the 4 small YAMLs re-read lazily.
            # =============================================================
            try:
                loader.reload()
            except Exception as e:
                print(f"⚠️  Prompt reload error (non-fatal): {e}")

            # =============================================================
            # ① CONSOLIDATE MEMORY
            # =============================================================
            if consolidator:
                try:
                    consolidator.run_consolidation_pass()
                except Exception as e:
                    print(f"⚠️  Consolidation error (non-fatal): {e}")

            # =============================================================
            # ①a STRUCTURAL-CLAIM RECOVERY SWEEP
            # =============================================================
            # Cheap on the no-stale-claims path; recovers any decomposition
            # claim whose heartbeat aged past the timeout (e.g. a cycle that
            # crashed without releasing). §19 item 2 piece 3.
            try:
                db.reset_stale_decompositions()
            except Exception as e:
                print(f"⚠️  reset_stale_decompositions error (non-fatal): {e}")

            # =============================================================
            # ② WALLTIME CHECK
            # =============================================================
            elapsed = time.time() - start_time
            remaining = SLURM_WALLTIME - elapsed
            if remaining < RESUBMIT_BUFFER:
                _handle_walltime(matrix, db, remaining)
                break

            # =============================================================
            # ①b RESTART CHECK
            # =============================================================
            restart_reason = _check_restart_request(db)
            if restart_reason:
                # On a successful relaunch _handle_restart replaces the process
                # (sys.exit). It only returns when the relaunch failed — in that
                # case do NOT break, so the pipeline keeps working rather than
                # exiting cleanly into a silent outage (briefing §45).
                if _handle_restart(matrix, db, restart_reason):
                    break

            # =============================================================
            # ③ POLL MATRIX
            # =============================================================
            try:
                new_msgs = matrix.get_new_messages(timeout_ms=1000)
                for msg in new_msgs:
                    print(f"💬 Jason: {msg['content']}")
                    db.save_message("jason", msg["content"])
            except Exception as e:
                print(f"⚠️  Matrix poll failed: {type(e).__name__}: {e}")
                new_msgs = []

            # Locutus: flush any held draft (LOCUTUS_SPEC Phase 1). A new message
            # from Jason means he's available now → force-commit. Otherwise commit
            # only if the send door is open — this is what delivers a draft held
            # overnight once quiet hours end, caught within one ~5s poll.
            try:
                locutus.commit_pending(db, matrix, force=bool(new_msgs))
            except Exception as e:
                print(f"⚠️  Locutus commit failed: {type(e).__name__}: {e}")

            # 3-day progress report (OPEN_ITEMS #7, Locutus Phase 3). No-op
            # unless LEVIATHAN_REPORT_AUTO=on and the interval has elapsed and
            # the door is open — deploys inert until the format bar is set
            # (hand-assemble report #1 via `python3 report_digest.py` first).
            # The narrative lead is composed by Locutus when a report actually
            # sends (composer construction is side-effect-free and the call is
            # lazy; any composer fault degrades to the deterministic lead).
            try:
                import report_digest
                report_digest.maybe_send_report(
                    db, matrix, composer=locutus.make_report_composer())
            except Exception as e:
                print(f"⚠️  report cadence error (non-fatal): "
                      f"{type(e).__name__}: {e}")

            if not agents_available:
                time.sleep(IDLE_POLL_INTERVAL)
                continue

            # =============================================================
            # ④ FIND ACTIVE PROJECT + CHECK MESSAGES
            # =============================================================
            active_root = db.get_active_root_task()
            unread = db.get_unread_messages()

            # Reset awaiting_human if Jason sent a message — and KEEP the
            # fact that it was awaiting, because the reset destroys it and
            # the message lane below needs it (see _reset_awaiting_human).
            was_awaiting_human = _reset_awaiting_human(db, active_root, unread)

            # =============================================================
            # ⑤ ROUTE BY PRIORITY
            # =============================================================

            # --- No project, no messages: structural, else deliberation, else idle ---
            if not active_root and not unread:
                if _attempt_structural_cycle(
                    db=db, brainstormer=brainstormer,
                    context_builder=context_builder,
                    loader=loader, matrix=matrix,
                    worker_runner=worker_runner,
                    reviewer_runner=reviewer_runner,
                    iteration=iteration,
                ):
                    continue
                # Deliberation lane (DELIBERATION_SPEC §7): without this,
                # the no-project idle path fires zero brainstormer cycles
                # and an active deliberation would never advance.
                if _attempt_deliberation_cycle(
                    db=db, brainstormer=brainstormer,
                    context_builder=context_builder,
                    loader=loader, matrix=matrix,
                    worker_runner=worker_runner,
                    reviewer_runner=reviewer_runner,
                ):
                    continue
                # Triage lane (added 2026-08-22). Below structural and
                # deliberation; above sleeping.
                #
                # Until this existed, all three gates above could be shut at
                # once and the loop fell straight to sleep() — firing ZERO
                # brainstormer cycles. The system had no "what should I do?"
                # lane: it could only think when it already had work, a
                # drift-flagged destination, an active deliberation, or a
                # message from Jason. Given a blank slate and full authority
                # it deadlocked, silently, looking exactly like healthy idle.
                #
                # Observed 2026-08-22: after the one live root completed,
                # the system sat with an active direction, 23 paused
                # destinations it was allowed to reopen, and made zero API
                # calls for nearly five hours. Nothing was broken. There was
                # simply no cycle in which to notice.
                #
                # The dispatch banner for this path has existed since
                # a56b1e0 (2026-07-06) — "periodic triage with no active
                # project and no new message" — written when banners were
                # generalized to every dispatch path. The banner anticipated
                # the lane; the lane was never built.
                if _attempt_idle_triage_cycle(
                    db=db, brainstormer=brainstormer,
                    context_builder=context_builder,
                    loader=loader, matrix=matrix,
                    worker_runner=worker_runner,
                    reviewer_runner=reviewer_runner,
                ):
                    continue
                time.sleep(IDLE_POLL_INTERVAL)
                continue

            # --- Messages exist (with or without project): fast-path or brainstormer ---
            if unread:
                root_id = active_root["id"] if active_root else None

                print(f"\n{'='*50}")
                if active_root:
                    print(f"📨 {len(unread)} message(s) | Project: {active_root['goal'][:50]}")
                else:
                    print(f"📨 {len(unread)} message(s) | No active project")
                print(f"{'='*50}")

                # Locutus owns the inbound voice (LOCUTUS_SPEC §4.6). It
                # answers chat itself — one model call, no brainstormer cycle,
                # which is where the cost win lives since most traffic is chat
                # — and escalates work carrying the inbound packet (Jason's
                # verbatim quote as the spec, Locutus's framing as advisory)
                # instead of the one-word label classify_and_route produced
                # after throwing the message away.
                #
                # Every fault route returns 'escalate' and falls through to
                # that old fast path, unchanged, and
                # LEVIATHAN_LOCUTUS_INBOUND=off restores the previous
                # behaviour exactly. But this is NOT only an added lane
                # (corrected 2026-09-22): the 'work' route skips
                # classify_and_route entirely, so a clear task request with
                # an active project now costs a Locutus call plus a full
                # cycle where it used to become a task directly. That is
                # the §4.6 design, deliberately; it is also a cost change.
                #
                # awaiting_human is passed as the PRE-reset flag: the reset
                # above has already rewritten active_root["status"].
                from agents import HandlerResult as _HR
                inbound_packet = None
                handled = False
                try:
                    routed = locutus.inbound(
                        db, matrix, unread, root_task=active_root,
                        awaiting_human=was_awaiting_human)
                except Exception as e:
                    print(f"⚠️  Locutus inbound raised "
                          f"({type(e).__name__}: {e}) — falling back")
                    routed = {"route": "escalate", "reason": "exception"}

                if routed.get("route") == "conversational":
                    _handle_cycle_result(_HR.SENT_MESSAGE, active_root, db)
                    handled = True
                elif routed.get("route") == "work":
                    inbound_packet = routed.get("packet")
                else:
                    print(f"↩️  Locutus deferred "
                          f"({routed.get('reason', 'unknown')}) — fast path")
                    fast_result = classify_and_route(
                        unread_messages=unread,
                        root_task=active_root,
                        db=db, matrix=matrix, loader=loader,
                        worker_runner=worker_runner,
                        reviewer_runner=reviewer_runner,
                        context_builder=context_builder,
                        brainstormer=brainstormer
                    )
                    if fast_result is not None:
                        _handle_cycle_result(fast_result, active_root, db)
                        handled = True

                if not handled:
                    result = _run_brainstormer_cycle(
                        brainstormer=brainstormer,
                        context_builder=context_builder,
                        db=db, loader=loader, matrix=matrix,
                        worker_runner=worker_runner,
                        reviewer_runner=reviewer_runner,
                        root_task=active_root,
                        unread_messages=unread,
                        inbound_packet=inbound_packet,
                    )
                    _handle_cycle_result(result, active_root, db)
                continue

            # --- Active project, no messages ---
            root_id = active_root["id"]

            # Awaiting human — poll, but let an active deliberation use the
            # slot (thinking does not need Jason's reply; §49's idle-park
            # was this exact state with nothing to fill it).
            if active_root.get("status") == "awaiting_human":
                if _attempt_deliberation_cycle(
                    db=db, brainstormer=brainstormer,
                    context_builder=context_builder,
                    loader=loader, matrix=matrix,
                    worker_runner=worker_runner,
                    reviewer_runner=reviewer_runner,
                    root_task=active_root,
                ):
                    continue
                time.sleep(IDLE_POLL_INTERVAL)
                continue

            # PRIORITY 1.5: structural debt outranks ordinary task servicing
            # (briefing §16.6: structural > worker_dispatch), budgeted per
            # rolling window so task work isn't starved. Sits below message
            # handling (above) so Jason is never queued behind DAG cleanup,
            # but above leaf execution / decomposition / re-strategize so a
            # bad DAG gets fixed rather than perpetually worked around.
            if _structural_budget_allows(structural_budget, iteration):
                if _attempt_structural_cycle(
                    db=db, brainstormer=brainstormer,
                    context_builder=context_builder,
                    loader=loader, matrix=matrix,
                    worker_runner=worker_runner,
                    reviewer_runner=reviewer_runner,
                    iteration=iteration,
                ):
                    structural_budget["count"] += 1
                    continue

            print(f"\n{'='*50}")
            print(f"🔄 ITERATION {iteration} | Project: {active_root['goal'][:50]}")
            print(f"{'='*50}")

            # PRIORITY 2: Execute pending leaf tasks
            # Stale-leaf gate (§54 candidate 1): FIFO execution only for
            # leaves younger than STALE_LEAF_MAX_AGE_D or explicitly
            # confirmed. Older leaves get a brainstormer confirmation cycle
            # (confirm / retire / rewrite) — the re-look the launch-day
            # DB-overwrite leaf never got — at most once per unchanged
            # stale set per cooldown; between reviews they simply don't run.
            leaf_tasks = db.get_executable_leaf_tasks(root_id)
            dispatchable, stale_leaves = db.partition_leaves_by_staleness(leaf_tasks)
            if dispatchable:
                task = dispatchable[0]
                print(f"🛠️  Executing leaf task: {task['goal'][:80]}")
                _execute_existing_task(
                    task=task, db=db, matrix=matrix, loader=loader,
                    worker_runner=worker_runner, reviewer_runner=reviewer_runner,
                )
                print(f"[DEBUG] Resetting stuck_iterations after leaf task execution")
                db.reset_stuck_iterations(root_id)
                continue
            if stale_leaves:
                if _should_run_stale_leaf_review(db, stale_leaves):
                    print(f"🕰️  {len(stale_leaves)} stale leaf task(s) held at "
                          f"the dispatch gate — running confirmation cycle.")
                    _run_brainstormer_cycle(
                        brainstormer=brainstormer,
                        context_builder=context_builder,
                        db=db, loader=loader, matrix=matrix,
                        worker_runner=worker_runner,
                        reviewer_runner=reviewer_runner,
                        root_task=active_root,
                        cycle_reason=_stale_leaf_review_banner(stale_leaves),
                        stale_leaf_review=stale_leaves,
                    )
                    db.reset_stuck_iterations(root_id)
                    continue
                print(f"🕰️  {len(stale_leaves)} stale leaf task(s) held at the "
                      f"dispatch gate (review cooldown active) — falling "
                      f"through to decomposition/assessment.")

            # PRIORITY 3: Decompose pending non-leaf tasks
            decomp_tasks = db.get_decomposition_tasks(root_id)
            if decomp_tasks:
                task = decomp_tasks[0]
                print(f"🧠 Brainstormer decomposing: {task['goal'][:80]}")

                result = _run_brainstormer_cycle(
                    brainstormer=brainstormer,
                    context_builder=context_builder,
                    db=db, loader=loader, matrix=matrix,
                    worker_runner=worker_runner,
                    reviewer_runner=reviewer_runner,
                    root_task=active_root,
                    focus_override=task,
                )

                # Close the decomposition target ONLY when the cycle actually
                # produced work for it.
                #
                # This was `if result is not None`, which means "a cycle ran",
                # not "the work happened". Every failure path in
                # execute_and_review returns HandlerResult.NO_ACTION — which
                # is not None — so a worker that crashed mid-run still
                # satisfied it and the plan was marked 'done' with an empty
                # result_summary.
                #
                # Observed live on job 725405 (2026-08-22 17:22:08): shadow
                # task task_92b6d468 died on an empty-stream fault and was
                # marked 'failed', while its plan-child task_6c353c7a was
                # marked 'done' in the SAME transaction second. Nothing was
                # built and nothing recorded that.
                #
                # That is how "Implement Part 1 of the failure-memory build"
                # accumulated 156 done children across four months while the
                # capability kept needing to be rebuilt — the consolidator's
                # own words, 2026-08-22: "inert with an empty store that looks
                # healthy". A false success signal is worse than a visible
                # failure: the system cannot detect it, because from the
                # inside the work completed.
                #
                # CREATED_WORK is the honest signal. From execute_and_review
                # it is reached only past the worker call (handler.py:1146);
                # from _handle_decomposition only when subtasks were really
                # created. SENT_MESSAGE / SWITCHED / NO_ACTION all mean the
                # plan did not advance, so it stays pending and gets picked
                # up again.
                #
                # KNOWN RESIDUAL: execute_and_review returns CREATED_WORK even
                # when the reviewer REJECTED the work, so a task that ran and
                # produced a bad result still closes its plan. Narrowing that
                # needs the shadow task's verdict, which this call does not
                # return. Deliberately out of scope — this fixes the crash
                # case, which is the one that fires on every worker death.
                if result is HandlerResult.CREATED_WORK:
                    try:
                        db.update_task_status(task["id"], "done")
                    except Exception as e:
                        print(f"⚠️  DB error marking decomposition done: {e}")
                    print(f"[DEBUG] Resetting stuck_iterations after decomposition")
                    db.reset_stuck_iterations(root_id)
                elif result is not None:
                    actual_status = db.get_task(task['id']).get('status', 'unknown')
                    print(f"⚠️  [PLAN_HELD] {task['id']} is currently {actual_status}: cycle "
                          f"returned {result.value} (no work produced). "
                          f"Previously this was silently marked done.")

                continue

            # PRIORITY 4: Nothing pending — assess situation
            project_state = db.get_scoped_project_state(root_id)
            failed_tasks = [t for t in project_state if t["status"] in ("failed", "stuck")]

            if failed_tasks:
                # Damper: the same unchanged failed set gets ONE full
                # re-strategize per cooldown window, not one per iteration
                # (617798: 40-step cycles every ~6 min over the same 2-3
                # stale May failures). The freed slot goes to structural /
                # deliberation lanes, mirroring the healthy-idle branch.
                # Does not touch the stuck counter — damped coasting is
                # deliberate, not stuckness.
                if _should_damp_restrategize(db, failed_tasks):
                    print(f"🧠 Re-strategize damped: same "
                          f"{len(failed_tasks)} failed/stuck task(s) "
                          f"already re-strategized within "
                          f"{RESTRATEGIZE_COOLDOWN_S // 60}m — slot goes "
                          f"to structural/deliberation lanes.")
                    if _attempt_structural_cycle(
                        db=db, brainstormer=brainstormer,
                        context_builder=context_builder,
                        loader=loader, matrix=matrix,
                        worker_runner=worker_runner,
                        reviewer_runner=reviewer_runner,
                        iteration=iteration,
                    ):
                        continue
                    if _attempt_deliberation_cycle(
                        db=db, brainstormer=brainstormer,
                        context_builder=context_builder,
                        loader=loader, matrix=matrix,
                        worker_runner=worker_runner,
                        reviewer_runner=reviewer_runner,
                        root_task=active_root,
                    ):
                        continue
                    time.sleep(IDLE_POLL_INTERVAL)
                    continue
                print(f"🧠 Re-strategizing ({len(failed_tasks)} failed/stuck)...")
                try:
                    for t in failed_tasks[:6]:
                        db.record_failure(
                            task_id=t["id"],
                            goal_id=active_root.get('goal_id') if active_root else None,
                            failure_kind='stuck_restrategize',
                            task_goal=t.get("goal", ""),
                            verdict_excerpt=t.get("reviewer_verdict") or "",
                        )
                except Exception as capture_err:
                    print(f"⚠️ failure capture failed: {capture_err}")
            else:
                print("🧠 Assessing project status (no pending tasks)...")

            # Skip full brainstormer if no failed/stuck tasks and low stuck_iterations
            stuck_before = db.get_stuck_iterations(root_id)
            print(f"[DEBUG] stuck_iterations before check: {stuck_before}")
            if not failed_tasks and stuck_before < 2:
                print(f"[DEBUG] Skipping - stuck_before={stuck_before}, failed_tasks={failed_tasks}")
                print("⏭️  Skipping full assessment (no issues, low stuck count)")
                # P5: borrow this otherwise-idle slot for a structural cycle
                # if a 'needed' goal is claimable. If we ran one, skip the
                # idle-sleep + stuck increment for this iteration.
                if _attempt_structural_cycle(
                    db=db, brainstormer=brainstormer,
                    context_builder=context_builder,
                    loader=loader, matrix=matrix,
                    worker_runner=worker_runner,
                    reviewer_runner=reviewer_runner,
                    iteration=iteration,
                ):
                    continue
                # Deliberation lane: a healthy-and-quiet project otherwise
                # sleeps this slot; advancing thinking in the gaps between
                # focused work is the §38.3 shape. Does not touch the
                # stuck counter — a deliberation cycle is not project work.
                if _attempt_deliberation_cycle(
                    db=db, brainstormer=brainstormer,
                    context_builder=context_builder,
                    loader=loader, matrix=matrix,
                    worker_runner=worker_runner,
                    reviewer_runner=reviewer_runner,
                    root_task=active_root,
                ):
                    continue
                time.sleep(IDLE_POLL_INTERVAL)
                db.increment_stuck_iterations(root_id)
                stuck_after = db.get_stuck_iterations(root_id)
                print(f"[DEBUG] stuck_iterations after increment: {stuck_after}")
                _capture_failure(db, active_root.get('goal_id') if active_root else None, 'stuck_increment', root_id, f'stuck_iterations={stuck_after} (idle: no pending tasks, no structural/deliberation work)')
                continue

            if failed_tasks:
                _p4_reason = (
                    f"the active project has {len(failed_tasks)} failed/"
                    f"stuck task(s) to re-strategize: "
                    + ", ".join(t["id"] for t in failed_tasks[:6])
                    + ("…" if len(failed_tasks) > 6 else "") + "."
                )
            else:
                _p4_reason = (
                    "the active project has no pending tasks and "
                    f"stuck_iterations={stuck_before} — assess status and "
                    "decide what happens next."
                )
            result = _run_brainstormer_cycle(
                brainstormer=brainstormer,
                context_builder=context_builder,
                db=db, loader=loader, matrix=matrix,
                worker_runner=worker_runner,
                reviewer_runner=reviewer_runner,
                root_task=active_root,
                cycle_reason=_p4_reason,
            )
            _handle_cycle_result(result, active_root, db)

            # If P4 produced no work, increment stuck counter
            if result == HandlerResult.NO_ACTION:
                print(f"[DEBUG] P4 NO_ACTION - incrementing stuck_iterations")
                db.increment_stuck_iterations(root_id)
                _capture_failure(db, active_root.get('goal_id') if active_root else None, 'stuck_increment', root_id, f'stuck_iterations={db.get_stuck_iterations(root_id)} (P4 NO_ACTION: {_p4_reason})')
            elif result in (HandlerResult.CREATED_WORK, HandlerResult.SWITCHED):
                print(f"[DEBUG] P4 CREATED_WORK/SWITCHED - resetting stuck_iterations")
                db.reset_stuck_iterations(root_id)

            # Redundant since the top-of-loop reset above, which is the
            # mechanism now — kept because this is the one path that clears
            # the counter WITHIN an iteration, and removing it would suggest
            # the P4 path is special when it no longer is.
            consecutive_errors = 0

        except KeyboardInterrupt:
            raise
        except Exception as e:
            last_iteration_failed = True
            consecutive_errors += 1
            print(f"\n⚠️  Loop iteration {iteration} failed: {type(e).__name__}: {e}")
            traceback.print_exc()
            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                msg = f"💥 {MAX_CONSECUTIVE_ERRORS} consecutive errors. Shutting down."
                print(msg)
                safe_matrix_send(matrix, msg)
                sys.exit(1)
            print(f"   Consecutive errors: {consecutive_errors}/{MAX_CONSECUTIVE_ERRORS}. Sleeping 10s.")
            time.sleep(10)


def _should_damp_restrategize(db, failed_tasks, now=None) -> bool:
    """P4 damper decision. True when a full re-strategize already ran for
    this EXACT failed/stuck-task set within RESTRATEGIZE_COOLDOWN_S — the
    caller should give the slot to structural/deliberation lanes instead
    of re-litigating the same failures. When not damped, records this run
    (side effect) so the next identical set inside the window is damped.
    Any change in the failed set — a new failure, one resolved — changes
    the signature and re-strategy runs immediately."""
    if not failed_tasks:
        return False
    now = time.time() if now is None else now
    sig = ",".join(sorted(t["id"] for t in failed_tasks))
    try:
        last = db.last_restrategize()
        if last is not None:
            last_ts, last_sig = last
            if last_sig == sig and (now - last_ts) < RESTRATEGIZE_COOLDOWN_S:
                return True
        db.note_restrategize(sig, epoch=int(now))
    except Exception as e:
        print(f"⚠️  Re-strategize damper error (non-fatal, not damping): {e}")
        return False
    return False


def _should_run_stale_leaf_review(db, stale_leaves, now=None) -> bool:
    """Stale-leaf gate damper decision. True when a confirmation cycle
    should run NOW for this set of stale leaves — i.e. the set changed, or
    the cooldown expired. Records the run (side effect) when returning
    True. Mirrors _should_damp_restrategize's marker discipline (inverted
    sense: True = dispatch)."""
    if not stale_leaves:
        return False
    now = time.time() if now is None else now
    sig = ",".join(sorted(t["id"] for t in stale_leaves))
    try:
        last = db.last_stale_leaf_review()
        if last is not None:
            last_ts, last_sig = last
            if last_sig == sig and (now - last_ts) < STALE_LEAF_REVIEW_COOLDOWN_S:
                return False
        db.note_stale_leaf_review(sig, epoch=int(now))
    except Exception as e:
        print(f"⚠️  Stale-leaf review damper error (non-fatal, reviewing): {e}")
        return True
    return True


def _stale_leaf_review_banner(stale_leaves) -> str:
    """The confirmation cycle's dispatch reason: what is being judged and
    what the verbs are. Listed leaves carry their age so the time sense is
    in front of the model, not just in the DB (§54 root cause: ages were
    rendered, but P2 dispatch never consulted the brainstormer at all)."""
    lines = []
    for t in stale_leaves[:5]:
        try:
            from timeutil import age, humanize_age
            age_str = humanize_age(age(t["created_at"]))
        except Exception:
            age_str = f"created {t.get('created_at', '?')}"
        lines.append(f"  - {t['id']} ({age_str}): "
                     f"{str(t.get('goal', ''))[:100]}")
    more = ""
    if len(stale_leaves) > 5:
        more = f"\n  (+{len(stale_leaves) - 5} more — query tasks for the rest)"
    return (
        f"STALE-LEAF CONFIRMATION. {len(stale_leaves)} pending leaf task(s) "
        f"are older than the {_STALE_LEAF_MAX_AGE_D:g}-day dispatch "
        f"threshold and will NOT run until judged. A five-week-old leaf once "
        f"overwrote the live database because nothing re-looked at it "
        f"(briefing §54) — this cycle is that re-look. For EACH leaf decide: "
        f"confirm_task_dispatch (still correct and safe as written — it will "
        f"run next iteration), retire_task with a reason (obsolete or unsafe "
        f"— it will never run), or replace it (retire_task, then a fresh "
        f"worker_prompt decision with current context). Read the task's "
        f"worker_prompt via database_query before judging it.\n"
        + "\n".join(lines) + more
    )


def _should_damp_flag_structural(db, goal, now=None) -> bool:
    """Flag-driven structural dispatch damper (§55 drift-flag flywheel).

    True when THIS goal, with an unchanged flag-type set, already got a
    flag-driven structural cycle within STRUCTURAL_FLAG_COOLDOWN_S — the
    caller should try the next flagged goal (or give the slot to the
    deliberation lane). When not damped, records this dispatch (side
    effect, same discipline as _should_damp_restrategize) so the next
    identical sighting inside the window is damped. A changed flag set —
    a second flag type appearing, one clearing — changes the signature
    and dispatches immediately.

    Recording happens at selection time, before the claim CAS; a lost
    claim therefore waits out the cooldown like a completed cycle would.
    Acceptable: Stage 1 is serial, claim races are near-nonexistent, and
    the failure mode is a delayed re-look, not a lost flag (flags persist
    until their condition clears).
    """
    now = time.time() if now is None else now
    sig = ",".join(
        sorted(p for p in (goal.get("flag_types") or "").split(",") if p))
    try:
        last = db.last_flag_structural(goal["id"])
        if last is not None:
            last_ts, last_sig = last
            if last_sig == sig and (now - last_ts) < STRUCTURAL_FLAG_COOLDOWN_S:
                return True
        db.note_flag_structural(goal["id"], sig, epoch=int(now))
    except Exception as e:
        print(f"⚠️  Flag-structural damper error (non-fatal, not damping): {e}")
        return False
    return False


# =====================================================================
# Brainstormer Cycle — unified invocation
# =====================================================================

# Terminal decide-modes a structural cycle may end on without actuation:
# they claim nothing beyond "this cycle is over".
_STRUCTURAL_INERT_TERMINALS = ("idle_ack", "structural_done")


def _route_structural_terminal(bs_output, db, matrix, worker_runner,
                               reviewer_runner, loader, cycle_id=None):
    """Route a structural cycle's terminal decide-mode.

    Structural cycles skip the project/task handler — the project modes
    (decomposition, worker_prompt, new_project, project_complete,
    switch_project, …) all assume a project-task root, and a structural
    cycle holds a goal claim instead. Goal-graph mutations happen
    mid-cycle via the mutation tools (set_goal, add_goal_edge,
    set_decomposition_status, mark_goal_done, pause_goal, retire_task);
    the terminal output carries only the terminal_status signal, which
    release_decomposition has already consumed by the time we get here.

    Two terminal modes ARE actuated:
    - mark_goal_done → the same gated close every other path uses
      (2026-07-13 fix; dropping it was an F4-class phantom actuator).
    - needs_human → the ordinary needs_human handler (Locutus door,
      routine urgency). Job 627421 ended two structural cycles this way
      and both were silently eaten — an "I need Jason" that never
      reaches Jason is the worst possible drop.

    Everything else is refused LOUDLY: a [STRUCTURAL_DROP] log line plus
    a system chronicle message, so the log reader sees the intent that
    didn't happen and the next cycle's context tells the model its
    terminal was not actuated. Job 627421 dropped 7×worker_prompt,
    2×new_project and 1×project_complete silently over 18.5h — the model
    re-planned the same work three times believing it had staffed it.
    """
    from handler import _handle_mark_goal_done, _handle_needs_human

    mode = bs_output.mode
    if mode in _STRUCTURAL_INERT_TERMINALS:
        return

    if mode == "mark_goal_done":
        if bs_output.mark_goal_id:
            print(f"🧠 Structural cycle ended with terminal "
                  f"mode=mark_goal_done({bs_output.mark_goal_id}) — "
                  f"routing it through the done-gate instead of "
                  f"dropping it.")
            try:
                _handle_mark_goal_done(
                    bs_output, db, matrix, worker_runner,
                    reviewer_runner, loader, None,
                )
            except Exception as e:
                print(f"⚠️  Gated close from structural terminal "
                      f"failed: {type(e).__name__}: {e}")
        else:
            print("⚠️  Structural cycle ended with terminal "
                  "mode=mark_goal_done but no mark_goal_id — "
                  "nothing was closed.")
        return

    if mode == "needs_human":
        print("🧠 Structural cycle ended with terminal mode=needs_human — "
              "routing it through the needs_human handler (Locutus door) "
              "instead of dropping it.")
        try:
            _handle_needs_human(
                bs_output, db, matrix, worker_runner,
                reviewer_runner, loader, None,
            )
        except Exception as e:
            print(f"⚠️  needs_human from structural terminal failed: "
                  f"{type(e).__name__}: {e}")
        return

    # A project/task mode with no project root: nothing here can honor
    # it, and pretending otherwise (or dropping it silently) is the
    # phantom-actuator shape. Refuse loudly, on both channels.
    notice = (
        f"[STRUCTURAL_DROP] Structural cycle {cycle_id or '?'} ended with "
        f"terminal mode='{mode}', which the structural lane cannot "
        f"actuate (project/task modes need a project root; a structural "
        f"cycle has none). Nothing was dispatched — do not assume this "
        f"work is staffed. The structural lane's verbs are its mid-cycle "
        f"tools (set_goal, add_goal_edge, set_decomposition_status, "
        f"mark_goal_done, pause_goal, retire_task); to get execution "
        f"started, use needs_human to ask Jason."
    )
    print(f"⚠️  {notice}")
    try:
        db.save_message("system", notice)
    except Exception as e:
        print(f"⚠️  Failed to chronicle structural drop: "
              f"{type(e).__name__}: {e}")


def _run_brainstormer_cycle(
    brainstormer,
    context_builder,
    db, loader, matrix,
    worker_runner, reviewer_runner,
    root_task=None,
    unread_messages=None,
    focus_override=None,
    structural_mode=False,
    claim_goal_id=None,
    cycle_id=None,
    deliberation_focus=None,
    cycle_reason=None,
    stale_leaf_review=None,
    inbound_packet=None,
):
    """
    Run one full brainstormer invocation: build context → explore → decide → handle.

    This is the single entry point for all brainstormer calls (P1, P3, P4,
    no-project, structural, and deliberation-continuation).

    Args:
        root_task: Active root task dict, or None if no project
        unread_messages: List of unread message dicts, or None
        focus_override: A specific task to focus on (for P3 decomposition)
        deliberation_focus: An active-deliberation dict (from
            get_active_deliberations). When set, this cycle was dispatched
            by the idle-slot deliberation lane (DELIBERATION_SPEC §7) to
            advance that deliberation; a focus banner is prepended to the
            user content so the model knows why it woke up. Everything
            else about the cycle is ordinary — same tools, same decide
            modes (idle_ack is the expected terminal for a pure
            thinking cycle).
        structural_mode: When True, (a) the context builder renders the
            full goal DAG instead of the default 3-hop neighborhood
            (§19 item 2 piece 2), (b) run_brainstormer appends the
            structural-mode addendum to the system prompt and refreshes
            prompt-size % each step against the live manifest (piece 4 + piece 1),
            and (c) the mutation tools (set_goal, add_goal_edge,
            set_decomposition_status, mark_goal_done) are installed on
            brainstormer.tools for the duration of the cycle (piece 2).
            Triggered by claim_goal_id below.
        claim_goal_id: Structural-mode trigger. When set, this cycle holds
            the named goal's decomposition claim and will release it on
            exit. Release status comes from bs_output.terminal_status when
            the brainstormer emits one (piece 3); else 'satisfied' on a
            clean return, 'failed' on exception or None. Implies
            structural_mode=True. Mutually exclusive with root_task /
            focus_override.
        cycle_id: The cycle identifier under which the claim is held
            (per §25, `f"cyc_{pid}_{iteration}_{unix_ts}"`). Required
            iff claim_goal_id is set; threaded into the per-step
            heartbeat callback.
        cycle_reason: One-line statement of why this cycle was dispatched,
            rendered as a "Cycle dispatch" banner at the top of the user
            content. When None, a generic reason is derived from the other
            arguments. Anti-confabulation measure: two 617798 cycles
            invented Jason messages to explain their own dispatch; the
            deliberation lane's focus banner empirically prevented this,
            so every dispatch path now states its cause — including an
            explicit "there is NO new message" when there isn't.

    Returns:
        HandlerResult or None if brainstormer failed (non-structural).
        For structural cycles, returns None — handler dispatch is
        skipped and the terminal decide-mode goes through
        _route_structural_terminal instead: mark_goal_done → gated
        close, needs_human → Locutus door, project/task modes → loud
        [STRUCTURAL_DROP] refusal (never a silent drop).
    """
    from agents import HandlerResult
    from handler import handle_brainstormer_output

    # Mark the cycle start so get_current_time can report live cycle-elapsed
    # (spec §4 Layer 3). Module global; cycles are serial in this process.
    global _CYCLE_START_TIME
    _CYCLE_START_TIME = time.time()

    # Stamp the cycle id on the brainstormer so request_promotion can record
    # provenance (which cycle staged a self-change). None on non-structural
    # cycles is fine — provenance is best-effort.
    brainstormer.current_cycle_id = cycle_id

    # --- Pre-cycle walltime check ---
    # Don't start if there's not enough walltime for a cycle of the length
    # this system has actually been running (_cycle_walltime_buffer); the
    # iteration-level check will catch it on the next pass and trigger
    # self-resubmit. Returns None which tells callers "skip the cycle
    # this iteration."
    remaining = _walltime_remaining()
    _buffer_s = (_cycle_walltime_buffer(db) if remaining is not None
                 else BRAINSTORMER_CYCLE_WALLTIME_BUFFER)
    if remaining is not None and remaining < _buffer_s:
        print(f"⏰ Skipping brainstormer cycle: only {remaining:.0f}s left "
              f"(need {_buffer_s}s). Iteration loop "
              f"will trigger self-resubmit.")
        # If we hold a claim and bail before the cycle starts, release it
        # cleanly so the next iteration can re-pick the goal.
        if claim_goal_id is not None and cycle_id is not None:
            try:
                db.release_decomposition(claim_goal_id, cycle_id, "needed")
            except Exception as e:
                print(f"⚠️  release_decomposition on walltime bail: {e}")
        return None

    # --- Structural-mode setup (synthetic focus from the claimed goal) ---
    if claim_goal_id is not None:
        if cycle_id is None:
            raise ValueError("_run_brainstormer_cycle: claim_goal_id requires cycle_id")
        if root_task is not None or focus_override is not None or unread_messages:
            raise ValueError(
                "_run_brainstormer_cycle: structural cycle takes no root_task / "
                "focus_override / unread_messages"
            )
        structural_mode = True
        goal_row = db.get_goal(claim_goal_id)
        if goal_row is None:
            print(f"⚠️  Structural cycle: goal {claim_goal_id} vanished after claim")
            try:
                db.release_decomposition(claim_goal_id, cycle_id, "failed")
            except Exception as e:
                print(f"⚠️  release_decomposition on missing-goal: {e}")
            return None

    # --- Build context ---
    project_state_str = None
    effective_root = root_task

    if claim_goal_id is not None:
        # Synthetic root for the structural cycle: id=None marks "no
        # project task", goal_id drives the full-DAG focus marker and the
        # scratchpad's per-cycle binding.
        effective_root = {
            "id": None,
            "goal_id": claim_goal_id,
            "goal": goal_row["description"],
            "stuck_iterations": 0,
        }
    elif root_task:
        project_state = db.get_scoped_project_state(root_task["id"])
        project_state_str = format_project_state(project_state)

    # For P3 decomposition, override the focus in the root task
    if focus_override and root_task:
        # Create a modified root task with the decomposition target as the focus
        effective_root = dict(root_task)
        focus = focus_override["goal"]
        if focus_override.get("context_blob") and focus_override["context_blob"].strip():
            focus += f"\n\n### Context from prior analysis\n\n{focus_override['context_blob']}"
        effective_root["goal"] = focus

    manifest = context_builder.build(
        root_task=effective_root,
        unread_messages=unread_messages,
        project_state_str=project_state_str,
        structural_mode=structural_mode,
        walltime_remaining_s=_walltime_remaining(),
        inbound_packet=inbound_packet,
    )

    # --- Set up context tools ---
    def _summarize_fn(content):
        """LLM-based summarization for summarize_and_replace tool."""
        from agents import get_model_name
        prompt = loader.assemble_summarization_prompt(content)
        try:
            # Base model, not brainstormer.model — summarization doesn't
            # need the brainstormer's thinking-high budget. Paced + slot-held
            # like every other LLM call (previously bypassed the limiter).
            _summarizer_model = get_model_name()
            with get_rate_limiter().request_slot(label="summarizer",
                                                 model=_summarizer_model):
                response = brainstormer.client.chat.completions.create(
                    model=_summarizer_model,
                    messages=[
                        {"role": "system", "content": "You are a concise summarizer."},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.1,
                )
            return response.choices[0].message.content
        except Exception as e:
            raise RuntimeError(f"Summarization failed: {e}")

    ctx_tools = ContextTools(db=db, manifest=manifest, summarize_fn=_summarize_fn)
    context_tool_dispatch = {
        "recall": ctx_tools.recall,
        "forget": ctx_tools.forget,
        "pin": ctx_tools.pin,
        "unpin": ctx_tools.unpin,
        "summarize_and_replace": ctx_tools.summarize_and_replace,
    }

    # --- Set up scratchpad tools (per-cycle closures over the active goal_id) ---
    # Cap is the forcing function for distillation: exceeding it returns
    # an error JSON, which is the observation the brainstormer sees and
    # has to react to. Pinned to ~2K tokens worth of chars.
    SCRATCHPAD_CHAR_CAP = 8000
    active_goal_id = effective_root.get("goal_id") if effective_root else None

    def _scratchpad_write(text: str) -> str:
        if not active_goal_id:
            return '{"error": "scratchpad_write requires an active goal_id"}'
        if len(text) > SCRATCHPAD_CHAR_CAP:
            return json.dumps({
                "error": "scratchpad cap exceeded",
                "chars": len(text),
                "cap": SCRATCHPAD_CHAR_CAP,
                "hint": "distill before writing; the pad is meant to hold "
                        "decisions and intent, not raw evidence",
            })
        try:
            db.write_scratchpad(active_goal_id, text)
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
        return json.dumps({"ok": True, "chars": len(text), "goal_id": active_goal_id})

    def _scratchpad_append(text: str) -> str:
        if not active_goal_id:
            return '{"error": "scratchpad_append requires an active goal_id"}'
        pad = db.get_scratchpad(active_goal_id)
        existing_len = len(pad["content"]) if pad and pad.get("content") else 0
        # +1 for the separator newline that append_scratchpad inserts when
        # the pad is non-empty.
        projected = existing_len + len(text) + (1 if existing_len > 0 else 0)
        if projected > SCRATCHPAD_CHAR_CAP:
            return json.dumps({
                "error": "scratchpad cap would be exceeded by append",
                "existing_chars": existing_len,
                "appending_chars": len(text),
                "projected_chars": projected,
                "cap": SCRATCHPAD_CHAR_CAP,
                "hint": "rewrite the pad with scratchpad_write to compress, "
                        "or drop stale notes before appending more",
            })
        try:
            db.append_scratchpad(active_goal_id, text)
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
        return json.dumps({
            "ok": True, "appended_chars": len(text),
            "total_chars": projected, "goal_id": active_goal_id,
        })

    # Install only when an active goal is available; the agents.py
    # dispatcher already returns a "no tool available" observation when
    # the key is absent, which is the right behavior for no-goal cycles.
    if active_goal_id:
        brainstormer.tools["scratchpad_write"] = _scratchpad_write
        brainstormer.tools["scratchpad_append"] = _scratchpad_append

    # --- Global traps tool (Part 5): NOT goal-gated — the traps store is
    # global (goal_id NULL), so register unconditionally every cycle. ---
    def _trap_write(text: str) -> str:
        if not text:
            return '{"error": "trap_write requires non-empty text"}'
        try:
            return db.append_trap(text)
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})

    brainstormer.tools["trap_write"] = _trap_write

    # --- Global traps query tool (Part 3): NOT goal-gated — the traps
    # store is global (goal_id NULL), so register unconditionally every cycle. ---
    def _trap_query(query: str, limit: int = 5) -> str:
        if not query:
            return '{"error": "trap_query requires non-empty query"}'
        try:
            return json.dumps(db.trap_query(query, limit))
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})

    brainstormer.tools["trap_query"] = _trap_query

    def _query_failures(failure_kind: str = None, task_id: str = None, limit: int = 10) -> str:
        _fn = getattr(db, 'query_failures', None)
        if _fn is None:
            return '{"error": "failures store unavailable: db.query_failures missing"}'
        try:
            return json.dumps(_fn(failure_kind=failure_kind, task_id=task_id, limit=limit))
        except Exception as _e:
            return json.dumps({'error': f'query_failures failed: {_e}'})

    brainstormer.tools["query_failures"] = _query_failures

    # DELIBERATELY OUTSIDE the §1g item 7 structural gate below.
    #
    # First shipped inside it (e7ee457) and that made the tool unreachable
    # in exactly the situation it exists for. The gate installs the DAG
    # mutation tools only when a cycle holds a decomposition claim, i.e.
    # only in structural cycles. Structural cycles are dispatched off
    # 'stalled_subtree' / 'aspirational_orphan' drift flags, which db.py:324
    # raises on DESTINATIONS. With zero active destinations no such flag can
    # exist, so no structural cycle fires, so resume_goal is never offered —
    # and resume_goal is the only way to get an active destination. A
    # perfect deadlock: the escape hatch was locked inside the room.
    #
    # (A direction alone cannot break it. Its drift lane raises
    # 'direction_unserved', which db.py:333 routes to the deliberation lane,
    # not to structural dispatch.)
    #
    # The gate's purpose is to stop a non-structural cycle making a stray
    # DAG write. That reasoning holds for set_goal and mark_goal_done and
    # they stay behind it. It does not hold here: this tool must work when
    # there is no structural work, it is destination-only, idempotent,
    # refuses without a reason, and chronicles every resume. Availability in
    # every cycle is the point, not an oversight.
    def _resume_goal_tool(gid: str, reason: str) -> str:
        # The missing half of pause_goal (2026-08-22). Until now the goal
        # lifecycle was a one-way ratchet: pause_goal, mark_goal_done and
        # retire_task could all STOP work, and nothing could restart it.
        # The only update_goal_status(..., 'active') call in the tree was
        # in a test. Over months that parked 23 destinations and a
        # direction with no path back, and the system could not report the
        # problem because a missing tool is invisible from the inside —
        # it reads as "nothing to do", not "I cannot resume anything".
        #
        # Scope: DESTINATIONS ONLY. Directions are Jason's to set — the
        # deploy sheet treats unpausing a direction as a human decision
        # (argmax_jason_r is paused deliberately at priority 100), so the
        # tool refuses them rather than letting a cycle re-aim the system.
        #
        # Deliberately UNCAPPED. The obvious guard is "at most N active
        # destinations", but the brainstormer can already survey the
        # paused set with read SQL and sees goals_by_status in its
        # context manifest, so it can choose where its API calls go. A cap
        # would substitute a constant for that judgement. Jason's call,
        # 2026-08-22: no cap so long as it can look over the options and
        # pick.
        #
        # `reason` is required and chronicled, so resumes are as auditable
        # as pauses — a resumed goal should be as explicable as a parked
        # one.
        reason = (reason or "").strip()
        if not reason:
            return json.dumps({
                "ok": False,
                "error": "resume_goal requires a reason — say why this "
                         "goal is worth spending cycles on now.",
            })
        try:
            goal = db.get_goal(gid)
            if goal is None:
                return json.dumps({"ok": False, "error": "no such goal"})
            kind = goal.get("kind")
            if kind != "destination":
                return json.dumps({
                    "ok": False,
                    "error": f"resume_goal only resumes destinations; "
                             f"{gid} is kind={kind!r}. Directions are set "
                             f"by Jason — ask him rather than re-aiming "
                             f"the system yourself.",
                })
            if goal.get("status") == "active":
                return json.dumps({
                    "ok": True, "goal_id": gid, "status": "active",
                    "changed": False, "note": "Goal was already active.",
                })
            if goal.get("status") == "done":
                return json.dumps({
                    "ok": False,
                    "error": f"{gid} is done, not paused. Reopening a "
                             f"closed goal is a different decision — "
                             f"create a new goal or raise it with Jason.",
                })
            db.update_goal_status(gid, "active")
            msg = (f"▶️  [RESUME_GOAL] {gid} paused -> active "
                   f"(pri={goal.get('priority')}): {reason}")
            print(msg)
            try:
                db.save_message("system", msg)
            except Exception:
                pass
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
        return json.dumps({"ok": True, "goal_id": gid,
                           "status": "active", "changed": True,
                           "reason": reason})

    brainstormer.tools["resume_goal"] = _resume_goal_tool

    # --- Structural-mode mutation tools (§19 item 2 piece 2) ---
    # Installed only when this cycle holds a decomposition claim. The
    # agents.py dispatcher returns a "no tool available" observation when
    # the keys are absent, so any non-structural cycle whose brainstormer
    # somehow emits a mutation action gets a clean no-op + error JSON
    # rather than a stray DB write. This is the §1g item 7 gate.
    if claim_goal_id is not None:
        def _set_goal_tool(description: str, priority: int, edges: list,
                           kind: str = None, done_condition: str = None) -> str:
            # GROUNDING creation-side forcing function (§57 item 4): a new
            # goal declares what it IS — a destination declares the
            # observable that will prove it done, at the only moment the
            # declaration is genuinely un-authorable-after-the-fact. Without
            # this, the done-gate's strongest rung (declared done_condition)
            # never populates and every close falls to the baseline check —
            # which a trivial minted task can satisfy (the laundering hole
            # named in the §57 review). Error observations are correctable
            # in-cycle (§49 lesson); the knob mirrors the done-gate's.
            err = _goal_creation_gate_error(kind, done_condition)
            if err is not None:
                return err
            dc = _parse_done_condition(done_condition)
            try:
                new_id = make_id("goal")
                db.create_goal(
                    goal_id=new_id,
                    description=description,
                    priority=priority,
                    edges=edges or None,
                    created_by_cycle_id=cycle_id,
                    kind=kind,
                    done_condition=dc,
                )
            except Exception as e:
                return json.dumps({"error": f"{type(e).__name__}: {e}"})
            return json.dumps({
                "ok": True,
                "goal_id": new_id,
                "kind": kind,
                "edges_added": len(edges or []),
            })

        def _pause_goal_tool(gid: str) -> str:
            # The honest flag-silencer (§57 fresh-eyes item 2): work Jason
            # put on hold gets status='paused' — drift scans skip paused
            # goals and the done-gate is never tempted. Non-'done'
            # transitions are ungated by design.
            try:
                goal = db.get_goal(gid)
                if goal is None:
                    return json.dumps({"ok": False, "error": "no such goal"})
                if goal.get("status") == "paused":
                    return json.dumps({
                        "ok": True, "goal_id": gid, "status": "paused",
                        "changed": False, "note": "Goal was already paused.",
                    })
                db.update_goal_status(gid, "paused")
            except Exception as e:
                return json.dumps({"error": f"{type(e).__name__}: {e}"})
            return json.dumps({"ok": True, "goal_id": gid,
                               "status": "paused", "changed": True})

        def _add_goal_edge_tool(from_goal: str, to_goal: str, relation: str) -> str:
            try:
                db.add_goal_edge(from_goal, to_goal, relation)
            except Exception as e:
                return json.dumps({"error": f"{type(e).__name__}: {e}"})
            return json.dumps({
                "ok": True,
                "from_goal": from_goal,
                "to_goal": to_goal,
                "relation": relation,
            })

        def _set_decomposition_status_tool(gid: str, new_status: str) -> str:
            try:
                db.set_decomposition_status(gid, new_status)
            except Exception as e:
                return json.dumps({"error": f"{type(e).__name__}: {e}"})
            return json.dumps({
                "ok": True, "goal_id": gid, "decomposition_status": new_status,
            })

        def _mark_goal_done_tool(gid: str) -> str:
            # Read current state first so the model gets a distinct "nothing
            # changed" signal instead of byte-identical success for a real
            # transition, a no-op re-mark, and a bogus id. Without this, a
            # structural cycle that re-marks already-done goals receives success
            # every time and keeps firing — a 30-call burst over 26 goals (4
            # marked done twice) tripped the 30 req/min ceiling at boot in job
            # 537173 (briefing §45). update_goal_status and its other callers
            # are left untouched; the guard is intentionally tool-local.
            try:
                goal = db.get_goal(gid)
            except Exception as e:
                return json.dumps({"error": f"{type(e).__name__}: {e}"})
            if goal is None:
                return json.dumps({
                    "ok": False, "goal_id": gid, "changed": False,
                    "error": "no such goal",
                })
            if goal.get("status") == "done":
                return json.dumps({
                    "ok": True, "goal_id": gid, "status": "done",
                    "already_done": True, "changed": False,
                    "note": "Goal was already done; no change made.",
                })
            try:
                result = db.update_goal_status(gid, "done")
            except Exception as e:
                return json.dumps({"error": f"{type(e).__name__}: {e}"})
            # GROUNDING_SPEC Part 1: the done-gate refuses an ungrounded close.
            # Surface the reason so the cycle fixes the work (or re-scopes)
            # rather than treating a phantom completion as success.
            if result and result.get("blocked"):
                resp = {
                    "ok": False, "goal_id": gid, "changed": False, "blocked": True,
                    "reason": result.get("reason"),
                    "refusal_count": result.get("refusal_count"),
                    "hint": ("A goal can't be closed without a deliverable. Point "
                             "to real evidence — a done task under this goal, a "
                             "built file/table (declare it in the goal's "
                             "done_condition) — or, if the work truly lives "
                             "elsewhere, re-scope instead of marking done. If "
                             "Jason put this work on hold, PAUSE the goal "
                             "(status='paused') — that is the honest way to "
                             "silence its drift flags; 'done' is not."),
                }
                if result.get("post_mortem_deliberation_id"):
                    resp["post_mortem_deliberation_id"] = \
                        result["post_mortem_deliberation_id"]
                    resp["hint"] += (
                        " A post-mortem deliberation has been opened on this "
                        "goal's fate — advance it rather than retrying the close."
                    )
                return json.dumps(resp)
            return json.dumps({
                "ok": True, "goal_id": gid, "status": "done", "changed": True,
                "verified": bool(result.get("verified")) if result else False,
            })

        def _update_goal_priority_tool(gid: str, priority: int) -> str:
            try:
                db.update_goal_priority(gid, priority)
            except Exception as e:
                return json.dumps({"error": f"{type(e).__name__}: {e}"})
            return json.dumps({"ok": True, "goal_id": gid, "priority": priority})

        brainstormer.tools["set_goal"] = _set_goal_tool
        brainstormer.tools["add_goal_edge"] = _add_goal_edge_tool
        brainstormer.tools["set_decomposition_status"] = _set_decomposition_status_tool
        brainstormer.tools["mark_goal_done"] = _mark_goal_done_tool
        brainstormer.tools["pause_goal"] = _pause_goal_tool
        brainstormer.tools["update_goal_priority"] = _update_goal_priority_tool

    # --- Stale-leaf confirmation tools (§54 candidate 1) ---
    # Installed only when this cycle IS the stale-leaf review; the agents.py
    # dispatcher returns a clean absent-tool observation everywhere else,
    # same gate discipline as the structural ops. Popped in the finally
    # block below.
    if stale_leaf_review:
        _reviewable_ids = {t["id"] for t in stale_leaf_review}

        def _confirm_task_dispatch_tool(tid: str) -> str:
            if tid not in _reviewable_ids:
                return json.dumps({
                    "ok": False,
                    "error": f"{tid} is not one of the stale leaves under "
                             f"review this cycle",
                })
            try:
                ok = db.confirm_task_dispatch(tid)
            except Exception as e:
                return json.dumps({"error": f"{type(e).__name__}: {e}"})
            if not ok:
                return json.dumps({
                    "ok": False,
                    "error": f"{tid} not confirmed (missing or not pending)",
                })
            return json.dumps({
                "ok": True, "task_id": tid,
                "note": "Confirmed — dispatches on the next iteration.",
            })

        def _retire_task_tool(tid: str, reason: str) -> str:
            if tid not in _reviewable_ids:
                return json.dumps({
                    "ok": False,
                    "error": f"{tid} is not one of the stale leaves under "
                             f"review this cycle",
                })
            try:
                db.update_task_status(tid, "failed_resolved")
                db.update_task_result(
                    tid,
                    result_summary=f"[STALE_LEAF_GATE] Retired without "
                                   f"execution: {reason}",
                )
            except Exception as e:
                return json.dumps({"error": f"{type(e).__name__}: {e}"})
            return json.dumps({
                "ok": True, "task_id": tid, "status": "failed_resolved",
                "note": "Retired — it will never run.",
            })

        brainstormer.tools["confirm_task_dispatch"] = _confirm_task_dispatch_tool
        brainstormer.tools["retire_task"] = _retire_task_tool

    # --- Heartbeat hook for structural cycles ---
    # Refreshes claim_heartbeat at the top of each brainstormer step so
    # reset_stale_decompositions doesn't reclaim under us. Swallows
    # exceptions in the callback (agents.py also wraps it); if the claim
    # was stolen, release_decomposition below will surface it.
    step_callback = None
    if claim_goal_id is not None:
        def step_callback(step_num: int) -> None:
            db.heartbeat_decomposition(claim_goal_id, cycle_id)

    # --- Pre-cycle observables ---
    # Capture wall-clock start, scratchpad pre-state, and the cycle type
    # so the post-cycle insert into cycle_summary doesn't have to recompute
    # them in the finally block (where partial state under exception is
    # easy to get wrong). Iteration is read off the persistent counter so
    # cycle_summary joins cleanly with drift_flag_flux across restarts.
    _cs_start = time.time()
    if claim_goal_id is not None:
        _cs_cycle_type = "structural"
    elif focus_override is not None:
        _cs_cycle_type = "decomposition"
    elif unread_messages:
        _cs_cycle_type = "message_fallback"
    elif deliberation_focus is not None:
        _cs_cycle_type = "deliberation"
    elif stale_leaf_review:
        _cs_cycle_type = "stale_leaf_review"
    else:
        _cs_cycle_type = "assessment"
    _cs_scratchpad_before = 0
    if active_goal_id:
        try:
            _pad = db.get_scratchpad(active_goal_id)
            if _pad and _pad.get("content"):
                _cs_scratchpad_before = len(_pad["content"])
        except Exception:
            pass
    try:
        _cs_iteration = db.get_main_loop_iteration()
    except Exception:
        _cs_iteration = 0
    _cs_root_task_id = root_task["id"] if root_task else None
    _cs_error = None

    # --- Run brainstormer ---
    user_content = manifest.assemble_user_content()

    # --- Dispatch-cause banner (anti-confabulation; 617798 fix) ---
    # State why the cycle fired on EVERY path. The deliberation lane's
    # focus banner already does this and was empirically obeyed; the
    # unbannered paths produced invented Jason messages instead.
    if cycle_reason is None and deliberation_focus is None:
        if claim_goal_id is not None:
            cycle_reason = (f"structural maintenance claim on goal "
                            f"{claim_goal_id}.")
        elif focus_override is not None:
            cycle_reason = (f"decompose pending task {focus_override['id']}: "
                            f"'{str(focus_override.get('goal', ''))[:80]}'.")
        elif unread_messages:
            cycle_reason = (f"{len(unread_messages)} new message(s) from "
                            f"Jason — shown in 'New messages from Jason'.")
        elif root_task is not None:
            cycle_reason = ("scheduled assessment of the active project — "
                            "no new message, no pending tasks to run.")
        else:
            cycle_reason = ("periodic triage with no active project and no "
                            "new message.")
    if cycle_reason is not None and deliberation_focus is None:
        no_msg_note = ""
        if not unread_messages:
            no_msg_note = (
                " There is NO new message from Jason in this cycle — do not "
                "infer or remember one. If a decision needs his words, "
                "retrieve them with search_jason_messages / "
                "read_jason_message."
            )
        user_content = (
            f"## Cycle dispatch\n"
            f"This cycle fired because: {cycle_reason}{no_msg_note}\n\n"
        ) + user_content

    if deliberation_focus is not None:
        user_content = (
            f"## Cycle focus\n"
            f"This cycle was dispatched to advance deliberation "
            f"{deliberation_focus['id']} ('{deliberation_focus['title']}', "
            f"phase={deliberation_focus['phase']}, "
            f"{deliberation_focus.get('entry_count', 0)} entries so far). "
            f"Reorient with journal_read first; advance the phase; end with "
            f"a journal_append carrying an honest delta_kind. If there is "
            f"genuinely nothing to add, a no_delta entry and decide "
            f"mode='idle_ack' is the correct outcome.\n\n"
        ) + user_content
    bs_output = None
    trajectory = ""
    cycle_failed = False
    try:
        bs_output, trajectory = brainstormer.run_brainstormer(
            user_content=user_content,
            context_tools=context_tool_dispatch,
            step_callback=step_callback,
            structural_mode=structural_mode,
            context_manifest=manifest if structural_mode else None,
        )
    except Exception as _e:
        cycle_failed = True
        _cs_error = f"{type(_e).__name__}: {_e}"[:500]
        raise
    finally:
        # Pop the per-cycle closures so a subsequent no-goal cycle doesn't
        # reuse a stale active_goal_id captured in this closure.
        brainstormer.tools.pop("scratchpad_write", None)
        brainstormer.tools.pop("scratchpad_append", None)
        brainstormer.tools.pop("trap_write", None)
        brainstormer.tools.pop("trap_query", None)
        brainstormer.tools.pop("query_failures", None)
        # Pop the structural-mode mutation tools so a subsequent non-
        # structural cycle can't accidentally pick them up via the runner's
        # tool dict. §1g item 7 structural-only gate.
        for _k in ("set_goal", "add_goal_edge",
                   "set_decomposition_status", "mark_goal_done",
                   "pause_goal", "update_goal_priority",
                   "confirm_task_dispatch", "retire_task"):
            brainstormer.tools.pop(_k, None)
        # Release a structural claim (if any) before the function returns.
        # Default ladder:
        #   exception or bs_output is None → 'needed'  (retry; see below)
        #   bs_output.terminal_status set  → use it (§19 item 2 piece 3:
        #     brainstormer-initiated terminal signal)
        #   otherwise                      → 'satisfied'
        # release_decomposition raises if the claim was lost mid-cycle;
        # catch and log so the cycle exit is always clean.
        #
        # The crash branch released 'failed' until 2026-08-22, which
        # conflated two different facts in one field: "the cycle died" and
        # "this goal cannot be decomposed as stated". Only the second is a
        # judgement, and only the second should stick — but the structural
        # dispatcher picks up 'needed' and nothing ever moves a goal off
        # 'failed', so a single transient API fault parked a goal forever.
        #
        # Observed live: goal_b042b18f (failure-memory Part 4) was chosen by
        # the system's own self-direction deliberation at 22:29, claimed by a
        # structural cycle at 22:38, and that cycle died on a double
        # empty-stream fault. The teardown wrote 'failed'. The goal stayed
        # active with an aspirational_orphan flag re-firing every cycle and
        # zero possibility of dispatch — locked out of the work it had just
        # chosen, by a fault that had nothing to do with the work.
        #
        # 'needed' is the honest release for a crash: the decomposition did
        # not happen, so it is still needed. 'failed' is now reachable only
        # through bs_output.terminal_status — the brainstormer explicitly
        # saying the goal is not decomposable as stated, which is the meaning
        # prompts/brainstormer.yaml documents.
        #
        # TRADEOFF: a goal that reliably crashes the cycle will now be
        # re-picked rather than parked, costing repeat calls. Accepted —
        # drift-flag cadence paces the retry, and a loud repeated failure is
        # worth more than a silent permanent park. Revisit with a per-goal
        # crash counter if it bites.
        if claim_goal_id is not None:
            if cycle_failed or bs_output is None:
                final_status = "needed"
            else:
                final_status = (
                    getattr(bs_output, "terminal_status", None) or "satisfied"
                )
            try:
                db.release_decomposition(claim_goal_id, cycle_id, final_status)
            except Exception as e:
                print(f"⚠️  release_decomposition({final_status}) failed: {e}")
        else:
            final_status = None

        # --- Post-cycle observables: insert one row into cycle_summary ---
        # Best-effort; never raises into the cycle path. Captures both
        # happy and failure cases (cycle_failed=True still writes a row
        # with error= populated). Records what brainstormer.cycle_metrics
        # accumulated during the run (max_pct_cap, steps_used, scout
        # fanout count, scout confidences) plus the scratchpad delta if
        # an active goal_id was bound.
        try:
            _cs_metrics = getattr(brainstormer, "cycle_metrics", {}) or {}
            _cs_confs = _cs_metrics.get("scout_confidences") or []
            _conf_weight = {"high": 3.0, "medium": 2.0, "low": 1.0}
            if _cs_confs:
                _avg = sum(_conf_weight.get(c, 0.0) for c in _cs_confs) / (
                    3.0 * len(_cs_confs)
                )
            else:
                _avg = None
            _cs_scratchpad_after = 0
            if active_goal_id:
                try:
                    _pad_after = db.get_scratchpad(active_goal_id)
                    if _pad_after and _pad_after.get("content"):
                        _cs_scratchpad_after = len(_pad_after["content"])
                except Exception:
                    pass
            _cs_scratchpad_delta = (
                _cs_scratchpad_after - _cs_scratchpad_before
                if active_goal_id else None
            )
            _cs_mode = (
                getattr(bs_output, "mode", None) if bs_output is not None else None
            )
            db.insert_cycle_summary(
                iteration=_cs_iteration,
                cycle_type=_cs_cycle_type,
                goal_id=(claim_goal_id if claim_goal_id is not None
                         else active_goal_id),
                cycle_id=cycle_id,
                root_task_id=_cs_root_task_id,
                wall_seconds=time.time() - _cs_start,
                steps_used=_cs_metrics.get("steps_used"),
                max_pct_80k=_cs_metrics.get("max_pct_cap"),
                spawn_scouts_count=_cs_metrics.get("spawn_scouts_count", 0),
                scout_avg_confidence=_avg,
                terminal_status=final_status if claim_goal_id else None,
                scratchpad_delta_chars=_cs_scratchpad_delta,
                mode=_cs_mode,
                error=_cs_error,
                soft_cap_tokens=_cs_metrics.get("soft_cap_tokens"),
                model=getattr(brainstormer, "model", None),
            )
        except Exception as _csx:
            print(f"⚠️  cycle_summary insert failed (non-fatal): "
                  f"{type(_csx).__name__}: {_csx}")

    if bs_output is None:
        print("⚠️  Brainstormer returned None.")
        time.sleep(IDLE_POLL_INTERVAL)
        return None

    print(f"🧠 Brainstormer decided: mode={bs_output.mode}")

    # Structural cycles skip the project/task handler — routing of the
    # terminal decide-mode (gated close, needs_human, or a LOUD refusal
    # for the project/task modes the lane can't actuate) lives in
    # _route_structural_terminal above.
    if claim_goal_id is not None:
        _route_structural_terminal(
            bs_output, db, matrix, worker_runner,
            reviewer_runner, loader, cycle_id=cycle_id,
        )
        return None

    # Dump per-step reasoning traces to log so K2.6's internal
    # deliberation is visible during debugging. DB persistence for
    # brainstormer reasoning is a separate design pass — for now this
    # at least keeps a record in the runtime log file.
    if getattr(brainstormer, "reasoning_history", None):
        for i, r in enumerate(brainstormer.reasoning_history, 1):
            if r:
                print(f"--- brainstormer reasoning [step {i}] "
                      f"({len(r)} chars) ---")
                print(r[:2000] + ("..." if len(r) > 2000 else ""))

    # --- Handle output ---
    # Determine root_id: use the actual root task, not the decomposition target
    root_id = root_task["id"] if root_task else None

    # If no project exists and brainstormer wants to create work, create a root first
    if root_id is None and bs_output.mode in ("decomposition", "worker_prompt"):
        root_goal = ""
        if unread_messages:
            root_goal = unread_messages[0].get("content", "New project")[:200]
        else:
            root_goal = bs_output.task_goal or bs_output.project_goal or "New project"

        root_id = make_id("task")
        try:
            # If the brainstormer named a goal for this project, honor it;
            # otherwise create_task routes to the sentinel goal (backfilled
            # later by run_goal_migration.py).
            db.create_task(
                root_id,
                goal=root_goal,
                domain="general",
                goal_id=getattr(bs_output, "goal_id", None),
            )
            db.update_task_status(root_id, "active")
            print(f"📝 Created new project: {root_goal[:60]}")
        except Exception as e:
            print(f"⚠️  Failed to create root task: {e}")
            return None

    # Resolve active_root for handler: if we auto-created a root above,
    # fetch it; otherwise use the original root_task.
    if root_id and (root_task is None or root_id != root_task.get("id")):
        try:
            active_root_for_handler = db.get_task(root_id)
        except Exception:
            active_root_for_handler = {"id": root_id, "goal": "", "status": "active"}
    else:
        active_root_for_handler = root_task

    result = handle_brainstormer_output(
        output=bs_output,
        db=db,
        matrix=matrix,
        worker_runner=worker_runner,
        reviewer_runner=reviewer_runner,
        loader=loader,
        active_root=active_root_for_handler,
    )

    return result


def _handle_cycle_result(result, active_root, db):
    """Post-handler behavior based on HandlerResult."""
    from agents import HandlerResult

    if result is None:
        return

    if result == HandlerResult.CREATED_WORK and active_root:
        print(f"[DEBUG] _handle_cycle_result: CREATED_WORK - resetting stuck_iterations")
        db.reset_stuck_iterations(active_root["id"])
    elif result == HandlerResult.SENT_MESSAGE:
        time.sleep(IDLE_POLL_INTERVAL)
    elif result == HandlerResult.PROJECT_COMPLETE:
        if active_root:
            try:
                db.update_task_status(active_root['id'], 'done')
            except Exception as e:
                print(f"⚠️  Failed to update task status: {e}")
    elif result == HandlerResult.SWITCHED:
        # Project switched — next iteration will pick up the new active root
        pass
    # NO_ACTION: continue immediately


def _structural_budget_allows(budget: dict, iteration: int) -> bool:
    """Rolling-window cap that lets structural cycles outrank task work
    (briefing §16.6) without starving it.

    Allows up to STRUCTURAL_MAX_PER_WINDOW structural dispatches per
    STRUCTURAL_WINDOW_ITERS iterations. `budget` is a mutable dict
    {"window_start": int, "count": int} owned by the caller; the window
    resets in place when the iteration crosses the window boundary.
    """
    if iteration - budget.get("window_start", 0) >= STRUCTURAL_WINDOW_ITERS:
        budget["window_start"] = iteration
        budget["count"] = 0
    return budget.get("count", 0) < STRUCTURAL_MAX_PER_WINDOW


def _boot_structural_drain(
    db, brainstormer, context_builder, loader, matrix,
    worker_runner, reviewer_runner, max_cycles: int,
) -> int:
    """Pre-loop structural pass: clear DAG debt (decomposition-needed and
    drift-flagged goals) before normal task servicing begins.

    This is what makes the system "start out in structural mode" — the §7
    construction-quality slice's stated first capability, which the main
    loop's idle-only P5 dispatch never delivered (structural was the
    lowest priority, so a system that booted onto an active project never
    reached it).

    Bounded by `max_cycles`: a structural cycle can mint new 'needed'
    children via recursive decomposition, so "drain until empty" could run
    indefinitely. Polls Matrix between cycles and bails the moment Jason
    sends a message, so he is never left waiting behind the drain.

    Returns the number of structural cycles dispatched.
    """
    if max_cycles <= 0:
        return 0
    ran = 0
    for i in range(max_cycles):
        # Respect Jason: pull any new messages into the DB and stop the
        # drain if something is waiting. Mirrors the main loop's poll.
        try:
            for msg in matrix.get_new_messages(timeout_ms=500):
                print(f"💬 Jason: {msg['content']}")
                db.save_message("jason", msg["content"])
        except Exception:
            pass
        try:
            if db.get_unread_messages():
                print("📨 Message arrived — ending boot structural drain, handing to main loop.")
                break
        except Exception:
            pass

        dispatched = _attempt_structural_cycle(
            db=db, brainstormer=brainstormer,
            context_builder=context_builder,
            loader=loader, matrix=matrix,
            worker_runner=worker_runner,
            reviewer_runner=reviewer_runner,
            iteration=-(i + 1),  # negative marks boot-drain cycle_ids
        )
        if not dispatched:
            break
        ran += 1

    if ran:
        print(f"🧬 Boot structural drain complete: {ran} structural cycle(s) dispatched.")
    else:
        print("🧬 Boot structural drain: no structural debt to clear.")
    return ran


IDLE_TRIAGE_PACE_S = int(os.getenv("LEVIATHAN_IDLE_TRIAGE_PACE_S", "900"))
_last_idle_triage_at = 0.0


def _attempt_idle_triage_cycle(
    db, brainstormer, context_builder, loader, matrix,
    worker_runner, reviewer_runner,
) -> bool:
    """The 'what should I do?' lane: a paced brainstormer cycle for when
    there is no project, no message, no structural debt and no deliberation.

    Sits last in the idle ladder — structural debt and active deliberations
    both outrank open-ended triage, and triage outranks sleeping.

    Paced by LEVIATHAN_IDLE_TRIAGE_PACE_S (default 900s, matching the
    deliberation lane) because the idle poll runs every 5s and an unpaced
    cycle here would be a hot loop burning the whole API budget on
    re-deciding the same thing. The pace is deliberately generous: this lane
    exists so a blank slate is not a dead end, not so the system churns.

    The cycle carries no root, no focus and no claim, so the brainstormer
    gets the plain dispatch banner ("periodic triage with no active project
    and no new message") and its full non-structural toolset — including
    resume_goal, which is registered outside the structural gate precisely
    so it is reachable here. From this cycle it can reopen a paused
    destination, open a deliberation, create a project, or idle_ack.

    Returns True iff a cycle was dispatched (caller should `continue`).
    """
    global _last_idle_triage_at
    now = time.time()
    if now - _last_idle_triage_at < IDLE_TRIAGE_PACE_S:
        return False
    _last_idle_triage_at = now
    print(f"\n{'='*50}")
    print(f"🧭 IDLE TRIAGE CYCLE | no project, no message, no structural "
          f"debt, no deliberation")
    print(f"{'='*50}")
    try:
        _run_brainstormer_cycle(
            brainstormer=brainstormer,
            context_builder=context_builder,
            db=db, loader=loader, matrix=matrix,
            worker_runner=worker_runner,
            reviewer_runner=reviewer_runner,
        )
    except Exception as e:
        # Never let triage take the loop down; the next window retries.
        print(f"⚠️  Idle triage cycle failed (non-fatal): "
              f"{type(e).__name__}: {e}")
    return True


def _attempt_structural_cycle(
    db, brainstormer, context_builder, loader, matrix,
    worker_runner, reviewer_runner, iteration: int,
) -> bool:
    """P5 dispatch: try to claim and run a structural cycle.

    Two candidate sources, tried in order (§1g item 4 trigger ranking
    places decomposition-needed above drift-flag):
      1. `get_goals_needing_decomposition` — goals explicitly marked
         decomposition_status='needed' by a previous cycle or a fresh
         seed. Direct claim via the existing CAS.
      2. `get_drift_flagged_goals` — goals the consolidator surfaced
         via aspirational-orphan / stalled-subtree detection. Marked
         decomposition_status='needed' just-in-time so the same claim
         machinery applies; the brainstormer reads the flag context in
         the structural-mode prompt to decide whether literal
         decomposition, rephrase, deletion, or downgrade is the right
         response (§1g item 5: "the flag is 'look here,' not 'do X.'").

    Returns True iff a structural cycle was dispatched (caller should
    `continue`). False means nothing was claimable and caller should
    fall through to whatever idle behavior it had.
    """
    cycle_id = f"cyc_{os.getpid()}_{iteration}_{int(time.time())}"

    # --- Source 1: decomposition-needed goals (existing path) ---
    candidates = db.get_goals_needing_decomposition()
    if candidates:
        goal = candidates[0]
        if db.claim_decomposition(goal["id"], cycle_id):
            print(f"\n{'='*50}")
            print(f"🧬 STRUCTURAL CYCLE (decomposition_needed) | "
                  f"goal={goal['id']} | cycle_id={cycle_id}")
            print(f"   → {goal['description'][:120]}")
            print(f"{'='*50}")
            _run_brainstormer_cycle(
                brainstormer=brainstormer,
                context_builder=context_builder,
                db=db, loader=loader, matrix=matrix,
                worker_runner=worker_runner,
                reviewer_runner=reviewer_runner,
                claim_goal_id=goal["id"],
                cycle_id=cycle_id,
            )
            return True
        # claim raced: fall through to flag-driven candidates (may pick
        # up a different goal this iteration instead of idling).

    # --- Source 2: drift-flagged goals ---
    flagged = db.get_drift_flagged_goals()
    if not flagged:
        return False

    # Flywheel damper (§55): skip goals whose unchanged flag set already
    # got a flag-driven inspection inside the cooldown. When every flagged
    # goal is damped, report "no structural debt" so the caller's
    # fallthrough — the deliberation lane, then idle — gets the slot
    # instead of the same no-op cycle re-running every iteration.
    goal = None
    for cand in flagged:
        if not _should_damp_flag_structural(db, cand):
            goal = cand
            break
    if goal is None:
        return False

    gid = goal["id"]
    # Mark 'needed' so the existing claim CAS fires. The consolidator
    # leaves drift flags in place across the marking — they auto-clear
    # next pass when the underlying condition stops holding (or stay if
    # the brainstormer's action didn't resolve them). The brainstormer
    # sees the flag info via the focus-drift section in context.
    try:
        # If the goal already happens to have decomposition_status set
        # (e.g. 'failed' from a previous cycle), set_decomposition_status
        # is the right path — it refuses to overwrite 'in_progress' but
        # accepts the 'failed'→'needed' transition cleanly.
        db.set_decomposition_status(gid, "needed")
    except Exception as e:
        print(f"⚠️  set_decomposition_status({gid}) failed: {e}")
        return False

    if not db.claim_decomposition(gid, cycle_id):
        # Race with a concurrent sweep or another structural cycle
        # (Stage-2+). Stage 1 is serial; this almost never fires.
        return False

    flag_types = goal.get("flag_types") or "?"
    print(f"\n{'='*50}")
    print(f"🚩 STRUCTURAL CYCLE (drift_flag: {flag_types}) | "
          f"goal={gid} | cycle_id={cycle_id}")
    print(f"   → {goal['description'][:120]}")
    print(f"{'='*50}")
    _run_brainstormer_cycle(
        brainstormer=brainstormer,
        context_builder=context_builder,
        db=db, loader=loader, matrix=matrix,
        worker_runner=worker_runner,
        reviewer_runner=reviewer_runner,
        claim_goal_id=gid,
        cycle_id=cycle_id,
    )
    return True


# How long an active deliberation must sit without a new journal entry
# before the idle-slot lane dispatches a continuation cycle for it. The
# pace is the §38.3 over-watching guard: a deliberation advances roughly
# once per window when the system is otherwise idle, not back-to-back
# every 5s poll. Entries written mid-cycle reset the clock naturally.
DELIBERATION_PACE_S = int(os.getenv("LEVIATHAN_DELIBERATION_PACE_S", "900"))


def _select_deliberation_to_advance(db, pace_s: int = None, now=None):
    """Pick which active deliberation (if any) should get an idle slot.

    Rule: the deliberation whose last journal entry (or creation, if it
    has no entries yet) is oldest — and only if that age exceeds the
    pace window. Returns the deliberation dict or None. Pure selection;
    dispatch happens in _attempt_deliberation_cycle.
    """
    from timeutil import age
    if pace_s is None:
        pace_s = DELIBERATION_PACE_S
    try:
        active = db.get_active_deliberations()
    except Exception as e:
        print(f"⚠️  deliberation selection read failed (non-fatal): {e}")
        return []  # falsy, same as None for callers
    if not active:
        return None

    def _staleness(d):
        anchor = d.get("last_entry_at") or d.get("created_at")
        if not anchor:
            return float("inf")
        try:
            return age(anchor, now).total_seconds()
        except Exception:
            return 0.0

    candidate = max(active, key=_staleness)
    if _staleness(candidate) < pace_s:
        return None
    return candidate


def _attempt_deliberation_cycle(
    db, brainstormer, context_builder, loader, matrix,
    worker_runner, reviewer_runner, root_task=None,
) -> bool:
    """Idle-slot deliberation lane (DELIBERATION_SPEC §7, minimal form).

    Sits BELOW structural dispatch in both idle paths: structural debt
    outranks deliberation (§16.6 spirit), and deliberation outranks
    sleeping. Without this lane a deliberation only advances inside
    cycles that fire for other reasons — and the two idle paths fire
    none, so "think about it overnight" would park exactly like the
    §49 idle-stall. Paced by DELIBERATION_PACE_S so an idle day is a
    steady chain of thinking cycles, not a 5s-poll hot loop.

    Returns True iff a continuation cycle was dispatched (caller should
    `continue`); False means no active deliberation wants a slot.
    """
    delib = _select_deliberation_to_advance(db)
    if not delib:
        return False
    print(f"\n{'='*50}")
    print(f"📓 DELIBERATION CYCLE | {delib['id']} ('{delib['title'][:60]}') | "
          f"phase={delib['phase']} | entries={delib.get('entry_count', 0)}")
    print(f"{'='*50}")
    result = _run_brainstormer_cycle(
        brainstormer=brainstormer,
        context_builder=context_builder,
        db=db, loader=loader, matrix=matrix,
        worker_runner=worker_runner,
        reviewer_runner=reviewer_runner,
        root_task=root_task,
        deliberation_focus=delib,
    )
    _handle_cycle_result(result, root_task, db)
    return True


# =====================================================================
# Tool Factories
# =====================================================================

def _make_promotion_tools(ledger, loader, db, matrix, brainstormer):
    """Build the request_promotion / confirm_change / restart_watchdog tools.

    These give the brainstormer a sanctioned deploy-and-confirm loop for its
    own self-modifications (PROMOTE_CONFIRM_MVP_SPEC), replacing the diff-
    guessing + reach-for-restart pattern that took the pipeline down in 537173.
    """
    def _loaded_hash_fn(target_path: str):
        # Prompts resolve via the in-memory loader hash; code targets resolve
        # via the ledger's boot snapshot (Phase-2 confirm-on-boot).
        role = _role_for_target(target_path)
        if role is None:
            return ledger.boot_snapshot_hash(target_path)
        return loader.get_loaded_hash(role)

    def _request_promotion(path: str, reason: str) -> str:
        cycle = getattr(brainstormer, "current_cycle_id", None)
        try:
            rec = ledger.request_promotion(path, reason, created_by_cycle=cycle)
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
        return json.dumps(rec)

    def _confirm_change(change_id: str) -> str:
        try:
            return json.dumps(ledger.confirm_change(change_id, loaded_hash_fn=_loaded_hash_fn))
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})

    def _restart_watchdog() -> str:
        def _notify(msg: str):
            try:
                safe_matrix_send(matrix, msg)
            except Exception:
                pass
            try:
                db.save_message("system", msg)
            except Exception:
                pass
        try:
            res = restart_watchdog(
                ledger,
                heartbeat_age_fn=lambda: db.get_heartbeat_age_seconds("watchdog"),
                notify=_notify,
            )
            return json.dumps(res)
        except Exception as e:
            return json.dumps({"ok": False, "reason": f"{type(e).__name__}: {e}"})

    return {
        "request_promotion": _request_promotion,
        "confirm_change": _confirm_change,
        "restart_watchdog": _restart_watchdog,
    }


def _goal_creation_gate_mode() -> str:
    """Creation-side forcing-function knob — see db.goal_creation_gate_mode."""
    from db import goal_creation_gate_mode
    return goal_creation_gate_mode()


def _parse_done_condition(done_condition):
    """Parse the model-supplied done_condition JSON string; None passes
    through. Returns a dict or raises ValueError with a correctable message.
    Delegates to db.parse_done_condition — the same parser the
    reclassification gate uses, so "parseable" means one thing (#20)."""
    from db import parse_done_condition
    return parse_done_condition(done_condition,
                                field_name="goal_done_condition")


def _goal_creation_gate_error(kind, done_condition):
    """GROUNDING creation-side forcing function. Returns an error-observation
    JSON string when the declaration is missing/invalid under 'enforce',
    None when creation may proceed. 'warn' logs and proceeds; 'off' skips."""
    import json
    mode = _goal_creation_gate_mode()
    if mode == "off":
        return None
    problem = None
    if kind not in ("destination", "direction"):
        problem = (
            "set_goal now requires goal_kind: 'destination' (a deliverable — "
            "closable once, on evidence) or 'direction' (standing — tracked, "
            "never closable). Which is this goal?"
        )
    elif kind == "destination":
        try:
            dc = _parse_done_condition(done_condition)
        except ValueError as e:
            problem = str(e)
        else:
            if dc is None:
                problem = (
                    "A destination declares its observable at creation — the "
                    "one moment the declaration can't be back-fitted to "
                    "whatever exists later. Provide goal_done_condition as "
                    'JSON: any of "files" (paths that will exist), "tables" '
                    '(DB tables that will exist), "min_done_tasks" (int). '
                    "If nothing checkable will exist, reconsider: is this a "
                    "direction?"
                )
    if problem is None:
        return None
    if mode == "warn":
        print(f"⚠️  [CREATION_GATE:warn] would refuse set_goal: {problem[:120]}")
        return None
    return json.dumps({"error": problem})


def _sql_is_readonly_allowed(sql: str) -> bool:
    """Read-only SQL validator for the database_query tools (§57 cheap-fix:
    618486 burned ~15 steps/deliberation re-discovering the schema because
    PRAGMA table_info was rejected). Allows SELECT plus the read-only
    introspection PRAGMAs; everything else stays out."""
    import re
    s = sql.strip()
    if s.upper().startswith("SELECT"):
        return True
    return re.match(
        r"(?i)^\s*PRAGMA\s+"
        r"(table_info|table_xinfo|table_list|index_list|index_info"
        r"|database_list|foreign_key_list)\s*\(",
        s,
    ) is not None


def _make_db_query_tool(db):
    """Create a database_query tool callable for the brainstormer."""
    def query_tool(sql: str) -> str:
        import json
        sql = sql.strip()
        if not _sql_is_readonly_allowed(sql):
            return json.dumps({
                "error": "Only SELECT queries (and read-only PRAGMA "
                         "table_info/table_list/index_list/foreign_key_list) "
                         "are allowed.",
            })
        try:
            with db._get_connection() as conn:
                cursor = conn.execute(sql)
                rows = [dict(row) for row in cursor.fetchall()]
                # Truncate if too many results
                if len(rows) > 20:
                    return json.dumps({
                        "results": rows[:20],
                        "truncated": True,
                        "total": len(rows),
                    })
                return json.dumps({"results": rows})
        except Exception as e:
            return json.dumps({"error": str(e)})
    return query_tool


def _make_search_jason_tool(db):
    """Forensic FTS5 search over Jason's incoming messages.

    Last-resort fallback when the consolidator/retrieval pipeline missed
    something Jason said. Returns id + created_at + snippet (no full
    content); follow up with read_jason_message for the full text in
    conversational context. See briefing §5.5 #8.
    """
    def search_tool(query: str) -> str:
        import json
        if not query or not query.strip():
            return json.dumps({"error": "Empty query."})
        try:
            rows = db.search_jason_messages(query, limit=20)
            return json.dumps({
                "results": rows,
                "count": len(rows),
                "hint": "Use read_jason_message(message_id) to fetch the full "
                        "message in conversational context.",
            })
        except Exception as e:
            return json.dumps({"error": str(e)})
    return search_tool


def _make_read_jason_tool(db):
    """Read one message by id plus the ±N surrounding messages (any
    sender) so the brainstormer reads it in conversational context.
    Companion to search_jason_messages. See briefing §5.5 #8.
    """
    def read_tool(message_id: int, context_window: int = 2) -> str:
        import json
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return json.dumps({"error": "message_id must be an integer."})
        try:
            result = db.read_jason_message(mid, context_window=context_window)
            if result is None:
                return json.dumps({"error": f"No message with id={mid}."})
            return json.dumps(result, default=str)
        except Exception as e:
            return json.dumps({"error": str(e)})
    return read_tool


def _make_set_timezone_tool(db):
    """Update Jason's live timezone (message/work-timing spec Part 3).

    Wraps the already-built, zoneinfo-validated db.set_jason_timezone (Part 1).
    The brainstormer calls this when Jason mentions travel/location; the tool
    stays pure (DB write + validation) and returns the new local time so the
    agent can confirm the change back conversationally ("Switched to Tokyo
    time — 11pm there now"). The confirm-back itself is a separate matrix_send,
    driven by the prompt, so the agent owns the phrasing.
    """
    def set_timezone_tool(timezone: str) -> str:
        import json
        from timeutil import now_utc, to_local, format_clock
        tz = (timezone or "").strip()
        previous = db.get_jason_timezone()
        if not tz:
            return json.dumps({
                "ok": False,
                "error": "set_jason_timezone requires an IANA timezone name.",
                "timezone_unchanged": previous,
            })
        if not db.set_jason_timezone(tz):
            return json.dumps({
                "ok": False,
                "error": (
                    f"'{tz}' is not a valid IANA timezone name and was rejected. "
                    "Use full IANA names like 'America/Los_Angeles', 'Asia/Tokyo', "
                    "'America/New_York', or 'Europe/London' — not abbreviations "
                    "('PST') or place names ('California')."
                ),
                "timezone_unchanged": previous,
            })
        # Compute the current local time in the new zone for the confirm-back.
        try:
            local = to_local(now_utc(), tz)
            local_time = (
                f"{local.strftime('%A')} {format_clock(local)} "
                f"{local.strftime('%Z') or tz}"
            )
        except Exception:
            local_time = None
        return json.dumps({
            "ok": True,
            "timezone": tz,
            "previous_timezone": previous,
            "changed": tz != previous,
            "local_time": local_time,
            "hint": (
                "Confirm this back to Jason with matrix_send, mentioning the "
                "local time there now (e.g. 'Switched to Tokyo time — 11pm "
                "there now')."
            ),
        })
    return set_timezone_tool


def _make_get_current_time_tool(db):
    """Fresh mid-cycle clock read (message/work-timing spec Part 4).

    The Work-timing context section is stamped once at cycle start, but a
    brainstormer cycle runs 60–90 min, so any "now"/"Xm ago" in it is stale by
    cycle end. This tool is the live read: current local + UTC time in Jason's
    timezone, plus the agent's own footprint (cycle elapsed, walltime
    remaining, time since it last replied to Jason). No args.
    """
    def get_current_time_tool() -> str:
        import json
        from timeutil import (
            now_utc, to_local, age, humanize_age, humanize_duration, format_clock,
        )

        now = now_utc()
        tz = db.get_jason_timezone()
        local = to_local(now, tz)
        out = {
            "local_time": (
                f"{local.strftime('%A %Y-%m-%d')}, "
                f"{format_clock(local)} {local.strftime('%Z') or tz}"
            ),
            "utc": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
            "timezone": tz,
        }

        elapsed = _cycle_elapsed()
        out["cycle_elapsed"] = humanize_duration(elapsed) if elapsed is not None else None

        remaining = _walltime_remaining()
        out["walltime_remaining"] = (
            humanize_duration(remaining) if remaining is not None else None
        )

        try:
            last_reply = db.get_last_message_time(sender="system")
            out["since_last_reply_to_jason"] = (
                humanize_age(age(last_reply, now)) if last_reply else "never"
            )
        except Exception as e:
            out["since_last_reply_to_jason"] = None
            out["warning"] = f"last-reply lookup failed: {e}"

        return json.dumps(out)
    return get_current_time_tool


# ── Conclude-time delivery (GOAL_DAG_REVIEW D2) ─────────────────────────────
#
# A concluded deliberation carries an obligation: the answer has to reach
# Jason. Until 2026-08-13 that obligation lived in a *hint* telling the model
# to matrix_send a summary — and job 631401 showed what that is worth: the
# conclude landed on brainstormer step 40/40, no steps remained, the system
# went straight to busy, and Jason read the report out of the database two
# days later. Under strict-priority scheduling with a single active project,
# anything parked on "a later idle cycle will do it" can starve unboundedly.
#
# The rule this encodes (GROUNDING Law 5, extended): a terminal state's
# obligations actuate AT the terminal, not at some later cycle's discretion.
# Delivery is now part of the conclude actuator itself.
#
# It deliberately routes through locutus.deliver() WITH the salience gate
# live rather than bypassing it like the #7 report does. Deliberations are
# opened by machinery as well as by Jason — done-gate post-mortems,
# reactivation post-mortems, direction_unserved — and those concluding is
# exactly the internal housekeeping the §57 altitude contract exists to keep
# away from him. The gate makes that discrimination mechanically, which is
# what the old hint was asking the model to do by judgment. A refusal is NOT
# silent loss: it comes back in the tool result with the matched markers, so
# a model with steps left can re-express at Jason's altitude.

CONCLUDE_LEAD_CHARS = int(os.environ.get("LEVIATHAN_CONCLUDE_LEAD_CHARS", "900"))


def _with_reclass(out: dict, reclass_result) -> dict:
    """Attach the kind_reclassification outcome to a conclude result.

    One definition shared by every conclude return path — D2 added three
    more, and a reclassification silently missing from one of them would be
    the phantom-actuator shape the payload was built to prevent."""
    if reclass_result is None:
        return out
    if reclass_result.get("ok"):
        out["kind_reclassification"] = {
            "applied": True,
            "goal_id": reclass_result["goal_id"],
            "from_kind": reclass_result["from_kind"],
            "to_kind": reclass_result["to_kind"],
            "swept_flags": reclass_result.get("swept_flags"),
        }
    else:
        # Only the knob-off refusal reaches here (every other refusal
        # blocked the conclude). Loud, not silent.
        out["kind_reclassification"] = {
            "applied": False,
            "error": reclass_result.get("error"),
        }
    return out


def conclude_delivery_enabled() -> bool:
    """Knob for conclude-time delivery (on|off, default on). Read per-call so
    a live flip takes effect without a restart (salience_gate_mode
    discipline)."""
    return os.environ.get(
        "LEVIATHAN_CONCLUDE_DELIVERY", "on").strip().lower() != "off"


def _conclusion_lead(title: str, report: str, cap: int = None) -> str:
    """The Matrix-facing lead for a concluded deliberation: title + the head
    of the report, cut at a paragraph boundary where one exists.

    Deterministic on purpose — no model call inside a tool. Reports written
    to the seeded spec lead with the recommendation, so the head IS the
    answer; the full text stays queryable."""
    cap = CONCLUDE_LEAD_CHARS if cap is None else cap
    body = (report or "").strip()
    truncated = False
    if len(body) > cap:
        cut = body[:cap]
        boundary = cut.rfind("\n\n")
        if boundary > cap // 3:
            body = cut[:boundary].rstrip()
        else:
            body = cut.rstrip() + " …"
        truncated = True
    lead = f"📋 Concluded: {title}\n\n{body}"
    if truncated:
        lead += "\n\n(Lead only — the full report is stored with the deliberation.)"
    return lead


def _deliver_conclusion(db, matrix, title: str, report: str) -> dict:
    """Hand a concluded deliberation's summary to Locutus in the same call.

    Best-effort by contract: the conclude has already been written, and no
    delivery fault may undo or fail it. Returns a dict describing what
    happened so the tool result can tell the model whether Jason has it.
    """
    try:
        result = locutus.deliver(db, matrix, _conclusion_lead(title, report),
                                 urgency="routine")
    except Exception as e:
        print(f"⚠️  [CONCLUDE_DELIVERY] failed (conclusion stands): "
              f"{type(e).__name__}: {e}")
        return {"attempted": True, "outcome": "error", "error": str(e)}

    if result.get("refused"):
        print(f"⛔ [CONCLUDE_DELIVERY] summary refused by the salience gate "
              f"({result.get('refused')}; matched: "
              f"{', '.join(result.get('matched') or [])})")
        return {"attempted": True, "outcome": "refused",
                "reason": result.get("refused"),
                "matched": result.get("matched") or []}
    if result.get("sent"):
        print("📤 [CONCLUDE_DELIVERY] summary delivered to Jason.")
        return {"attempted": True, "outcome": "sent"}
    if result.get("held"):
        print(f"📥 [CONCLUDE_DELIVERY] summary held in the living draft "
              f"({result.get('reason')}).")
        return {"attempted": True, "outcome": "held",
                "reason": result.get("reason")}
    return {"attempted": True, "outcome": "unknown", "raw": result}


def _make_deliberation_tools(db, brainstormer, matrix=None) -> dict:
    """Extended-deliberation tools (DELIBERATION_SPEC Part 2).

    Stable closures over db + the brainstormer (for cycle provenance via
    current_cycle_id, same after-construction pattern as spawn_scouts).
    Installed on the base tools — available in every cycle, because
    continuing an active deliberation is a valid use of an idle/assessment
    cycle and that is what makes multi-cycle continuation happen without
    new scheduler machinery.

    The journal is append-only and unbounded in total; the per-entry cap
    keeps a single entry from becoming a raw-evidence dump (the journal
    holds thinking, scouts/bash hold evidence). The consecutive-no-delta
    warning is the mechanical progress sense: the model gets told, as an
    observation, when its last three entries added nothing.
    """
    import json

    DELIBERATION_ACTIVE_CAP = 2
    JOURNAL_ENTRY_CHAR_CAP = 6000
    NO_DELTA_PIVOT_THRESHOLD = 3
    DEDUP_WINDOW_H = int(os.environ.get("LEVIATHAN_DELIB_DEDUP_WINDOW_H", "72"))

    # Words too common to carry topic identity for the dedup similarity
    # check. Deliberation titles/questions are short; without this, "what
    # should our goals be" matches everything phrased as a question.
    _DEDUP_STOPWORDS = frozenset(
        "the and for our what should are was were with that this from have "
        "has had you your they them will would could can may might been "
        "being how when where which who whom why not all any into over "
        "about rest next few more most some".split()
    )

    def _dedup_tokens(s: str) -> set:
        s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower().replace("_", " "))
        return {w.rstrip("s") for w in s.split()
                if len(w) >= 3 and w not in _DEDUP_STOPWORDS}

    def _dedup_similar(a: str, b: str, threshold: float) -> bool:
        ta, tb = _dedup_tokens(a), _dedup_tokens(b)
        if not ta or not tb:
            return False
        return len(ta & tb) / len(ta | tb) >= threshold

    def _find_duplicate(title: str, question: str, candidates: list) -> dict:
        # Titles need the higher bar: they are 3-4 tokens and often share a
        # year token, so 0.5 would collide e.g. "Fall 2026 goals" with
        # "Summer 2026 goals". Questions are longer and topic-specific.
        for d in candidates:
            if (_dedup_similar(title, d["title"], 0.6)
                    or _dedup_similar(question, d["question"], 0.5)):
                return d
        return None

    def _cycle():
        return getattr(brainstormer, "current_cycle_id", None)

    def start_deliberation(title: str, question: str, goal_id=None) -> str:
        if not (title or "").strip() or not (question or "").strip():
            return json.dumps({
                "error": "start_deliberation requires both a title and the "
                         "question being deliberated."})
        # Dedup gates run BEFORE the cap check: when the actives ARE the
        # duplicates, a cap error ("conclude one before starting another")
        # invites conclude-then-restart churn on the same question.
        active = db.get_active_deliberations()
        dup = _find_duplicate(title, question, active)
        if dup is not None:
            return json.dumps({
                "error": "duplicate of an ACTIVE deliberation — not created.",
                "existing": {"id": dup["id"], "title": dup["title"],
                             "phase": dup["phase"],
                             "entry_count": dup.get("entry_count")},
                "hint": "This question is already being deliberated. Reorient "
                        f"with journal_read('{dup['id']}') and advance it; "
                        "conclude it when the question is answered.",
            })
        concluded = db.get_recently_concluded_deliberations(DEDUP_WINDOW_H)
        dup = _find_duplicate(title, question, concluded)
        if dup is not None:
            report = dup.get("report") or ""
            return json.dumps({
                "error": "this question was already deliberated and concluded "
                         "— not created.",
                "existing": {"id": dup["id"], "title": dup["title"],
                             "concluded_at": dup["concluded_at"]},
                "report_snippet": report[:400],
                "hint": "The report already exists — do not redo the thinking. "
                        "Read the full report/journal via journal_read or "
                        "database_query. Start a new deliberation only for a "
                        "genuinely different question, and make the title say "
                        "how it differs.",
            })
        if len(active) >= DELIBERATION_ACTIVE_CAP:
            return json.dumps({
                "error": f"active-deliberation cap ({DELIBERATION_ACTIVE_CAP}) "
                         "reached. Conclude one before starting another.",
                "active": [
                    {"id": d["id"], "title": d["title"], "phase": d["phase"]}
                    for d in active
                ],
            })
        gid = (goal_id or "").strip() or None
        if gid and db.get_goal(gid) is None:
            return json.dumps({"error": f"no such goal: {gid}"})
        try:
            delib_id = db.create_deliberation(title.strip(), question.strip(), gid)
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
        return json.dumps({
            "ok": True, "deliberation_id": delib_id, "phase": "diverge",
            "hint": "Open the journal with a first entry framing the question "
                    "and at least two genuinely different candidate framings "
                    "before moving to research.",
        })

    def journal_append(deliberation_id: str, content: str,
                       delta_kind: str, delta=None) -> str:
        if not (content or "").strip():
            return json.dumps({"error": "journal_append requires content."})
        if len(content) > JOURNAL_ENTRY_CHAR_CAP:
            return json.dumps({
                "error": "journal entry cap exceeded",
                "chars": len(content), "cap": JOURNAL_ENTRY_CHAR_CAP,
                "hint": "split into multiple entries; the journal is "
                        "unbounded in total, but one entry should be one "
                        "coherent unit of thinking, not a raw dump.",
            })
        try:
            entry_id = db.append_journal_entry(
                deliberation_id, content, (delta_kind or "").strip(),
                delta=(delta or "").strip() or None, cycle_id=_cycle(),
            )
        except ValueError as e:
            return json.dumps({
                "error": str(e),
                "valid_delta_kinds": ["new_evidence", "new_option",
                                      "killed_option", "confidence_shift",
                                      "synthesis", "no_delta"],
            })
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
        out = {
            "ok": True, "entry_id": entry_id,
            "entry_count": db.count_journal_entries(deliberation_id),
            "consecutive_no_delta": db.count_consecutive_no_delta(deliberation_id),
        }
        if out["consecutive_no_delta"] >= NO_DELTA_PIVOT_THRESHOLD:
            out["warning"] = (
                f"{out['consecutive_no_delta']} consecutive entries added "
                "nothing. Stop continuing on the current line: either shift "
                "vantage (set_deliberation_phase to 'adversarial' and argue "
                "against your leading option, or scout a framing from a "
                "different discipline) or converge and conclude."
            )
        return json.dumps(out)

    def journal_read(deliberation_id: str, last_n=5) -> str:
        delib = db.get_deliberation(deliberation_id)
        if delib is None:
            return json.dumps({"error": f"no such deliberation: {deliberation_id}"})
        try:
            n = int(last_n) if last_n is not None else 5
        except (TypeError, ValueError):
            n = 5
        entries = db.get_journal_entries(deliberation_id, last_n=n)
        return json.dumps({
            "deliberation_id": deliberation_id,
            "title": delib["title"], "question": delib["question"],
            "status": delib["status"], "phase": delib["phase"],
            "total_entries": db.count_journal_entries(deliberation_id),
            "entries": entries,
        }, default=str)

    def journal_search(query: str, deliberation_id=None) -> str:
        if not (query or "").strip():
            return json.dumps({"error": "Empty query."})
        rows = db.search_journal(
            query, deliberation_id=(deliberation_id or "").strip() or None
        )
        return json.dumps({
            "results": rows, "count": len(rows),
            "hint": "Use journal_read(deliberation_id) for entries in full.",
        }, default=str)

    def set_deliberation_phase(deliberation_id: str, phase: str) -> str:
        p = (phase or "").strip()
        try:
            changed = db.set_deliberation_phase(deliberation_id, p)
        except ValueError as e:
            return json.dumps({
                "error": str(e),
                "valid_phases": ["diverge", "research", "adversarial",
                                 "converge"],
            })
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
        if not changed:
            return json.dumps({
                "ok": False, "changed": False,
                "error": f"no active deliberation with id {deliberation_id} "
                         "(unknown id, or already concluded).",
            })
        return json.dumps({
            "ok": True, "deliberation_id": deliberation_id, "phase": p,
            "hint": "Record why the phase moved in a journal_append so the "
                    "transition is legible later.",
        })

    def conclude_deliberation(deliberation_id: str, report: str,
                              kind_reclassification=None) -> str:
        if not (report or "").strip():
            return json.dumps({
                "error": "conclude_deliberation requires the report. If "
                         "abandoning, the report should say so and why — "
                         "abandonment is a concluded deliberation whose "
                         "report explains it.",
            })

        # KIND_RECLASSIFICATION_SPEC §5: the system's ONLY route to
        # goals.kind is a deliberation's conclusion — this payload. It is
        # applied BEFORE the conclude and a refused payload refuses the
        # whole conclude: concluding anyway with the payload dropped would
        # be a phantom actuator (F4 shape — the model believes it retyped
        # the goal; nothing happened), and a concluded deliberation can
        # never be re-concluded to fix it. The knob-off case is the one
        # exception: the operator disabled the path deliberately, so the
        # conclude proceeds with a loud NOT-applied note in the result.
        reclass_result = None
        if kind_reclassification is not None:
            kr = (kind_reclassification
                  if isinstance(kind_reclassification, dict)
                  else kind_reclassification.model_dump())
            delib = db.get_deliberation(deliberation_id)
            if delib is None or delib["status"] != "active":
                return json.dumps({
                    "ok": False, "changed": False,
                    "error": f"no active deliberation with id "
                             f"{deliberation_id} (unknown id, or already "
                             f"concluded).",
                })
            try:
                reclass_result = db.reclassify_goal_kind(
                    goal_id=(kr.get("goal_id") or "").strip(),
                    to_kind=(kr.get("to_kind") or "").strip(),
                    reason=(kr.get("reason") or "").strip(),
                    evidence=report,
                    source=f"deliberation:{deliberation_id}",
                    done_condition=kr.get("done_condition"),
                )
            except ValueError as e:
                reclass_result = {"ok": False, "error": str(e)}
            except Exception as e:
                reclass_result = {"ok": False,
                                  "error": f"{type(e).__name__}: {e}"}
            from db import kind_reclass_enabled
            knob_off = not kind_reclass_enabled()
            if not reclass_result["ok"] and not knob_off:
                return json.dumps({
                    "ok": False, "changed": False,
                    "error": "kind_reclassification refused — NOT concluded: "
                             + (reclass_result.get("error") or ""),
                    "hint": "Fix the payload (goal_id / to_kind / reason; "
                            "direction→destination also needs "
                            "done_condition) and conclude again, or "
                            "conclude without the payload if the "
                            "reclassification no longer follows from the "
                            "report.",
                })

        try:
            changed = db.conclude_deliberation(deliberation_id, report)
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
        if not changed:
            out = {
                "ok": False, "changed": False,
                "error": f"no active deliberation with id {deliberation_id} "
                         "(unknown id, or already concluded).",
            }
            if reclass_result is not None and reclass_result.get("ok"):
                # Shouldn't happen (active status was checked before the
                # reclassify) — but if it does, say so: the kind change IS
                # written and its transition row stands.
                out["kind_reclassification"] = {
                    "applied": True,
                    "goal_id": reclass_result["goal_id"],
                    "from_kind": reclass_result["from_kind"],
                    "to_kind": reclass_result["to_kind"],
                }
            return json.dumps(out)
        # ── D2: deliver the conclusion NOW, in this call (see the module
        # comment above _make_deliberation_tools). Only when a matrix is
        # wired and the knob is on; otherwise fall through to the legacy
        # hint ladder, which asks the model to send.
        delivery = None
        if matrix is not None and conclude_delivery_enabled():
            delib_row = None
            try:
                delib_row = db.get_deliberation(deliberation_id)
            except Exception:
                pass
            title = (delib_row or {}).get("title") or deliberation_id
            delivery = _deliver_conclusion(db, matrix, title, report)

        if delivery is not None and delivery.get("outcome") == "sent":
            out = {
                "ok": True, "deliberation_id": deliberation_id,
                "status": "concluded", "report_chars": len(report),
                "delivered": delivery,
                "hint": ("The conclusion summary was ALREADY delivered to "
                         "Jason as part of this call. Do NOT matrix_send "
                         "another summary of it — that would be the "
                         "duplicate-report shape. The full report stays "
                         "readable via database_query on deliberations."),
            }
            return json.dumps(_with_reclass(out, reclass_result))
        if delivery is not None and delivery.get("outcome") == "held":
            out = {
                "ok": True, "deliberation_id": deliberation_id,
                "status": "concluded", "report_chars": len(report),
                "delivered": delivery,
                "hint": ("The conclusion summary is queued in the living "
                         "draft and delivers on its own when the send door "
                         "opens (or the moment Jason messages). Do NOT "
                         "matrix_send another copy. Use "
                         "read_pending_draft / rewrite_pending_draft if it "
                         "needs refining before it goes."),
            }
            return json.dumps(_with_reclass(out, reclass_result))
        if (delivery is not None and delivery.get("outcome") == "refused"
                and delivery.get("reason") == "project_shorthand"):
            # Not noise: a conclusion Jason may need, written in references
            # he would have to look up. It needs a rewrite, not silence.
            out = {
                "ok": True, "deliberation_id": deliberation_id,
                "status": "concluded", "report_chars": len(report),
                "delivered": delivery,
                "hint": ("The conclusion was NOT delivered: its summary leans "
                         "on internal references Jason would have to look up "
                         "(" + ", ".join(delivery.get("matched") or [])
                         + "). If it is something he needs, write him a short "
                         "summary in ordinary words — the recommendation, "
                         "what it means for him, any question only he can "
                         "answer — and matrix_send that. The full report "
                         "stays readable via database_query."),
            }
            return json.dumps(_with_reclass(out, reclass_result))
        if delivery is not None and delivery.get("outcome") == "refused":
            out = {
                "ok": True, "deliberation_id": deliberation_id,
                "status": "concluded", "report_chars": len(report),
                "delivered": delivery,
                "hint": ("The conclusion was NOT delivered: its summary read "
                         "as internal housekeeping under the §57 altitude "
                         "contract (matched: "
                         + ", ".join(delivery.get("matched") or [])
                         + "). If this conclusion is genuinely something "
                         "Jason needs, re-express what it MEANS for him — "
                         "the decision, the outcome, the risk — without the "
                         "internal mechanics, and matrix_send that. If it is "
                         "ops housekeeping (a post-mortem, a cleanup "
                         "conclusion), it correctly stays internal and the "
                         "report remains queryable."),
            }
            return json.dumps(_with_reclass(out, reclass_result))

        # §57 cheap-fix: this hint used to be unconditional and louder than
        # the model's own salience judgment — 618486 sent three structurally
        # identical post-mortem summaries in ~20 minutes, the third over the
        # planner's explicit "might be noise" reasoning, "however, the system
        # hint explicitly suggests it". When a summary just went out (another
        # conclude within the window) or a held draft is already queued, the
        # hint now says the opposite. Reached when mechanical delivery is
        # off/unavailable, or errored — the model is the fallback path.
        hint = ("Send Jason a short summary via matrix_send — lead with "
                "the recommendation, name the options you held in "
                "competition and why the losers lost, end with the open "
                "questions only he can answer. The full report stays "
                "readable via database_query on deliberations.")
        try:
            recent = db.count_recently_concluded_deliberations(
                window_minutes=30, exclude_id=deliberation_id)
        except Exception:
            recent = 0
        held = None
        try:
            held = db.get_pending_draft_meta()
        except Exception:
            pass
        if held:
            hint = ("A held outbound draft already exists and delivers as "
                    "one message when the door opens. Do NOT matrix_send a "
                    "summary of this conclusion unless it adds something "
                    "materially new for Jason beyond what is already queued. "
                    "The full report stays readable via database_query.")
        elif recent > 0:
            hint = (f"{recent} other deliberation(s) concluded within the "
                    f"last 30 minutes — a summary likely just reached Jason. "
                    f"Do NOT send another structurally-similar message; only "
                    f"send if this conclusion changes what he should know or "
                    f"do. Internal housekeeping (post-mortems, cleanup "
                    f"conclusions) never sends. The full report stays "
                    f"readable via database_query.")
        out = {
            "ok": True, "deliberation_id": deliberation_id,
            "status": "concluded", "report_chars": len(report),
            "hint": hint,
        }
        if delivery is not None:
            # error / unknown outcomes land here: say so rather than let the
            # result imply Jason was reached.
            out["delivered"] = delivery
        return json.dumps(_with_reclass(out, reclass_result))

    return {
        "start_deliberation": start_deliberation,
        "journal_append": journal_append,
        "journal_read": journal_read,
        "journal_search": journal_search,
        "set_deliberation_phase": set_deliberation_phase,
        "conclude_deliberation": conclude_deliberation,
    }


def _matrix_send_tool(matrix, db, msg: str) -> str:
    """Matrix send tool for brainstormer's explore phase.

    Routes through Locutus's send door (LOCUTUS_SPEC Phase 1): sends now if the
    door is open, else stashes into the living draft for delivery when quiet
    hours end. A held message is not a failure — the result says so.
    """
    import json
    if not msg or not msg.strip():
        return json.dumps({"error": "Empty message."})
    try:
        return json.dumps(locutus.deliver(db, matrix, msg, urgency="routine"))
    except Exception as e:
        return json.dumps({"error": str(e)})


def _make_scout_recall_tool(db):
    """Stateless recall for knowledge scouts.

    Same FTS5 search as ContextTools.recall but with no manifest mutation —
    the scout has its own throwaway context and doesn't share the parent's
    "Recalled memories" section. Returns the same JSON shape the parent's
    recall does so the model's prior on what to do with the result carries
    over.
    """
    def scout_recall(query: str) -> str:
        import json
        if not query or not query.strip():
            return json.dumps({"error": "Empty query. Provide search terms."})
        try:
            results = db.search_memories(query.strip(), limit=5, active_only=True)
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
        if not results:
            return json.dumps({"results": [], "note": "No matching memories found."})
        for entry in results:
            try:
                db.touch_memory(entry["id"])
            except Exception:
                pass
        formatted = [{
            "id": e["id"],
            "category": e.get("category", "?"),
            "content": e.get("content", ""),
            "tags": e.get("tags", ""),
            "source_timestamp": e.get("source_timestamp", ""),
        } for e in results]
        return json.dumps({"results": formatted, "count": len(formatted)})
    return scout_recall


# Hardcoded fanout cap per briefing §16.3 — the substitute for the
# rate-aware scheduler (sub-stage 1d) until that lands. Worst-case math:
# fanout=3 × 5 steps × 10 min ≈ 36 calls in an hour, well below the
# 1000/hr ceiling. Tightening or loosening this requires updating §16.3
# in lockstep.
SCOUT_FANOUT_CAP = 3


def _make_spawn_scouts_tool(loader, readonly_adapter, db, parent_brainstormer, heartbeat_callback=None):
    """spawn_scouts dispatcher for the brainstormer.

    Each call fans out up to SCOUT_FANOUT_CAP knowledge scouts in parallel
    threads, collects their ScoutReports, and returns one aggregated JSON
    observation the parent absorbs as a single message (briefing §5.3 +
    §7 sub-stage 1e + §16.3). Scouts run with a narrow toolkit
    (bash_readonly + database_query + a stateless recall) — no scratchpad,
    no goal mutation, no matrix_send, no decide-mode dispatch.

    The factory takes `parent_brainstormer` so the dispatcher can record
    per-cycle scout metrics on its `cycle_metrics` dict — fanout count
    and per-scout confidences — for the cycle_summary row the wrapper
    writes after the cycle. The client and model are read off the
    brainstormer at construction time (shared with the parent so the SDK
    is thread-safe under httpx).

    Threading note: each scout gets its OWN AgentRunner instance (mutable
    `reasoning_history` etc. — sharing across threads would corrupt
    traces). The OpenAI client is shared because the SDK is thread-safe
    under httpx; same for the env adapter (subprocess-spawning is OS-level
    concurrent). db._get_connection() opens a fresh connection per call
    so concurrent reads under WAL are safe per §16.5's per-thread
    connection discipline.
    """
    import concurrent.futures
    import json

    parent_client = parent_brainstormer.client
    scout_recall = _make_scout_recall_tool(db)
    scout_db_query = _make_db_query_tool(db)

    def _run_one_scout(question: str):
        from agents import AgentRunner
        # Client is shared with the parent (thread-safe httpx, one connection
        # pool for the fanout). Model is NOT inherited from the parent — the
        # brainstormer defaults to thinking-high, which a 3-5 step scoped
        # question doesn't need; scouts resolve their own role model (the
        # family's default tier; override via MINI_VT_MODEL_KNOWLEDGE_SCOUT).
        scout = AgentRunner(
            role="knowledge_scout",
            prompt_loader=loader,
            tools={
                "bash_readonly": readonly_adapter.execute,
                "database_query": scout_db_query,
                "recall": scout_recall,
            },
            client=parent_client,
            stream=True,
            heartbeat_callback=heartbeat_callback,
        )
        return scout.run_knowledge_scout(question)

    def spawn_scouts(questions):
        if not isinstance(questions, list):
            return json.dumps({"error": "scout_questions must be a list of strings"})
        cleaned = [(q or "").strip() for q in questions if isinstance(q, str)]
        cleaned = [q for q in cleaned if q]
        if not cleaned:
            return json.dumps({"error": "scout_questions list was empty after cleaning"})

        dropped = []
        if len(cleaned) > SCOUT_FANOUT_CAP:
            dropped = cleaned[SCOUT_FANOUT_CAP:]
            cleaned = cleaned[:SCOUT_FANOUT_CAP]
            print(f"⚠️  spawn_scouts: capping fanout at {SCOUT_FANOUT_CAP}; "
                  f"dropping {len(dropped)} question(s).")

        print(f"🔭 Spawning {len(cleaned)} scout(s) in parallel.")
        reports = [None] * len(cleaned)
        with concurrent.futures.ThreadPoolExecutor(max_workers=SCOUT_FANOUT_CAP) as pool:
            future_to_idx = {pool.submit(_run_one_scout, q): i
                             for i, q in enumerate(cleaned)}
            for fut in concurrent.futures.as_completed(future_to_idx):
                idx = future_to_idx[fut]
                try:
                    reports[idx] = fut.result()
                except Exception as e:
                    # Defensive: run_knowledge_scout already catches its own
                    # exceptions and returns a low-confidence report. If
                    # something escapes anyway, synthesize a failure report
                    # here rather than crashing the fanout.
                    from agents import ScoutReport
                    reports[idx] = ScoutReport(
                        question=cleaned[idx],
                        answer_summary=f"(scout dispatch raised {type(e).__name__}: {e})",
                        confidence="low",
                        sources=[],
                        steps_used=0,
                        failure_mode="exception",
                    )

        # Record per-cycle observables on the parent brainstormer's
        # cycle_metrics dict. The wrapper reads this after the cycle to
        # populate cycle_summary. Best-effort; never raises into the
        # brainstormer's tool dispatch path.
        try:
            metrics = getattr(parent_brainstormer, "cycle_metrics", None)
            if isinstance(metrics, dict):
                metrics["spawn_scouts_count"] = (
                    metrics.get("spawn_scouts_count", 0) + 1
                )
                confs = metrics.setdefault("scout_confidences", [])
                for r in reports:
                    if r is not None and getattr(r, "confidence", None):
                        confs.append(r.confidence)
        except Exception as e:
            print(f"⚠️  scout cycle_metrics record failed (non-fatal): {e}")

        # Aggregate into one observation. Soft-return discipline: failed
        # scouts appear in the same `reports` list with confidence='low'
        # and failure_mode set, per the design decision in this session.
        payload = {
            "fanout": len(cleaned),
            "dropped_overflow_questions": dropped,
            "reports": [r.model_dump() for r in reports],
        }
        return json.dumps(payload)

    return spawn_scouts


# =====================================================================
# Walltime Handling (extracted from v2.0, unchanged logic)
# =====================================================================

# =====================================================================
# Restart Handling
# =====================================================================

def _check_restart_request(db):
    """Query for recent [RESTART_REQUEST] system messages.
    
    Looks at the last 10 messages ordered by created_at desc.
    Ignores restart requests if a [RESTART_EXECUTED] message is more recent.
    Returns the reason if found, None otherwise.
    """
    try:
        with db._get_connection() as conn:
            cursor = conn.execute(
                """SELECT content FROM messages 
                   ORDER BY created_at DESC 
                   LIMIT 10"""
            )
            rows = cursor.fetchall()
            for row in rows:
                content = row[0]
                # If we see RESTART_EXECUTED first, the most recent request
                # was already handled — stop looking.
                if '[RESTART_EXECUTED]' in content:
                    return None
                if '[RESTART_REQUEST]' in content:
                    reason = content.split('[RESTART_REQUEST]', 1)[-1].strip()
                    return reason if reason else "Restart requested"
        return None
    except Exception as e:
        print(f"⚠️  Restart check failed: {type(e).__name__}: {e}")
        return None


def _handle_restart(matrix, db, reason):
    """Handle restart request: notify Jason, save message, and restart process via SLURM.

    Returns False if the relaunch could not be initiated, so the caller can keep
    the current process alive instead of breaking the loop into a silent exit-0
    outage. On a successful relaunch the process is replaced via sys.exit(0) and
    this function does not return.
    """
    # Get current SLURM job ID
    slurm_job_id = os.environ.get("SLURM_JOB_ID")

    if not slurm_job_id:
        msg = "⚠️ SLURM_JOB_ID not set, cannot perform SLURM-based restart"
        print(f"\n{msg}")
        try:
            safe_matrix_send(matrix, msg)
        except Exception as e:
            print(f"⚠️ Matrix notification failed: {type(e).__name__}: {e}")
        return False

    new_job_id = None

    # Resolve the launcher script. Default to the real, tracked launcher
    # (run_cognitive.sh — see briefing §44) and honor LEVIATHAN_SLURM_SCRIPT so
    # this stays consistent with watchdog.sh's resubmit. The old hardcoded
    # 'run_cognitive_w_credentials.sh' did not exist on the run host, so the
    # restart_system decision in job 537173 shut the pipeline down without
    # relaunching it — a clean exit-0 into an outage (briefing §45 / audit H).
    slurm_script = os.environ.get("LEVIATHAN_SLURM_SCRIPT", "run_cognitive.sh")
    script_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), slurm_script
    )
    if not os.path.isfile(script_path):
        error_msg = (
            f"❌ Restart aborted: launcher not found ({script_path}). "
            f"Set LEVIATHAN_SLURM_SCRIPT if the launcher name differs. "
            f"Keeping the current process alive instead of exiting into an outage."
        )
        print(error_msg)
        try:
            safe_matrix_send(matrix, error_msg)
        except Exception as e:
            print(f"⚠️ Matrix notification failed: {type(e).__name__}: {e}")
        return False

    try:
        # Submit new job via sbatch
        result = subprocess.run(
            ['sbatch', script_path],
            capture_output=True,
            text=True
        )

        if result.returncode != 0:
            error_msg = f"❌ sbatch failed: {result.stderr}"
            print(error_msg)
            safe_matrix_send(matrix, error_msg)
            return False

        # Extract new job ID from sbatch output
        match = re.search(r'Submitted batch job (\d+)', result.stdout)
        if match:
            new_job_id = match.group(1)
        else:
            error_msg = f"❌ Could not extract job ID from sbatch output: {result.stdout}"
            print(error_msg)
            safe_matrix_send(matrix, error_msg)
            return False

        # Success - notify about new job
        msg = f"🔄 Restarting cognitive pipeline: {reason}\n✅ Submitted new job: {new_job_id}"
        print(f"\n{msg}")
        safe_matrix_send(matrix, msg)

    except subprocess.SubprocessError as e:
        error_msg = f"❌ Subprocess error during restart: {type(e).__name__}: {e}"
        print(error_msg)
        safe_matrix_send(matrix, error_msg)
        return False
    except Exception as e:
        error_msg = f"❌ Unexpected error during restart: {type(e).__name__}: {e}"
        print(error_msg)
        safe_matrix_send(matrix, error_msg)
        return False
    
    # Save restart message to DB
    try:
        db.save_message("system", f"[RESTART_EXECUTED] {reason}")
    except Exception as e:
        print(f"⚠️ Database save failed: {type(e).__name__}: {e}")
    
    # Cancel current job via scancel
    try:
        cancel_result = subprocess.run(
            ['scancel', slurm_job_id],
            capture_output=True,
            text=True
        )
        if cancel_result.returncode != 0:
            error_msg = f"⚠️ scancel warning: {cancel_result.stderr}"
            print(error_msg)
            safe_matrix_send(matrix, error_msg)
        else:
            print(f"🛑 Cancelled current job {slurm_job_id}")
    except subprocess.SubprocessError as e:
        error_msg = f"⚠️ scancel failed: {type(e).__name__}: {e}"
        print(error_msg)
        safe_matrix_send(matrix, error_msg)
    except Exception as e:
        error_msg = f"⚠️ Unexpected error during scancel: {type(e).__name__}: {e}"
        print(error_msg)
        safe_matrix_send(matrix, error_msg)
    
    # Exit current process (new job will pick up from DB state)
    print("👋 Exiting current process for restart...")
    sys.exit(0)

def _handle_walltime(matrix, db, remaining):
    """Handle approaching walltime: self-resubmit and notify."""
    print(f"\n⏰ Walltime approaching ({remaining:.0f}s remaining).")

    if SLURM_SCRIPT:
        try:
            result = subprocess.run(
                ["sbatch", f"--begin=now+{RESUBMIT_BUFFER}seconds", SLURM_SCRIPT],
                capture_output=True, text=True,
            )
            match = re.search(r'Submitted batch job (\d+)', result.stdout)
            job_id = match.group(1) if match else None

            msg = f"⏰ Approaching walltime. Submitted continuation: {result.stdout.strip()}"
            safe_matrix_send(matrix, msg)
            try:
                db.save_message("system", msg)
            except Exception:
                pass

            # Verify job in queue
            if job_id:
                safe_matrix_send(matrix, f"🔍 Verifying job {job_id} in queue...")
                verified = False
                for _ in range(0, 60, 5):
                    try:
                        sq = subprocess.run(
                            ["squeue", "-j", job_id, "-h", "-o", "%i"],
                            capture_output=True, text=True,
                        )
                        if sq.returncode == 0 and job_id in sq.stdout:
                            verified = True
                            msg = f"✅ Job {job_id} verified. Safe to shut down."
                            safe_matrix_send(matrix, msg)
                            try:
                                db.save_message("system", msg)
                            except Exception:
                                pass
                            break
                    except Exception:
                        pass
                    time.sleep(5)

                if not verified:
                    msg = f"⚠️ Job {job_id} verification timed out. Shutting down anyway."
                    safe_matrix_send(matrix, msg)
                    try:
                        db.save_message("system", msg)
                    except Exception:
                        pass

        except Exception as e:
            safe_matrix_send(matrix, f"⚠️ Self-resubmit failed: {e}")
            try:
                db.save_message("system", f"Self-resubmit failed: {e}")
            except Exception:
                pass
    else:
        safe_matrix_send(matrix, "⏰ Approaching walltime. No MINI_SLURM_SCRIPT set.")
        try:
            db.save_message("system", "Approaching walltime. No MINI_SLURM_SCRIPT set.")
        except Exception:
            pass


# =====================================================================
# Entry point
# =====================================================================

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n👋 Interrupted by user. Shutting down.")
        sys.exit(0)
    except Exception as e:
        print(f"\n💥 Unhandled startup exception: {e}")
        traceback.print_exc()
        sys.exit(1)
    finally:
        # SystemExit passes through here before the process dies, so this
        # also covers the sys.exit paths above and inside main().
        if _MATRIX_FOR_SHUTDOWN is not None:
            try:
                _MATRIX_FOR_SHUTDOWN.close()
            except Exception:
                pass
