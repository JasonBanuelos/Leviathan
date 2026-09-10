# ==============================================================
# DEAD ON PURPOSE. Not imported; not runnable as the live pipeline.
#
# This is the Stage 0 fork retrieved for re-porting reference: Stage 0
# work landed in .staged/, the watchdog never promoted it, and sub-stage
# 1a.5 rewrote the live file while dropping some of it. See
# STAGE_1_FAILURE_AUDIT.md Section A for the regressions this file is
# kept to recover (A1 was re-ported from here; _sanitize_json_string is
# live at agents.py:43).
#
# Do not edit to fix bugs -- fix the live file. Do not read as current
# behaviour. Delete only once Section A is fully reconciled.
# Census: docs/audit/LIVE_DEAD_CENSUS.md
# ==============================================================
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

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

from db import MiniDatabase, make_id
from prompt_loader import PromptLoader
from matrix_client import SimpleMatrixClient, MockMatrixClient
from context import ContextBuilder, ContextManifest, ContextTools
from consolidation import ConsolidationEngine

# =====================================================================
# Configuration
# =====================================================================
DB_PATH = os.environ.get("MINI_DB_PATH", "cognitive_run.db")
PROMPTS_DIR = os.environ.get("MINI_PROMPTS_DIR", "prompts")
ENABLE_MATRIX = os.environ.get("MINI_ENABLE_MATRIX", "true").lower() == "true"
SLURM_WALLTIME = int(os.environ.get("MINI_SLURM_WALLTIME", "172800"))
SLURM_SCRIPT = os.environ.get("MINI_SLURM_SCRIPT", None)
IDLE_POLL_INTERVAL = 5
RESUBMIT_BUFFER = 1800
MAX_CONSECUTIVE_ERRORS = 10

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
    from agents import HandlerResult, BrainstormerOutput
    from handler import handle_brainstormer_output
    
    if not unread_messages:
        return None
    
    # Filter out None entries and messages with None content
    valid_messages = [m for m in unread_messages if m and m.get("content")]
    if not valid_messages:
        return None

    # Get the latest message content. NB: ``.get('content', '')`` returns
    # ``None`` when the key is present with a None value (SQLite NULL
    # round-trips that way), so we use ``or ''`` to coerce. Without this
    # coercion we observed ``Classification failed: 'NoneType' object has
    # no attribute 'strip'`` in cognitive-434716-runtime.log:858 despite
    # the upstream filter on line 79 — the filter runs on the message
    # dicts we pull from DB, but content can still be None if a newer
    # filter-bypassing code path (e.g. reactivation) re-inserts the row.
    latest_msg = (valid_messages[-1].get("content") or "").strip()
    if not latest_msg:
        return None
    
    # Lightweight classification prompt (temperature 0.1 for consistency)
    classification_prompt = f"""Classify this message from Jason. Respond with ONLY ONE word:
- CASUAL: casual conversation, greetings, acknowledgments, questions about your status
- CLEAR_TASK: specific actionable task with clear requirements
- COMPLEX: multi-step project requiring decomposition
- AMBIGUOUS: unclear, needs strategic analysis

Message: \"{latest_msg[:500]}\"

Classification:"""

    try:
        response = brainstormer.client.chat.completions.create(
            model=brainstormer.model,
            messages=[
                {"role": "system", "content": "You are a message classifier. Respond with exactly one word."},
                {"role": "user", "content": classification_prompt},
            ],
            temperature=0.1,
            max_tokens=10,
        )
        content = response.choices[0].message.content
        if content is None:
            print("⚠️  Classification: LLM returned None content — falling back to full brainstormer")
            return None
        classification = content.strip().upper()
    except Exception as e:
        # Every cycle in cognitive-434716-runtime.log:858/1253/1278/1302
        # printed ``Classification failed: 'NoneType' object has no attribute
        # 'strip'`` with no traceback, making it impossible to know which
        # line raised. Log the traceback so the next run tells us exactly
        # which attribute access is producing the None.
        import traceback as _tb
        print(f"⚠️  Classification failed: {type(e).__name__}: {e}")
        _tb.print_exc()
        return None  # Fall back to full brainstormer
    
    print(f"🔍 Fast-path classification: {classification}")
    
    # Route based on classification
    if "CASUAL" in classification:
        # Mark messages as read and return NO_ACTION
        for msg in unread_messages:
            try:
                db.mark_message_read(msg["id"])
            except:
                pass
        return HandlerResult.NO_ACTION
    
    elif "CLEAR_TASK" in classification and root_task:
        # Create a worker_prompt task directly
        task_goal = latest_msg[:200]
        task_id = make_id("task")
        
        # Build simple worker prompt
        worker_prompt_text = f"""Task from Jason: {latest_msg}

Execute this task directly. Use available tools as needed.
If you need clarification, use matrix_send to ask Jason."""
        
        try:
            db.create_task(
                task_id,
                goal=task_goal,
                parent_id=root_task["id"],
                domain="general",
                worker_prompt=worker_prompt_text,
                success_criteria="Task completed successfully or Jason confirms satisfaction"
            )
            db.update_task_status(task_id, "pending")
            
            # Mark messages as read
            for msg in unread_messages:
                try:
                    db.mark_message_read(msg["id"])
                except:
                    pass
            
            print(f"✅ Fast-path created task: {task_goal[:60]}")
            return HandlerResult.CREATED_WORK
        except Exception as e:
            print(f"⚠️  Fast-path task creation failed: {e}")
            return None
    
    elif "COMPLEX" in classification and root_task:
        # Create a decomposition task
        task_goal = latest_msg[:200]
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
            
            # Mark messages as read
            for msg in unread_messages:
                try:
                    db.mark_message_read(msg["id"])
                except:
                    pass
            
            print(f"✅ Fast-path created decomposition task: {task_goal[:60]}")
            return HandlerResult.CREATED_WORK
        except Exception as e:
            print(f"⚠️  Fast-path decomposition failed: {e}")
            return None
    
    # AMBIGUOUS or any other case - fall back to full brainstormer
    return None


