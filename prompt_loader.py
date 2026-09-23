"""
Prompt loader for the cognitive pipeline — v2.4

Loads base prompts from YAML files and assembles them with runtime context
at invocation time.

Changes from v2.3:
  - assemble_worker_prompt: enhanced retry context with attempt number,
    trajectory summary (first 3 steps), and explicit strategy change instruction
  - assemble_brainstormer_prompt: REMOVED (replaced by ContextBuilder in context.py)
  - assemble_reviewer_prompt: unchanged
  - New: assemble_summarization_prompt for summarize_and_replace tool
"""

import hashlib
import yaml
from pathlib import Path
from typing import Optional


class PromptLoader:
    """Loads and caches prompt configurations from YAML files."""

    def __init__(self, prompts_dir: str = "prompts"):
        self.prompts_dir = Path(prompts_dir)
        self._cache: dict[str, dict] = {}
        # sha256 of the raw file bytes for each role, recorded the last time
        # that role was read from disk. This is the canonical "loaded_hash"
        # the promote-and-confirm flow compares against the staged/live hashes
        # to decide in_effect (PROMOTE_CONFIRM_MVP_SPEC §5.1). Kept in lockstep
        # with _cache: both are populated on load and both cleared on reload.
        self._hashes: dict[str, str] = {}

        if not self.prompts_dir.exists():
            raise FileNotFoundError(
                f"Prompts directory not found: {self.prompts_dir.resolve()}\n"
                f"Expected YAML files: brainstormer.yaml, worker.yaml, reviewer.yaml, consolidation.yaml"
            )

    def load(self, role: str) -> dict:
        """Load prompt config for a given role."""
        if role in self._cache:
            return self._cache[role]

        yaml_path = self.prompts_dir / f"{role}.yaml"
        if not yaml_path.exists():
            raise FileNotFoundError(
                f"No prompt file found for role '{role}' at {yaml_path.resolve()}"
            )

        # Read raw bytes so we can hash exactly what's on disk (the canonical
        # hash everywhere is sha256 of the raw file bytes) before parsing.
        raw_bytes = yaml_path.read_bytes()
        config = yaml.safe_load(raw_bytes)

        required = ["role", "system_prompt"]
        for field in required:
            if field not in config:
                raise ValueError(f"Prompt YAML for '{role}' missing required field: {field}")

        config.setdefault("max_steps", 1)
        config.setdefault("temperature", 0.2)
        config.setdefault("tools", [])

        self._cache[role] = config
        self._hashes[role] = hashlib.sha256(raw_bytes).hexdigest()
        return config

    def get_system_prompt(self, role: str) -> str:
        return self.load(role)["system_prompt"]

    def get_max_steps(self, role: str) -> int:
        return self.load(role)["max_steps"]

    def get_temperature(self, role: str) -> float:
        return self.load(role)["temperature"]

    def _extract_trajectory_summary(self, trajectory_log: list[dict], max_steps: int = 3) -> str:
        """
        Extract a summary of the first N steps from trajectory log.
        Returns formatted string showing what was attempted.
        """
        if not trajectory_log:
            return "No previous trajectory available."
        
        summary_parts = []
        for i, step in enumerate(trajectory_log[:max_steps], 1):
            action = step.get("action", "unknown")
            thought = step.get("thought_process", "")
            # Truncate thought to first sentence or 100 chars
            if thought:
                thought = thought.split(".")[0][:100] + "..." if len(thought) > 100 else thought
            summary_parts.append(f"Step {i}: [{action}] {thought}")
        
        return "\n".join(summary_parts)

    def assemble_worker_prompt(
        self,
        task_goal: str,
        task_context: str,
        success_criteria: str,
        previous_verdict: Optional[str] = None,
        attempt_number: int = 1,
        trajectory_log: Optional[list[dict]] = None,
        worker_notes: Optional[str] = None,
    ) -> str:
        """
        Assemble a complete worker user-message from components.

        worker_notes: pre-rendered notes other workers left on this goal
        (worker_notes.render_notes). Placed after Context so the worker reads
        its assignment first and the notes as leads on it.

        The system prompt comes from the YAML file.
        This method builds the user-turn content that the worker receives.

        Changes from v2.3:
          - Added attempt_number and trajectory_log parameters for richer retry context
          - Extracts first 3 steps from trajectory_log to show what was attempted
          - Requires workers to articulate previous approach, failure reason, and new strategy
        """
        parts = []

        parts.append(f"## Task Goal\n\n{task_goal}")

        if task_context and task_context.strip():
            parts.append(f"## Context\n\n{task_context}")

        if worker_notes and worker_notes.strip():
            parts.append(f"## Notes From Other Workers\n\n{worker_notes}")

        parts.append(f"## Success Criteria\n\n{success_criteria}")

        if previous_verdict and previous_verdict.strip():
            parts.append(
                f"## Previous Attempt (Attempt #{attempt_number})\n\n"
                f"This is a retry of a previously failed task. The previous attempt "
                f"was rejected by the reviewer for the following reasons:\n\n"
                f"{previous_verdict}\n\n"
                f"### Previous Approach Summary\n\n"
                f"{self._extract_trajectory_summary(trajectory_log or [])}\n\n"
                f"### REQUIRED: Strategy Change Declaration\n\n"
                f"In your first thought_process, you MUST explicitly state:\n"
                f"1. What approach was used in the previous attempt\n"
                f"2. Why that approach failed (based on the verdict above)\n"
                f"3. What different approach you will take this time\n\n"
                f"Do NOT repeat the same approach. Identify what assumption "
                f"was wrong and take a different path."
            )

        prompt_str = "\n\n---\n\n".join(parts)
        
        # Log agent context if db is available
        if hasattr(self, 'db') and self.db:
            context_sections = {
                "task_goal": {"content_preview": task_goal[:200] if task_goal else "", "tokens": len(task_goal) // 4},
                "task_context": {"content_preview": task_context[:200] if task_context else "", "tokens": len(task_context) // 4},
                "success_criteria": {"content_preview": success_criteria[:200] if success_criteria else "", "tokens": len(success_criteria) // 4},
            }
            if previous_verdict:
                context_sections["previous_attempt"] = {"content_preview": previous_verdict[:200], "tokens": len(previous_verdict) // 4}
            if worker_notes:
                context_sections["worker_notes"] = {"content_preview": worker_notes[:200], "tokens": len(worker_notes) // 4}
            self.db.log_agent_context(
                agent_type="worker",
                task_id=None,
                invocation_type="worker_execution",
                context_sections=context_sections,
                total_tokens=len(prompt_str) // 4,
                full_context_text=prompt_str
            )
        
        return prompt_str

    def assemble_reviewer_prompt(
        self,
        task_goal: str,
        success_criteria: str,
        worker_deliverables: str,
        is_retry: bool = False,
        previous_verdict: Optional[str] = None,
    ) -> str:
        """
        Assemble the reviewer's user-turn content.
        
        Changes from v2.3:
          - Added is_retry and previous_verdict parameters for retry evaluation
        """
        parts = []
        parts.append(f"## Task Goal\n\n{task_goal}")
        parts.append(f"## Success Criteria\n\n{success_criteria}")
        
        if is_retry and previous_verdict:
            parts.append(
                f"## Retry Evaluation Context\n\n"
                f"This is a retry of a previously failed task. Previous verdict:\n"
                f"{previous_verdict}\n\n"
                f"When evaluating, check that:\n"
                f"- The worker's approach is genuinely different from the previous attempt\n"
                f"- The worker explicitly articulated what changed in their strategy\n"
                f"- The same mistakes are not being repeated\n"
                f"If the approach appears identical or the worker did not explain "
                f"their strategy change, FAIL the task."
            )
        
        parts.append(f"## Worker Deliverables\n\n{worker_deliverables}")
        
        prompt_str = "\n\n".join(parts)
        
        # Log agent context if db is available
        if hasattr(self, 'db') and self.db:
            context_sections = {
                "task_goal": {"content_preview": task_goal[:200] if task_goal else "", "tokens": len(task_goal) // 4},
                "success_criteria": {"content_preview": success_criteria[:200] if success_criteria else "", "tokens": len(success_criteria) // 4},
                "worker_deliverables": {"content_preview": worker_deliverables[:200] if worker_deliverables else "", "tokens": len(worker_deliverables) // 4},
            }
            if is_retry and previous_verdict:
                context_sections["retry_context"] = {"content_preview": previous_verdict[:200], "tokens": len(previous_verdict) // 4}
            self.db.log_agent_context(
                agent_type="reviewer",
                task_id=None,
                invocation_type="reviewer_evaluation",
                context_sections=context_sections,
                total_tokens=len(prompt_str) // 4,
                full_context_text=prompt_str
            )
        
        return prompt_str

    def assemble_summarization_prompt(self, content: str, max_tokens: int = 400) -> str:
        """
        Assemble a prompt for the summarize_and_replace tool.
        Used to compress a context section.
        """
        return (
            f"Summarize the following content into approximately {max_tokens} tokens. "
            f"Preserve: key facts, decisions, task IDs, file paths, and status information. "
            f"Drop: verbose descriptions, repeated information, and low-priority details.\n\n"
            f"Content to summarize:\n\n{content}"
        )

    def get_loaded_hash(self, role: str) -> Optional[str]:
        """Return the sha256 of the raw bytes last read for `role`, or None.

        None means the role has not been loaded since construction/reload, so
        the next `load(role)` will read it fresh from disk. The promote-and-
        confirm flow uses this as `loaded_hash` (PROMOTE_CONFIRM_MVP_SPEC §5.3).
        """
        return self._hashes.get(role)

    def reload(self, role: Optional[str] = None):
        """Clear cache and force reload from disk.

        Drops both the parsed-config cache and the recorded raw-bytes hash so
        the next `load` recomputes both — keeping `get_loaded_hash` honest
        about what's actually in memory (the refresh-every-cycle hot-reload).
        """
        if role:
            self._cache.pop(role, None)
            self._hashes.pop(role, None)
        else:
            self._cache.clear()
            self._hashes.clear()
