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
Unified agent runner for the cognitive pipeline — v2.3

Changes from v2.0:
  - BrainstormerOutput: 9 modes (was 5), retry_of_task_id, goal fields
  - BrainstormerAction: new action types for context tools + database_query + matrix_send
  - SubStrategy: dropped 'communication' domain (merged into 'general')
  - run_brainstormer: dispatches context tools + database_query alongside bash_readonly
  - Handler return enum: SENT_MESSAGE, CREATED_WORK, NO_ACTION, SWITCHED
  - WorkerAction, ReviewerOutput: unchanged
  - AgentRunner core (_call_api, _parse_response, run_agentic, run_single_turn): unchanged
"""

import json
import re
import os
from enum import Enum
from typing import Optional, Any, Callable, Literal
from pydantic import BaseModel, Field
from openai import OpenAI

from prompt_loader import PromptLoader


# =====================================================================
# API Configuration
# =====================================================================

def get_api_client() -> OpenAI:
    api_key = os.environ.get("MINI_VT_API_KEY")
    base_url = os.environ.get("MINI_VT_BASE_URL", "https://llm-api.arc.vt.edu/api/v1")

    if not api_key:
        raise EnvironmentError(
            "MINI_VT_API_KEY not set. Export it in your shell or Slurm script."
        )

    return OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=300.0,
    )


def get_model_name() -> str:
    return os.environ.get("MINI_VT_MODEL", "Kimi-K2.5")


# =====================================================================

# =====================================================================
# JSON Sanitization Helper
# =====================================================================

_JSON_CTRL_IN_STRING_RE = re.compile(
    r'"((?:[^"\\]|\\.)*)"',
    re.DOTALL,
)


def _sanitize_json_string(json_str: str) -> str:
    """Strip raw control characters from inside JSON string literals.

    RFC 8259 forbids raw 0x00–0x1F inside JSON string values — they must be
    escaped (``\\n``, ``\\t``, ``\\u0001`` …). The Kimi-K2.5 model occasionally
    emits literal bytes in this range inside string fields (especially when
    quoting command output or stack traces), which crashes ``json.loads``
    with "Invalid control character at …". Historically ~3.7% of brainstormer
    steps died to this, wasting ~13% of deliberation budget.

    This helper only rewrites bytes that are **inside a JSON string literal**
    — structural whitespace between tokens is left alone. Inside a string:
      * ``\\t`` (0x09), ``\\n`` (0x0A), ``\\r`` (0x0D) are replaced with their
        escaped two-char form so the model's original meaning survives.
      * Other 0x00–0x1F bytes are dropped.

    The regex handles escaped quotes (``\\\"``) correctly so we don't
    mis-identify string boundaries. It is a best-effort fix: a truly malformed
    response can still defeat it, but the common failure mode (a stray
    newline inside a ``thought_process`` field) is now recoverable.
    """

    def _fix(match: "re.Match[str]") -> str:
        body = match.group(1)
        body = body.replace("\t", "\\t").replace("\r", "\\r").replace("\n", "\\n")
        body = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", body)
        return '"' + body + '"'

    return _JSON_CTRL_IN_STRING_RE.sub(_fix, json_str)
# Handler Return Enum (new in v2.3)
# =====================================================================

class HandlerResult(Enum):
    """Return type for _handle_brainstormer_output. Replaces True/False/None."""
    SENT_MESSAGE = "sent_message"      # Message sent to Jason, sleep briefly
    CREATED_WORK = "created_work"      # Tasks created, continue immediately
    NO_ACTION = "no_action"            # Nothing happened (idle_ack with no reply)
    SWITCHED = "switched"              # Project switched, restart iteration


# =====================================================================
# Response Schemas
# =====================================================================

class SubStrategy(BaseModel):
    """A sub-strategy produced during decomposition mode."""
    goal: str = Field(description="What this sub-strategy aims to accomplish.")
    context: str = Field(
        description="Full context for your future self. Include file paths, "
        "code snippets, findings, decisions, rejected approaches. "
        "This is the ONLY thing that persists across decomposition."
    )
    domain: Literal["code", "prose", "general"] = Field(
        default="general", description="Domain tag."
    )


class GoalEdge(BaseModel):
    """An edge in the goal DAG."""
    to_goal: str = Field(description="ID of the target goal.")
    relation: Literal["contributes_to", "requires", "related"] = Field(
        description="Relationship type."
    )


class BrainstormerAction(BaseModel):
    """One step of the brainstormer's explore/decide loop."""
    thought_process: str = Field(
        description="What are you thinking about and why? What have you learned?"
    )
    action: Literal[
        "run_bash_readonly",
        "database_query",
        "matrix_send",
        "recall",
        "forget",
        "pin",
        "unpin",
        "summarize_and_replace",
        "decide",
    ] = Field(
        description="The action to take this step."
    )

    # Fields for different action types
    bash_command: Optional[str] = Field(
        default=None,
        description="Bash command (action='run_bash_readonly')."
    )
    sql_query: Optional[str] = Field(
        default=None,
        description="SQL SELECT query (action='database_query')."
    )
    message: Optional[str] = Field(
        default=None,
        description="Message to send Jason (action='matrix_send')."
    )
    query: Optional[str] = Field(
        default=None,
        description="Search query (action='recall')."
    )
    section_name: Optional[str] = Field(
        default=None,
        description="Context section name (action='forget' or 'summarize_and_replace')."
    )
    memory_id: Optional[str] = Field(
        default=None,
        description="Memory entry ID (action='pin' or 'unpin')."
    )

    # Final decision — only for action='decide'
    decision: Optional[str] = Field(
        default=None,
        description="JSON string containing your final BrainstormerOutput. Only for action='decide'."
    )


class BrainstormerOutput(BaseModel):
    """Structured output from the brainstormer's decision phase."""
    mode: Literal[
        "decomposition",
        "worker_prompt",
        "needs_human",
        "project_complete",
        "idle_ack",
        "new_project",
        "switch_project",
        "set_goal",
        "mark_goal_done",
        "restart_system",
    ] = Field(description="The type of decision being made.")

    # --- Decomposition ---
    subtasks: list[SubStrategy] = Field(
        default_factory=list,
        description="Sub-strategies (mode='decomposition')."
    )

    # --- Worker prompt ---
    task_goal: Optional[str] = Field(
        default=None,
        description="Concrete goal for the worker (mode='worker_prompt')."
    )
    worker_prompt: Optional[str] = Field(
        default=None,
        description="Complete, self-contained prompt for the worker (mode='worker_prompt')."
    )
    success_criteria: Optional[str] = Field(
        default=None,
        description="Verifiable success criteria (mode='worker_prompt')."
    )
    domain: Literal["code", "prose", "general"] = Field(
        default="general",
        description="Domain tag."
    )
    retry_of_task_id: Optional[str] = Field(
        default=None,
        description="ID of failed task to retry. Orchestrator auto-copies goal/criteria "
        "and injects previous verdict (mode='worker_prompt')."
    )

    # --- Needs human ---
    message_to_jason: Optional[str] = Field(
        default=None,
        description="Message to send Jason (mode='needs_human')."
    )

    # --- Idle ack ---
    conversational_reply: Optional[str] = Field(
        default=None,
        description="Casual reply to Jason (mode='idle_ack')."
    )

    # --- New project ---
    project_goal: Optional[str] = Field(
        default=None,
        description="Goal for the new project (mode='new_project')."
    )
    goal_id: Optional[str] = Field(
        default=None,
        description="Existing goal ID to link the project to (mode='new_project'). "
        "Null to leave unlinked (use set_goal first if needed)."
    )
    pause_current: bool = Field(
        default=True,
        description="Whether to pause the current project (mode='new_project')."
    )

    # --- Switch project ---
    target_project_id: Optional[str] = Field(
        default=None,
        description="Root task ID to switch to, or 'next' for auto-select (mode='switch_project')."
    )
    reason: Optional[str] = Field(
        default=None,
        description="Why switching — logged to chronicle (mode='switch_project')."
    )

    # --- Set goal ---
    goal_description: Optional[str] = Field(
        default=None,
        description="Description for the goal (mode='set_goal')."
    )
    edges: list[GoalEdge] = Field(
        default_factory=list,
        description="Edges connecting this goal to others (mode='set_goal')."
    )
    link_current_project: bool = Field(
        default=False,
        description="Link current project to this goal (mode='set_goal')."
    )
    goal_priority: int = Field(
        default=0,
        description="Priority for the goal — higher is more important (mode='set_goal')."
    )

    # --- Mark goal done ---
    mark_goal_id: Optional[str] = Field(
        default=None,
        description="Goal ID to mark as done (mode='mark_goal_done')."
    )

    # --- Restart system ---
    restart_reason: Optional[str] = Field(
        default=None,
        description="Reason for system restart (mode='restart_system')."
    )

    # --- Universal: task resolution ---
    resolved_task_ids: list[str] = Field(
        default_factory=list,
        description="Task IDs of failed/stuck tasks that are now resolved."
    )


class WorkerAction(BaseModel):
    """One step of the worker's execution loop. Unchanged from v2.0."""
    thought_process: str = Field(description="Step-by-step logic. What are you doing and why?")
    action: Literal["run_bash", "finish", "stuck"] = Field(description="The action to take this step.")
    bash_command: Optional[str] = Field(
        default=None,
        description="The command to run, if action is 'run_bash'."
    )
    deliverables: Optional[str] = Field(
        default=None,
        description="The evidentiary manifest (diffs, test logs, file contents), if action is 'finish'."
    )
    trajectory_summary: Optional[str] = Field(
        default=None,
        description="Summary of the process, if action is 'finish' or 'stuck'."
    )


class ReviewerOutput(BaseModel):
    """Structured output from the reviewer. Unchanged from v2.0."""
    passed: bool = Field(description="True ONLY if ALL success criteria are met with evidence.")
    evaluation_details: str = Field(
        description="Fact-based report of which criteria passed/failed and why."
    )


# =====================================================================
# Format Error Recovery
# =====================================================================

FORMAT_ERROR_TEMPLATE = """Your previous response could not be parsed as valid JSON.

Error: {error}

You MUST respond with valid JSON matching the required schema. Do not include any text
outside the JSON object — no markdown fences, no preamble, no explanation. Just the
JSON object.

Schema: {schema}
"""


# =====================================================================
# Agent Runner
# =====================================================================

class AgentRunner:
    """
    Unified agent runner. Configurable for single-turn or multi-step execution.

    For single-turn agents (reviewer, consolidator): one API call, parse, return.
    For multi-step agents (worker): enter a tool-calling loop.
    For the brainstormer: dedicated run_brainstormer method with context tools.
    """

    def __init__(
        self,
        role: str,
        prompt_loader: PromptLoader,
        tools: Optional[dict[str, Any]] = None,
        client: Optional[OpenAI] = None,
        model: Optional[str] = None,
        heartbeat_callback: Optional[Callable[[str, int], None]] = None,
    ):
        self.role = role
        self.config = prompt_loader.load(role)
        self.system_prompt = self.config["system_prompt"]
        self.max_steps = self.config["max_steps"]
        self.temperature = self.config["temperature"]
        self.tools = tools or {}
        self.client = client or get_api_client()
        self.model = model or get_model_name()
        # Watchdog heartbeat hook — invoked at the top of every agent step so
        # the staleness threshold does not fire during a single long API call
        # (observed 149s, 143s, 608s in the 434693 run). The callback receives
        # (role, step_number) and should be cheap and never raise. See
        # INCIDENT_REPORT.md and logs/watchdog_434693.log for context.
        self.heartbeat_callback = heartbeat_callback

    def _beat(self, step: int) -> None:
        if self.heartbeat_callback is None:
            return
        try:
            self.heartbeat_callback(self.role, step)
        except Exception as e:  # never let a heartbeat kill the agent
            print(f"      [Heartbeat] non-fatal error: {e}")

    # -----------------------------------------------------------------
    # Message pruning (context growth control)
    # -----------------------------------------------------------------
    #
    # Motivation
    # ----------
    # The API optimization brief measured single-invocation prompt growth of
    # 23 K → 302 K characters — a 13× inflation driven almost entirely by raw
    # bash/database observations being appended verbatim each step. With a
    # 67 : 1 input : output token ratio, every KB of observation that survives
    # to the final step is paid for on every subsequent call. Pruning the
    # middle of the conversation recovers 15–25 % per-call latency and a
    # similar chunk of rate-limit headroom.
    #
    # Policy
    # ------
    #   * Cap any single observation at MAX_OBS_CHARS with a symmetric
    #     middle-truncation marker. Huge `cat` / `grep` output no longer
    #     lingers at full width.
    #   * After each new exchange, keep the protected prefix (system + the
    #     initial ContextBuilder user message) verbatim.
    #   * Keep the last ``keep_recent_pairs`` exchange pairs verbatim so the
    #     agent still has tight immediate context.
    #   * Collapse everything in between into a single synthetic user
    #     message tagged ``[Pruned history …]`` that preserves a one-line
    #     gist of each older step.
    #
    # This is a lossy operation by design; the full trajectory is still
    # preserved in the ``trajectory`` string that gets returned to the caller.

    MAX_OBS_CHARS = 4000
    PROTECTED_PREFIX_LEN = 2  # system prompt + initial user context

    @staticmethod
    def _cap_observation(text: str, limit: int = 4000) -> str:
        """Middle-truncate an observation so head and tail are preserved."""
        if text is None:
            return ""
        if len(text) <= limit:
            return text
        keep = (limit - 80) // 2
        head = text[:keep]
        tail = text[-keep:]
        dropped = len(text) - 2 * keep
        return f"{head}\n\n... [middle {dropped} chars truncated by _cap_observation] ...\n\n{tail}"

    @staticmethod
    def _one_line_gist(role: str, content: str, width: int = 140) -> str:
        """Produce a ≤``width``-char single-line summary of a message."""
        flat = " ".join((content or "").split())
        if len(flat) > width:
            flat = flat[: width - 3] + "..."
        return f"{role}: {flat}"

    def _prune_messages(
        self,
        messages: list[dict],
        keep_recent_pairs: int = 6,
    ) -> list[dict]:
        """Return a pruned copy of ``messages``.

        The first ``PROTECTED_PREFIX_LEN`` entries are always preserved in
        full. From the tail we keep the most recent ``keep_recent_pairs * 2``
        messages verbatim. Anything strictly between those two windows is
        compressed into a single synthetic user message that lists a one-line
        gist per pruned entry. If the middle is empty the list is returned
        unchanged (by identity), which lets callers cheaply no-op.

        Observations inside the kept tail are left alone — they are assumed
        to have been capped by :py:meth:`_cap_observation` at append time.
        """
        prefix_len = min(self.PROTECTED_PREFIX_LEN, len(messages))
        tail_len = keep_recent_pairs * 2
        if len(messages) <= prefix_len + tail_len:
            return messages

        prefix = messages[:prefix_len]
        middle = messages[prefix_len : len(messages) - tail_len]
        tail = messages[len(messages) - tail_len :]

        if not middle:
            return messages

        gist_lines = ["[Pruned history — older steps condensed to one-line gists]"]
        for i, msg in enumerate(middle, start=1):
            gist_lines.append(f"  {i:>2}. {self._one_line_gist(msg.get('role', '?'), msg.get('content', ''))}")
        gist_lines.append(
            "[End of pruned history. Full trajectory is still carried in the agent's "
            "trajectory buffer and the recent turns below.]"
        )

        synthetic = {"role": "user", "content": "\n".join(gist_lines)}
        return prefix + [synthetic] + tail

    # -----------------------------------------------------------------
    # Single-turn (reviewer, consolidator)
    # -----------------------------------------------------------------

    def run_single_turn(
        self,
        user_content: str,
        response_format: type[BaseModel],
    ) -> tuple[Optional[BaseModel], str]:
        self._beat(0)
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_content},
        ]

        raw_json = self._call_api(messages, response_format)
        print(f"      [run_single_turn] Got raw response: {raw_json[:300]}")
        parsed = self._parse_response(raw_json, response_format, messages)
        print(f"      [run_single_turn] Parsed: {type(parsed).__name__}, mode={getattr(parsed, 'mode', 'N/A')}")
        return parsed, raw_json

    # -----------------------------------------------------------------
    # Brainstormer loop (v2.3 — with context tools)
    # -----------------------------------------------------------------

    def run_brainstormer(
        self,
        user_content: str,
        context_tools: Optional[dict[str, Any]] = None,
    ) -> tuple[Optional[BrainstormerOutput], str]:
        """
        Two-phase brainstormer loop with context management tools.

        Phase 1 (Explore): The brainstormer uses actions like run_bash_readonly,
        recall, forget, pin, database_query, matrix_send, etc.

        Phase 2 (Decide): When action='decide', parse the decision field as
        BrainstormerOutput and return.

        Args:
            user_content: Assembled context from ContextBuilder
            context_tools: Dict mapping tool names to callables for context management.
                           Keys: "recall", "forget", "pin", "unpin", "summarize_and_replace"
                           Each takes a string arg and returns a string observation.
        """
        # Merge context tools with existing tools
        all_tools = dict(self.tools)
        if context_tools:
            all_tools.update(context_tools)

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_content},
        ]

        trajectory = ""
        step = 0

        while step < self.max_steps:
            step += 1
            self._beat(step)
            print(f"      [Brainstormer Step {step}/{self.max_steps}]")

            # Phase-transition nudges for explicit budget partitioning
            if step == 5:
                messages.append({
                    "role": "user",
                    "content": "🔄 END OF PHASE 1 (Context). Transitioning to Phase 2 (Exploration). "
                               "You should now be examining the codebase and generating distinct approaches."
                })
            elif step == 18:
                messages.append({
                    "role": "user",
                    "content": "🔄 END OF PHASE 2 (Exploration). Transitioning to Phase 3 (Ideation). "
                               "Time to evaluate your approaches and identify the best strategy."
                })
            elif step == 26:
                messages.append({
                    "role": "user",
                    "content": "🔄 END OF PHASE 3 (Ideation). Transitioning to Phase 4 (Decision). "
                               "Finalize your BrainstormerOutput JSON now."
                })
            elif step == 29:
                messages.append({
                    "role": "user",
                    "content": "⚠️ FINAL STEP APPROACHING. You have 1 step left after this. "
                               "Set action='decide' with your final BrainstormerOutput."
                })

            raw_json = self._call_api(messages, BrainstormerAction)
            parsed = self._parse_response(raw_json, BrainstormerAction, messages)

            if parsed is None:
                print("⚠️  Brainstormer action parse failed.")
                return None, trajectory

            messages.append({"role": "assistant", "content": raw_json})
            trajectory += f"\n\n--- Step {step} ---\nThought: {parsed.thought_process}\nAction: {parsed.action}"

            # === DECIDE ===
            if parsed.action == "decide":
                decision_json = parsed.decision
                if not decision_json or not decision_json.strip():
                    print("⚠️  Brainstormer said 'decide' but decision field is empty.")
                    return None, trajectory

                try:
                    final_output = BrainstormerOutput.model_validate_json(
                        _sanitize_json_string(decision_json)
                    )
                    print(f"      [Brainstormer decided]: mode={final_output.mode}")
                    trajectory += f"\nDecision: {decision_json[:300]}"
                    return final_output, trajectory
                except Exception as e:
                    print(f"⚠️  Failed to parse brainstormer decision: {e}")
                    print(f"      Raw decision: {decision_json[:300]}")
                    messages.append({
                        "role": "user",
                        "content": f"Your decision field was not valid BrainstormerOutput JSON. Error: {e}\n"
                                   f"Please try again with action='decide' and valid JSON."
                    })
                    continue

            # === TOOL DISPATCH ===
            observation = self._dispatch_brainstormer_action(parsed, all_tools)
            trajectory += f"\n{observation[:500]}"
            capped_observation = self._cap_observation(observation, self.MAX_OBS_CHARS)
            messages.append({
                "role": "user",
                "content": f"Observation:\n{capped_observation}\n\nContinue exploring or make your decision."
            })

            # Keep the message list bounded by compressing anything older
            # than the last ~6 exchange pairs. See _prune_messages docstring.
            messages = self._prune_messages(messages, keep_recent_pairs=6)

        # Hit step limit — force a decision
        print(f"⚠️  Brainstormer hit step limit ({self.max_steps}). Forcing final decision...")
        self._beat(self.max_steps + 1)
        messages.append({
            "role": "user",
            "content": "You have exhausted your steps. You MUST set action='decide' NOW. "
                       "Produce a valid BrainstormerOutput JSON based on what you've gathered."
        })
        try:
            raw_json = self._call_api(messages, BrainstormerAction)
            parsed = self._parse_response(raw_json, BrainstormerAction, messages)
            if parsed and parsed.action == "decide" and parsed.decision:
                final_output = BrainstormerOutput.model_validate_json(
                    _sanitize_json_string(parsed.decision)
                )
                print(f"      [Brainstormer decided (forced)]: mode={final_output.mode}")
                trajectory += f"\n\n--- Forced Decision ---\n{parsed.decision[:300]}"
                return final_output, trajectory
        except Exception as e:
            print(f"⚠️  Forced decision failed: {e}")

        print(f"⚠️  Brainstormer could not produce a decision even when forced.")
        return None, trajectory

    def _dispatch_brainstormer_action(
        self,
        parsed: BrainstormerAction,
        tools: dict[str, Any],
    ) -> str:
        """Dispatch a brainstormer explore-phase action to the right tool."""

        action = parsed.action

        if action == "run_bash_readonly":
            command = parsed.bash_command or ""
            print(f"      [Exploring]: {command[:120]}")
            if "bash_readonly" in tools:
                return tools["bash_readonly"](command)
            return '{"returncode": 1, "output": "No bash_readonly tool available"}'

        elif action == "database_query":
            sql = parsed.sql_query or ""
            print(f"      [DB Query]: {sql[:120]}")
            if "database_query" in tools:
                return tools["database_query"](sql)
            return '{"error": "No database_query tool available"}'

        elif action == "matrix_send":
            msg = parsed.message or ""
            print(f"      [Matrix]: {msg[:120]}")
            if "matrix_send" in tools:
                return tools["matrix_send"](msg)
            return '{"error": "No matrix_send tool available"}'

        elif action == "recall":
            query = parsed.query or ""
            print(f"      [Recall]: {query[:120]}")
            if "recall" in tools:
                return tools["recall"](query)
            return '{"error": "No recall tool available"}'

        elif action == "forget":
            section = parsed.section_name or ""
            print(f"      [Forget]: {section}")
            if "forget" in tools:
                return tools["forget"](section)
            return '{"error": "No forget tool available"}'

        elif action == "pin":
            mem_id = parsed.memory_id or ""
            print(f"      [Pin]: {mem_id}")
            if "pin" in tools:
                return tools["pin"](mem_id)
            return '{"error": "No pin tool available"}'

        elif action == "unpin":
            mem_id = parsed.memory_id or ""
            print(f"      [Unpin]: {mem_id}")
            if "unpin" in tools:
                return tools["unpin"](mem_id)
            return '{"error": "No unpin tool available"}'

        elif action == "summarize_and_replace":
            section = parsed.section_name or ""
            print(f"      [Summarize]: {section}")
            if "summarize_and_replace" in tools:
                return tools["summarize_and_replace"](section)
            return '{"error": "No summarize_and_replace tool available"}'

        else:
            return f'{{"error": "Unknown action: {action}"}}'

    # -----------------------------------------------------------------
    # Worker agentic loop (unchanged from v2.0)
    # -----------------------------------------------------------------

    def run_agentic(
        self,
        user_content: str,
        response_format: type[BaseModel],
        tool_dispatch: Optional[dict[str, str]] = None,
    ) -> tuple[BaseModel, str]:
        """
        Multi-step agentic loop. Used by worker.

        The agent produces structured JSON at each step. If the JSON includes
        a tool action (e.g., action='run_bash'), the corresponding tool is called
        and the observation is fed back as a user message.
        """
        if tool_dispatch is None:
            tool_dispatch = {"run_bash": "bash"}

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_content},
        ]

        trajectory = ""
        step = 0

        while step < self.max_steps:
            step += 1
            self._beat(step)
            print(f"      [{self.role.capitalize()} Step {step}/{self.max_steps}]")

            if hasattr(response_format, '__fields__') and 'action' in response_format.__fields__:
                if step == self.max_steps - 1:
                    messages.append({
                        "role": "user",
                        "content": "⚠️ You have 1 step remaining. You MUST set action='finish' now "
                                   "with your deliverables, or action='stuck' if you cannot complete. "
                                   "Put all evidence from your previous steps into the 'deliverables' field."
                    })

            raw_json = self._call_api(messages, response_format)
            parsed = self._parse_response(raw_json, response_format, messages)

            if parsed is None:
                return self._make_stuck_output(
                    response_format, trajectory, "Failed to parse model output after retry."
                )

            messages.append({"role": "assistant", "content": raw_json})
            trajectory += f"\n\n--- Step {step} ---\n"

            if hasattr(parsed, 'action'):
                trajectory += f"Thought: {getattr(parsed, 'thought_process', '')}\nAction: {parsed.action}"

                if parsed.action in ("finish", "stuck"):
                    if hasattr(parsed, 'trajectory_summary'):
                        parsed.trajectory_summary = trajectory + f"\nSummary: {parsed.trajectory_summary or ''}"
                    return parsed, trajectory

                action_name = parsed.action
                tool_key = tool_dispatch.get(action_name)

                if tool_key and tool_key in self.tools:
                    command = getattr(parsed, 'bash_command', None) or ""
                    print(f"      [Executing]: {command[:120]}")
                    observation = self.tools[tool_key](command)
                    trajectory += f"\nCommand: {command}\nObservation:\n{observation}"
                    capped_observation = self._cap_observation(observation, self.MAX_OBS_CHARS)
                    messages.append({
                        "role": "user",
                        "content": f"Observation:\n{capped_observation}\n\nWhat is your next action?"
                    })
                else:
                    messages.append({
                        "role": "user",
                        "content": f"Unknown action '{action_name}'. Use one of: {list(tool_dispatch.keys()) + ['finish', 'stuck']}"
                    })

                # Keep prompt size bounded across long worker loops.
                messages = self._prune_messages(messages, keep_recent_pairs=6)

            elif hasattr(parsed, 'mode'):
                trajectory += f"Mode: {parsed.mode}"
                return parsed, trajectory

            else:
                return parsed, trajectory

        return self._make_stuck_output(
            response_format, trajectory, f"Hit max steps limit ({self.max_steps})."
        )

    # -----------------------------------------------------------------
    # API / parsing / error recovery (unchanged from v2.0)
    # -----------------------------------------------------------------

    def _call_api(self, messages: list[dict], response_format: type[BaseModel]) -> str:
        import time as _time

        prompt_chars = sum(len(m.get("content", "")) for m in messages)
        print(f"      [API Call] {self.role} | ~{prompt_chars} chars prompt | model={self.model}")

        try:
            t0 = _time.time()
            print(f"      [API Call] Trying beta.parse...")
            response = self.client.beta.chat.completions.parse(
                model=self.model,
                messages=messages,
                response_format=response_format,
                temperature=self.temperature,
            )
            elapsed = _time.time() - t0
            content = response.choices[0].message.content
            print(f"      [API Call] beta.parse succeeded in {elapsed:.1f}s ({len(content)} chars response)")
            return content

        except Exception as e:
            print(f"      [API Call] beta.parse failed: {type(e).__name__}: {str(e)[:200]}")
            schema_str = json.dumps(response_format.model_json_schema(), indent=2)
            augmented_messages = messages.copy()
            augmented_messages.append({
                "role": "system",
                "content": f"\n\nYou MUST return raw JSON matching this schema:\n{schema_str}"
            })

            try:
                t0 = _time.time()
                print(f"      [API Call] Trying fallback json_object mode...")
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=augmented_messages,
                    response_format={"type": "json_object"},
                    temperature=self.temperature,
                )
                elapsed = _time.time() - t0
                content = response.choices[0].message.content
                print(f"      [API Call] Fallback succeeded in {elapsed:.1f}s ({len(content)} chars response)")
                return content
            except Exception as fallback_e:
                print(f"      [API Call] Fallback also failed: {type(fallback_e).__name__}: {str(fallback_e)[:200]}")
                raise

    def _parse_response(
        self,
        raw_json: str,
        response_format: type[BaseModel],
        messages: list[dict],
    ) -> Optional[BaseModel]:
        # F1 fix: sanitize control characters before pydantic parse.
        # The model occasionally emits literal 0x00–0x1F bytes inside string
        # fields which json.loads rejects with "Invalid control character".
        # Historically ~3.7% of brainstormer steps died to this.
        sanitized = _sanitize_json_string(raw_json)
        try:
            return response_format.model_validate_json(sanitized)
        except Exception as first_error:
            print(f"      [Format Error]: {first_error}")

            recovery_msg = FORMAT_ERROR_TEMPLATE.format(
                error=str(first_error),
                schema=json.dumps(response_format.model_json_schema(), indent=2),
            )
            recovery_messages = messages + [
                {"role": "assistant", "content": raw_json},
                {"role": "user", "content": recovery_msg},
            ]

            try:
                retry_json = self._call_api(recovery_messages, response_format)
                return response_format.model_validate_json(
                    _sanitize_json_string(retry_json)
                )
            except Exception as retry_error:
                print(f"      [Format Recovery Failed]: {retry_error}")
                return None

    @staticmethod
    def _make_stuck_output(
        response_format: type[BaseModel],
        trajectory: str,
        reason: str,
    ) -> tuple[BaseModel, str]:
        if response_format == WorkerAction:
            deliverables_from_trajectory = trajectory[-3000:] if len(trajectory) > 3000 else trajectory
            return WorkerAction(
                thought_process=reason,
                action="stuck",
                bash_command=None,
                deliverables=f"(Worker hit step limit. Partial trajectory follows)\n{deliverables_from_trajectory}",
                trajectory_summary=trajectory + f"\n\nError: {reason}",
            ), trajectory

        raise RuntimeError(f"Agent stuck with unhandled response format: {response_format}")