def safe_matrix_send(matrix, text: str):
    try:
        matrix.send_message(text)
    except Exception as e:
        print(f"⚠️  Matrix send failed: {type(e).__name__}: {e}")

#
# Project state rendering
# =======================
#
# Motivation
# ----------
# The previous implementation walked the full recursive subtask tree from
# the active root and emitted every task at full width (including the
# reviewer_verdict[:200] for each) with no budget. Worst-case observed in
# the corrupted-db agent_context dump: 16 130 characters / ~1 924 tokens
# just for this one section — 24 % of the brainstormer's 8 K budget —
# and that was with only a handful of real tasks; most of the bloat was
# stale ``done`` leaves from earlier fix-attempt clusters.
#
# The brainstormer almost never needs to see the full dead-tree of
# completed work. What it needs is:
#
#   1. The SHAPE of the active project: what's active, stuck, pending,
#      awaiting_human — the stuff it might act on this cycle.
#   2. A RECENT history of what was tried, whether it worked, and why
#      it didn't — i.e. the last N done/failed leaves with their
#      verdicts.
#   3. A tail counter summarising anything older than that: "... + 23
#      more completed tasks".
#
# Anything specific it needs beyond that can be pulled on demand via
# ``database_query`` or ``recall``. Burning 2 K tokens on ambient
# verdicts the model will scan past has a real opportunity cost — that
# same budget pays for an extra couple of deliberation turns.
#
# Rendering policy
# ----------------
# Tasks are bucketed by status and rendered in priority order:
#
#     active > stuck > awaiting_human > pending > failed > failed_resolved
#     > paused > done
#
# Each bucket has its own soft limit. If the total output exceeds
# ``PROJECT_STATE_CHAR_BUDGET`` we fall back to one-line summaries for
# the lowest-priority buckets first, preserving hot work intact. The
# verdict is truncated much harder (80 chars) than before (200), and
# only shown for statuses where it actually matters.

PROJECT_STATE_CHAR_BUDGET = 3500  # ~875 tokens — half of the old worst case
_STATUS_EMOJI = {
    "pending": "⏳", "active": "🔧", "done": "✅",
    "failed": "❌", "stuck": "🚧", "awaiting_human": "⏸️",
    "failed_resolved": "🔄", "paused": "💤",
}
_STATUS_PRIORITY = [
    "active",
    "stuck",
    "awaiting_human",
    "pending",
    "failed",
    "failed_resolved",
    "paused",
    "done",
]
# Bucket caps: how many tasks we'll render per status before collapsing
# the rest. Hot statuses get generous caps; cold statuses get very small
# windows. Tuned so the typical run stays comfortably under budget.
_BUCKET_CAPS = {
    "active": 20,
    "stuck": 20,
    "awaiting_human": 10,
    "pending": 15,
    "failed": 6,
    "failed_resolved": 4,
    "paused": 6,
    "done": 5,
}
# Verdict-rendering policy per status. Verdicts on long-dead ``done``
# tasks rarely earn their context cost.
_VERDICT_WIDTHS = {
    "active": 0,
    "stuck": 200,
    "awaiting_human": 160,
    "pending": 0,
    "failed": 200,
    "failed_resolved": 120,
    "paused": 80,
    "done": 80,
}


def _render_task_line(t: dict, verdict_width: int) -> str:
    emoji = _STATUS_EMOJI.get(t["status"], "❓")
    goal = (t.get("goal") or "(no goal)")[:140]
    line = f"{emoji} [{t['status']}] {t['id']}: {goal}"
    if t.get("retry_of"):
        line += f" (retry of {t['retry_of']}, attempt {t.get('attempt', '?')})"
    if verdict_width and t.get("reviewer_verdict"):
        verdict = t["reviewer_verdict"].replace("\n", " ")
        if len(verdict) > verdict_width:
            verdict = verdict[: verdict_width - 3] + "..."
        line += f"\n   Verdict: {verdict}"
    if t.get("stuck_iterations") and t["stuck_iterations"] > 0:
        line += f"\n   stuck_iterations: {t['stuck_iterations']}"
    if t.get("reactivated_at") and t.get("parent_id") is None:
        line += f"\n   🔁 Reactivated at: {t['reactivated_at']}"
    return line


def format_project_state(tasks: list[dict]) -> str:
    """Render the project state bucketed by status with a hard char budget.

    See the long design comment above this function for the rationale.
    """
    if not tasks:
        return "(no tasks yet)"

    # Bucket tasks by status, preserving within-bucket order (which the
    # caller gives us as created_at ASC — i.e. oldest first). We reverse
    # only the cold buckets so that the *most recent* done/failed is the
    # one that survives the bucket cap.
    buckets: dict[str, list[dict]] = {s: [] for s in _STATUS_PRIORITY}
    overflow_total_count = 0
    for t in tasks:
        status = t.get("status", "?")
        if status not in buckets:
            buckets.setdefault(status, []).append(t)
        else:
            buckets[status].append(t)

    cold = {"done", "failed_resolved", "paused", "failed"}
    for status in cold:
        if status in buckets:
            buckets[status] = list(reversed(buckets[status]))

    out_lines: list[str] = []
    used_chars = 0
    running_total = 0

    def _fits(candidate: str) -> bool:
        return used_chars + len(candidate) + 1 <= PROJECT_STATE_CHAR_BUDGET

    for status in _STATUS_PRIORITY:
        bucket = buckets.get(status, [])
        if not bucket:
            continue
        running_total += len(bucket)
        cap = _BUCKET_CAPS.get(status, 5)
        take = bucket[:cap]
        dropped = len(bucket) - len(take)

        header = f"\n--- {status.upper()} ({len(bucket)}) ---"
        if not _fits(header):
            overflow_total_count += len(bucket)
            continue
        out_lines.append(header)
        used_chars += len(header) + 1

        verdict_width = _VERDICT_WIDTHS.get(status, 80)
        for t in take:
            line = _render_task_line(t, verdict_width)
            if not _fits(line):
                # Switch to a compact form for the rest of this bucket.
                compact = f"  … [budget] + {len(take) - take.index(t)} more {status}"
                if _fits(compact):
                    out_lines.append(compact)
                    used_chars += len(compact) + 1
                dropped += len(take) - take.index(t)
                break
            out_lines.append(line)
            used_chars += len(line) + 1

        if dropped > 0:
            suffix = f"  … + {dropped} older {status} (use database_query to inspect)"
            if _fits(suffix):
                out_lines.append(suffix)
                used_chars += len(suffix) + 1
            else:
                overflow_total_count += dropped

    if overflow_total_count:
        tail = f"\n[Truncated: {overflow_total_count} additional tasks omitted to stay within budget]"
        if _fits(tail):
            out_lines.append(tail)

    header = f"Project state summary — {running_total} total tasks, budget ~{PROJECT_STATE_CHAR_BUDGET} chars"
    return header + "\n" + "\n".join(out_lines).lstrip("\n")


def _execute_existing_task(task, db, matrix, loader, worker_runner, reviewer_runner):
    """
    Execute an existing leaf task directly (P2 priority path).
    
    Unlike execute_and_review in handler.py (which creates a new task from
    BrainstormerOutput), this runs a task that already exists in the DB with
    its goal, worker_prompt, and success_criteria pre-populated.
    """
    from agents import WorkerAction, ReviewerOutput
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

    # Assemble worker prompt
    worker_user_content = loader.assemble_worker_prompt(
        task_goal=task.get("goal", ""),
        task_context=task.get("worker_prompt", "") or task.get("context_blob", ""),
        success_criteria=task.get("success_criteria", ""),
        previous_verdict=previous_verdict,
    )

    # Run worker
    print(f"🤖 Running worker for task {task_id}...")
    try:
        worker_output, worker_trajectory = worker_runner.run_agentic(
            user_content=worker_user_content,
            response_format=WorkerAction,
        )
    except Exception as e:
        print(f"⚠️  Worker failed: {e}")
        db.update_task_status(task_id, "failed")
        return

    # Update task status based on worker result
    try:
        if worker_output.action == "finish":
            db.update_task_status(task_id, "done")
        else:
            db.update_task_status(task_id, "failed")
        db.update_task_result(
            task_id,
            result_summary=getattr(worker_output, "deliverables", "") or "",
            trajectory_log=worker_trajectory,
        )
    except Exception as e:
        print(f"⚠️  Failed to update task after worker: {e}")

    # Run reviewer if worker finished
    if worker_output.action == "finish":
        print(f"🔍 Running reviewer for task {task_id}...")
        reviewer_user_content = loader.assemble_reviewer_prompt(
            task_goal=task.get("goal", ""),
            success_criteria=task.get("success_criteria", ""),
            worker_deliverables=getattr(worker_output, "deliverables", "") or "",
        )

        try:
            reviewer_output, _ = reviewer_runner.run_single_turn(
                user_content=reviewer_user_content,
                response_format=ReviewerOutput,
            )
            if reviewer_output:
                try:
                    db.update_task_result(
                        task_id,
                        reviewer_verdict=reviewer_output.evaluation_details,
                    )
                    if not reviewer_output.passed:
                        db.update_task_status(task_id, "failed")
                except Exception as e:
                    print(f"⚠️  Failed to update reviewer verdict: {e}")
        except Exception as e:
            print(f"⚠️  Reviewer failed: {e}")


# =====================================================================
# Main Loop
# =====================================================================

def main():
    start_time = time.time()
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

    # --- Crash recovery ---
    db.reset_stale_active_tasks()

    # --- Initialize agents ---
    try:
        from agents import AgentRunner, BrainstormerOutput, HandlerResult
        from handler import handle_brainstormer_output, execute_and_review, safe_matrix_send as _
        from env_adapter import MiniSWEEnvAdapter, ReadOnlyEnvAdapter
        from minisweagent.environments.local import LocalEnvironment

        raw_env = LocalEnvironment()
        env_adapter = MiniSWEEnvAdapter(raw_env)
        readonly_adapter = ReadOnlyEnvAdapter(env_adapter)

        # Per-step heartbeat hook: the watchdog's 300s staleness threshold
        # fires during single long API calls (149s, 143s, 608s observed) or
        # full brainstormer→worker→reviewer cycles (~510s). Writing a
        # heartbeat at the start of every agent step keeps the watchdog
        # honest without raising the threshold so high that a real hang
        # goes undetected. See INCIDENT_REPORT.md.
        def _agent_heartbeat(role: str, step: int) -> None:
            try:
                task_id = active_root.get("id") if active_root else None
                db.write_heartbeat(
                    "cognitive_pipeline",
                    task_id=task_id,
                    metadata={
                        "iteration": iteration,
                        "agent": role,
                        "agent_step": step,
                    },
                )
            except Exception as e:
                print(f"⚠️  Agent heartbeat error (non-fatal): {e}")

        brainstormer = AgentRunner(
            role="brainstormer", prompt_loader=loader,
            tools={
                "bash_readonly": readonly_adapter.execute,
                "database_query": _make_db_query_tool(db),
                "matrix_send": lambda msg: _matrix_send_tool(matrix, db, msg),
            },
            heartbeat_callback=_agent_heartbeat,
        )
        worker_runner = AgentRunner(
            role="worker", prompt_loader=loader,
            tools={"bash": env_adapter.execute},
            heartbeat_callback=_agent_heartbeat,
        )
        reviewer_runner = AgentRunner(
            role="reviewer", prompt_loader=loader,
            heartbeat_callback=_agent_heartbeat,
        )
        # Consolidation runs single-turn under its OWN role so it gets the
        # consolidator system prompt + ConsolidationResponse-shaped output.
        # Reusing the brainstormer runner here made every consolidation call
        # run under the brainstormer system prompt/toolset, so the model
        # emitted {"action": ...} JSON that failed ConsolidationResponse
        # validation on every batch.
        consolidator_runner = AgentRunner(
            role="consolidator", prompt_loader=loader,
            heartbeat_callback=_agent_heartbeat,
        )

        # Consolidation engine
        consolidator = ConsolidationEngine(
            db=db, prompt_loader=loader, agent_runner=consolidator_runner,
        )

        # Context builder
        context_builder = ContextBuilder(db=db)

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

    iteration = 0
    consecutive_errors = 0
    # CRITICAL: initialise active_root before the main loop. Otherwise the
    # per-iteration heartbeat and the per-step agent heartbeat closure both
    # hit ``UnboundLocalError: cannot access local variable 'active_root'
    # where it is not associated with a value`` on the very first pass,
    # because Python's local-scope analysis marks it as a function-local
    # name the moment we assign it anywhere in the function body — even
    # if that assignment is lexically later. Observed in
    # cognitive-stable-434707-runtime.log:833.
    active_root = None

    while True:
        try:
            iteration += 1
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
            # ① CONSOLIDATE MEMORY
            # =============================================================
            if consolidator:
                try:
                    consolidator.run_consolidation_pass()
                except Exception as e:
                    print(f"⚠️  Consolidation error (non-fatal): {e}")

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
                _handle_restart(matrix, db, restart_reason)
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

            if not agents_available:
                time.sleep(IDLE_POLL_INTERVAL)
                continue

            # =============================================================
            # ④ FIND ACTIVE PROJECT + CHECK MESSAGES
            # =============================================================
            active_root = db.get_active_root_task()
            unread = db.get_unread_messages()

            # Reset awaiting_human if Jason sent a message
            if active_root and unread and active_root.get("status") == "awaiting_human":
                try:
                    db.update_task_status(active_root["id"], "active")
                    active_root["status"] = "active"
                    print("🔄 Reset awaiting_human → active (new message)")
                except Exception as e:
                    print(f"⚠️  DB error resetting status: {e}")

            # =============================================================
            # ⑤ ROUTE BY PRIORITY
            # =============================================================

            # --- No project, no messages: idle ---
            if not active_root and not unread:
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

                # Try fast-path classification first
                fast_result = classify_and_route(
                    unread_messages=unread,
                    root_task=active_root,
                    db=db, matrix=matrix, loader=loader,
                    worker_runner=worker_runner, reviewer_runner=reviewer_runner,
                    context_builder=context_builder, brainstormer=brainstormer
                )
                
                if fast_result is not None:
                    # Fast-path handled it
                    _handle_cycle_result(fast_result, active_root, db)
                else:
                    # Fall back to full brainstormer
                    result = _run_brainstormer_cycle(
                        brainstormer=brainstormer,
                        context_builder=context_builder,
                        db=db, loader=loader, matrix=matrix,
                        worker_runner=worker_runner,
                        reviewer_runner=reviewer_runner,
                        root_task=active_root,
                        unread_messages=unread,
                    )
                    _handle_cycle_result(result, active_root, db)
                continue

            # --- Active project, no messages ---
            root_id = active_root["id"]

            # Awaiting human — just poll
            if active_root.get("status") == "awaiting_human":
                time.sleep(IDLE_POLL_INTERVAL)
                continue

            print(f"\n{'='*50}")
            print(f"🔄 ITERATION {iteration} | Project: {active_root['goal'][:50]}")
            print(f"{'='*50}")

            # PRIORITY 2: Execute pending leaf tasks
            leaf_tasks = db.get_executable_leaf_tasks(root_id)
            if leaf_tasks:
                task = leaf_tasks[0]
                print(f"🛠️  Executing leaf task: {task['goal'][:80]}")
                _execute_existing_task(
                    task=task, db=db, matrix=matrix, loader=loader,
                    worker_runner=worker_runner, reviewer_runner=reviewer_runner,
                )
                print(f"[DEBUG] Resetting stuck_iterations after leaf task execution")
                db.reset_stuck_iterations(root_id)
                continue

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

                # Mark decomposition task as done after processing
                if result is not None:
                    try:
                        db.update_task_status(task["id"], "done")
                    except Exception as e:
                        print(f"⚠️  DB error marking decomposition done: {e}")
                    print(f"[DEBUG] Resetting stuck_iterations after decomposition")
                    db.reset_stuck_iterations(root_id)

                continue

            # PRIORITY 4: Nothing pending — assess situation
            project_state = db.get_scoped_project_state(root_id)
            failed_tasks = [t for t in project_state if t["status"] in ("failed", "stuck")]

            if failed_tasks:
                print(f"🧠 Re-strategizing ({len(failed_tasks)} failed/stuck)...")
            else:
                print("🧠 Assessing project status (no pending tasks)...")

            # Skip full brainstormer if no failed/stuck tasks and low stuck_iterations
            stuck_before = db.get_stuck_iterations(root_id)
            print(f"[DEBUG] stuck_iterations before check: {stuck_before}")
            if not failed_tasks and stuck_before < 2:
                print(f"[DEBUG] Skipping - stuck_before={stuck_before}, failed_tasks={failed_tasks}")
                print("⏭️  Skipping full assessment (no issues, low stuck count)")
                time.sleep(IDLE_POLL_INTERVAL)
                db.increment_stuck_iterations(root_id)
                stuck_after = db.get_stuck_iterations(root_id)
                print(f"[DEBUG] stuck_iterations after increment: {stuck_after}")
                continue

            result = _run_brainstormer_cycle(
                brainstormer=brainstormer,
                context_builder=context_builder,
                db=db, loader=loader, matrix=matrix,
                worker_runner=worker_runner,
                reviewer_runner=reviewer_runner,
                root_task=active_root,
            )
            _handle_cycle_result(result, active_root, db)

            # If P4 produced no work, increment stuck counter
            if result == HandlerResult.NO_ACTION:
                print(f"[DEBUG] P4 NO_ACTION - incrementing stuck_iterations")
                db.increment_stuck_iterations(root_id)
            elif result in (HandlerResult.CREATED_WORK, HandlerResult.SWITCHED):
                print(f"[DEBUG] P4 CREATED_WORK/SWITCHED - resetting stuck_iterations")
                db.reset_stuck_iterations(root_id)

            consecutive_errors = 0

        except KeyboardInterrupt:
            raise
        except Exception as e:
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


# =====================================================================
# Brainstormer Cycle — unified invocation
# =====================================================================

def _run_brainstormer_cycle(
    brainstormer,
    context_builder,
    db, loader, matrix,
    worker_runner, reviewer_runner,
    root_task=None,
    unread_messages=None,
    focus_override=None,
):
    """
    Run one full brainstormer invocation: build context → explore → decide → handle.

    This is the single entry point for all brainstormer calls (P1, P3, P4, no-project).
    No more duplicate dispatch logic.

    Args:
        root_task: Active root task dict, or None if no project
        unread_messages: List of unread message dicts, or None
        focus_override: A specific task to focus on (for P3 decomposition)

    Returns:
        HandlerResult or None if brainstormer failed
    """
    from agents import HandlerResult
    from handler import handle_brainstormer_output

    # --- Build context ---
    project_state_str = None
    effective_root = root_task

    if root_task:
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
    )

    # --- Set up context tools ---
    def _summarize_fn(content):
        """LLM-based summarization for summarize_and_replace tool."""
        prompt = loader.assemble_summarization_prompt(content)
        try:
            response = brainstormer.client.chat.completions.create(
                model=brainstormer.model,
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

    # --- Run brainstormer ---
    user_content = manifest.assemble_user_content()
    bs_output, trajectory = brainstormer.run_brainstormer(
        user_content=user_content,
        context_tools=context_tool_dispatch,
    )

    if bs_output is None:
        print("⚠️  Brainstormer returned None.")
        time.sleep(IDLE_POLL_INTERVAL)
        return None

    print(f"🧠 Brainstormer decided: mode={bs_output.mode}")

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
            db.create_task(root_id, goal=root_goal, domain="general")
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
    elif result == HandlerResult.SWITCHED:
        # Project switched — next iteration will pick up the new active root
        pass
    # NO_ACTION: continue immediately


# =====================================================================
# Tool Factories
# =====================================================================

def _make_db_query_tool(db):
    """Create a database_query tool callable for the brainstormer."""
    def query_tool(sql: str) -> str:
        import json
        sql = sql.strip()
        if not sql.upper().startswith("SELECT"):
            return json.dumps({"error": "Only SELECT queries are allowed."})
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


def _matrix_send_tool(matrix, db, msg: str) -> str:
    """Matrix send tool for brainstormer's explore phase."""
    import json
    if not msg or not msg.strip():
        return json.dumps({"error": "Empty message."})
    try:
        safe_matrix_send(matrix, msg)
        db.save_message("system", msg)
        return json.dumps({"sent": True})
    except Exception as e:
        return json.dumps({"error": str(e)})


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
    """Handle restart request: notify Jason, save message, and restart process via SLURM."""
    # Get current SLURM job ID
    slurm_job_id = os.environ.get("SLURM_JOB_ID")
    
    if not slurm_job_id:
        msg = "⚠️ SLURM_JOB_ID not set, cannot perform SLURM-based restart"
        print(f"\n{msg}")
        try:
            safe_matrix_send(matrix, msg)
        except Exception as e:
            print(f"⚠️ Matrix notification failed: {type(e).__name__}: {e}")
        return
    
    new_job_id = None
    
    try:
        # Submit new job via sbatch. Default to the real tracked launcher
        # (run_cognitive.sh); honor LEVIATHAN_SLURM_SCRIPT to match watchdog.sh.
        # The old hardcoded 'run_cognitive_w_credentials.sh' did not exist on the
        # run host and turned restart_system into a silent outage (briefing §45).
        result = subprocess.run(
            ['sbatch', os.environ.get("LEVIATHAN_SLURM_SCRIPT", "run_cognitive.sh")],
            capture_output=True,
            text=True
        )
        
        if result.returncode != 0:
            error_msg = f"❌ sbatch failed: {result.stderr}"
            print(error_msg)
            safe_matrix_send(matrix, error_msg)
            return
        
        # Extract new job ID from sbatch output
        match = re.search(r'Submitted batch job (\d+)', result.stdout)
        if match:
            new_job_id = match.group(1)
        else:
            error_msg = f"❌ Could not extract job ID from sbatch output: {result.stdout}"
            print(error_msg)
            safe_matrix_send(matrix, error_msg)
            return
        
        # Success - notify about new job
        msg = f"🔄 Restarting cognitive pipeline: {reason}\n✅ Submitted new job: {new_job_id}"
        print(f"\n{msg}")
        safe_matrix_send(matrix, msg)
        
    except subprocess.SubprocessError as e:
        error_msg = f"❌ Subprocess error during restart: {type(e).__name__}: {e}"
        print(error_msg)
        safe_matrix_send(matrix, error_msg)
        return
    except Exception as e:
        error_msg = f"❌ Unexpected error during restart: {type(e).__name__}: {e}"
        print(error_msg)
        safe_matrix_send(matrix, error_msg)
        return
    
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
