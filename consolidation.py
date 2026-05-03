"""
Consolidation engine for the cognitive pipeline — v2.3

Processes raw chronicle data (messages + completed tasks) into structured,
searchable memory entries. Runs at the top of every main loop iteration.

Design:
  - Fetches a small batch of unprocessed chronicle entries
  - Calls the consolidation LLM to extract structured memory entries
  - Stores entries with FTS5 indexing
  - Handles supersession (new entries replacing contradicted old ones)
  - Advances the cursor on success

The engine is designed to be interruptible — if processing is aborted
mid-batch (e.g., new message arrives), the cursor doesn't advance and
the same batch will be reprocessed next iteration.
"""

import json
import traceback
from typing import Optional

from pydantic import BaseModel

from db import MiniDatabase
from prompt_loader import PromptLoader


class MemoryEntry(BaseModel):
    """A single memory entry extracted from chronicle data."""
    content: str
    category: str = "fact"
    tags: str = ""
    supersedes: Optional[str] = None


class ConsolidationResponse(BaseModel):
    """Response format for consolidation LLM calls."""
    entries: list[MemoryEntry]


class ConsolidationEngine:
    """
    Processes raw chronicle data into semantic memory entries.

    Called once per main loop iteration. Processes a small batch to keep
    latency low — the system shouldn't feel sluggish because of memory
    consolidation.
    """

    def __init__(
        self,
        db: MiniDatabase,
        prompt_loader: PromptLoader,
        agent_runner,  # AgentRunner instance for LLM calls
        max_messages_per_batch: int = 10,
        max_tasks_per_batch: int = 3,
    ):
        self.db = db
        self.loader = prompt_loader
        self.runner = agent_runner
        self.max_messages = max_messages_per_batch
        self.max_tasks = max_tasks_per_batch

    def run_consolidation_pass(self) -> bool:
        """
        Run one consolidation pass. Returns True if any entries were processed.

        This method is safe to call every iteration — if there's nothing to
        process, it returns False immediately with no LLM calls.
        """
        did_work = False

        # Scratchpad distillation runs every iteration regardless of
        # chronicle state. Done-goal pads are short-lived; we want them
        # to land in memory promptly so goal-scoped retrieval can pick
        # the distilled facts up on the next strategic cycle.
        try:
            if self._distill_scratchpads() > 0:
                did_work = True
        except Exception as e:
            print(f"⚠️  Scratchpad distillation error (non-fatal): {type(e).__name__}: {e}")
            traceback.print_exc()

        # Quick check: anything to process?
        if not self.db.has_unconsolidated_data():
            return did_work

        # Gather the batch
        batch = self._gather_batch()
        if not batch["messages"] and not batch["tasks"]:
            return False

        print(f"🧠 Consolidating: {len(batch['messages'])} messages, {len(batch['tasks'])} tasks")

        try:
            # Format batch as text for the LLM
            batch_text = self._format_batch(batch)

            # Get existing memories that might be related (for contradiction detection)
            existing_context = self._get_related_existing_memories(batch)

            # Build the consolidation prompt
            user_content = self._build_consolidation_prompt(batch_text, existing_context)

            # Call the LLM
            raw_response = self._call_consolidation_llm(user_content)
            if raw_response is None:
                print("⚠️  Consolidation LLM returned None. Will retry next iteration.")
                return False

            # Parse the response
            entries = self._parse_response(raw_response)
            if entries is None:
                print("⚠️  Failed to parse consolidation response. Will retry next iteration.")
                return False

            if not entries:
                print("   No entries extracted (batch was trivial).")
            else:
                # Store the entries
                self._store_entries(entries, batch)
                print(f"   ✅ Stored {len(entries)} memory entries.")

            # Advance cursor — only on success
            self._advance_cursor(batch)
            return True

        except Exception as e:
            print(f"⚠️  Consolidation error: {type(e).__name__}: {e}")
            traceback.print_exc()
            # Don't advance cursor — batch will be retried
            return False

    def _distill_scratchpads(self) -> int:
        """Distill done-goal scratchpads into goal-tagged memory entries.

        Idempotent: a pad only appears in the work list while it has
        non-empty content, so a partial distillation re-runs next
        iteration and the memory layer's duplicate detection absorbs
        the overlap.
        """
        pads = self.db.get_scratchpads_to_distill()
        if not pads:
            return 0
        distilled = 0
        for pad in pads:
            goal_id = pad["goal_id"]
            description = pad.get("description") or "(no description)"
            content = pad.get("content") or ""
            print(f"🧪 Distilling scratchpad for done goal {goal_id} "
                  f"({len(content)} chars)")
            try:
                user_content = self._build_scratchpad_distillation_prompt(
                    goal_id=goal_id,
                    description=description,
                    content=content,
                )
                raw_response = self._call_consolidation_llm(user_content)
                if raw_response is None:
                    print(f"⚠️  Distillation LLM returned None for goal {goal_id}; will retry.")
                    continue
                entries = self._parse_response(raw_response)
                if entries is None:
                    print(f"⚠️  Failed to parse distillation response for goal {goal_id}; will retry.")
                    continue
                stored = 0
                for entry in entries:
                    try:
                        self.db.create_memory_entry(
                            content=entry["content"],
                            category=entry["category"],
                            tags=entry.get("tags", "") or "scratchpad",
                            source_refs=f"scratchpad:{goal_id}",
                            goal_id=goal_id,
                            supersedes=entry.get("supersedes"),
                        )
                        stored += 1
                    except Exception as e:
                        print(f"⚠️  Failed to store distilled entry for goal {goal_id}: {e}")
                # Clear pad even if zero entries were stored — the LLM
                # judged the pad held nothing durable, and leaving the
                # content makes the same call repeat next iteration.
                self.db.clear_scratchpad(goal_id)
                distilled += 1
                print(f"   ✅ Distilled goal {goal_id} into {stored} memory entries; pad cleared.")
            except Exception as e:
                print(f"⚠️  Distillation error for goal {goal_id}: {type(e).__name__}: {e}")
                traceback.print_exc()
        return distilled

    def _build_scratchpad_distillation_prompt(
        self, goal_id: str, description: str, content: str
    ) -> str:
        return (
            "=== SCRATCHPAD DISTILLATION ===\n"
            f"Goal {goal_id} just transitioned to status='done'. Its "
            "scratchpad accumulated decisions, considered-and-rejected "
            "approaches, and intermediate notes during work on this "
            "goal. Extract durable facts, patterns, or preferences "
            "worth carrying forward into long-term memory. Drop "
            "ephemeral todos and step-by-step scratch work that no "
            "longer matters now that the goal is done. Output the same "
            "memory-entry JSON shape used for ordinary consolidation.\n"
            "\n"
            f"=== GOAL DESCRIPTION ===\n{description}\n"
            "\n"
            f"=== SCRATCHPAD CONTENT ===\n{content}\n"
        )

    def _gather_batch(self) -> dict:
        """Gather a batch of unprocessed chronicle entries."""
        messages = self.db.get_unconsolidated_messages(limit=self.max_messages)
        tasks = self.db.get_unconsolidated_tasks(limit=self.max_tasks)
        return {"messages": messages, "tasks": tasks}

    def _format_batch(self, batch: dict) -> str:
        """Format a batch of chronicle entries as readable text for the LLM."""
        parts = []

        if batch["messages"]:
            parts.append("=== MESSAGES ===")
            for msg in batch["messages"]:
                sender = msg.get("sender", "unknown")
                content = msg.get("content", "")
                timestamp = msg.get("created_at", "")
                parts.append(f"[{timestamp}] {sender}: {content}")

        if batch["tasks"]:
            parts.append("\n=== COMPLETED TASKS ===")
            for task in batch["tasks"]:
                parts.append(f"\nTask: {task.get('goal', '(no goal)')}")
                parts.append(f"  Status: {task.get('status', 'unknown')}")
                if task.get("result_summary"):
                    # Truncate long summaries
                    summary = task["result_summary"]
                    if len(summary) > 2000:
                        summary = summary[:2000] + "... [truncated]"
                    parts.append(f"  Result: {summary}")
                if task.get("deliverables"):
                    parts.append(f"  Deliverables: {task['deliverables']}")

        return "\n".join(parts)

    def _get_related_existing_memories(self, batch: dict) -> str:
        """
        Search for existing memories that might be related to this batch.
        Returns formatted context string or empty string if none found.
        """
        # Extract key terms from the batch
        terms = []
        for msg in batch.get("messages", []):
            content = msg.get("content", "")
            # Simple extraction: first few words of content
            words = content.split()[:5]
            terms.extend(words)

        for task in batch.get("tasks", []):
            goal = task.get("goal", "")
            words = goal.split()[:5]
            terms.extend(words)

        # Remove duplicates and very short terms
        terms = list(set(t.lower() for t in terms if len(t) > 3))

        if not terms:
            return ""

        # Search for related memories
        related = []
        for term in terms[:3]:  # Limit to first 3 terms
            results = self.db.search_memories(term, limit=3)
            for r in results:
                related.append(f"- [{r.get('category', 'fact')}] {r.get('content', '')[:200]}")

        if not related:
            return ""

        # Deduplicate
        related = list(set(related))
        return "\n".join(related[:5])  # Limit context

    def _build_consolidation_prompt(self, batch_text: str, existing_context: str) -> str:
        """Build the user content for the consolidation LLM call."""
        system_prompt = self.loader.load("consolidator")

        user_parts = []
        if existing_context:
            user_parts.append("=== EXISTING RELATED MEMORIES ===")
            user_parts.append(existing_context)
            user_parts.append("")

        user_parts.append("=== NEW DATA TO PROCESS ===")
        user_parts.append(batch_text)

        return "\n".join(user_parts)

    def _call_consolidation_llm(self, user_content: str) -> Optional[str]:
        """Call the LLM with the consolidation prompt."""
        try:
            response, _ = self.runner.run_single_turn(
                user_content=user_content,
                response_format=ConsolidationResponse,
            )
            # Extract entries from the response object and convert to JSON string
            # Debug: log entries without tags
            for entry in response.entries:
                if not entry.tags:
                    print(f"⚠️  LLM returned entry without tags: {entry.content[:60]}...")
            return json.dumps({"entries": [e.model_dump() for e in response.entries]})
        except Exception as e:
            print(f"⚠️  LLM call failed: {e}")
            return None

    def _parse_response(self, raw: str) -> Optional[list[dict]]:
        """Parse the LLM's JSON response into a list of memory entry dicts."""
        try:
            # Strip markdown fences if present
            cleaned = raw.strip()
            if cleaned.startswith("```"):
                # Remove opening fence
                cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned[3:]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3]
            cleaned = cleaned.strip()

            parsed = json.loads(cleaned)

            # Handle both {"entries": [...]} and bare [...] formats
            if isinstance(parsed, dict):
                if "entries" in parsed:
                    parsed = parsed["entries"]
                elif "memory_entries" in parsed:
                    parsed = parsed["memory_entries"]
                elif "content" in parsed:
                    # LLM returned a single entry as a bare dict instead of [dict]
                    parsed = [parsed]
                else:
                    # Single-key dict with a list value? Try to extract.
                    values = list(parsed.values())
                    if len(values) == 1 and isinstance(values[0], list):
                        parsed = values[0]
                    else:
                        print(f"⚠️  Unexpected JSON structure: {list(parsed.keys())}")
                        return None

            if not isinstance(parsed, list):
                print(f"⚠️  Expected list, got {type(parsed).__name__}")
                return None

            # Validate each entry has required fields
            valid_entries = []
            for entry in parsed:
                if not isinstance(entry, dict):
                    continue
                if "content" not in entry:
                    continue
                # Defaults for optional fields
                entry.setdefault("category", "fact")
                entry.setdefault("tags", "")
                # Convert tags to string if it is a list
                if isinstance(entry["tags"], list):
                    entry["tags"] = ", ".join(entry["tags"])
                elif entry["tags"] is None:
                    entry["tags"] = ""
                # Log if tags are empty (for debugging)
                if not entry["tags"] or entry["tags"].strip() == "":
                    print(f"⚠️  Entry has empty tags, content: {entry['content'][:60]}...")
                entry.setdefault("supersedes", None)
                # Validate category
                if entry["category"] not in ("fact", "pattern", "episode", "preference"):
                    entry["category"] = "fact"
                valid_entries.append(entry)

            return valid_entries

        except json.JSONDecodeError as e:
            print(f"⚠️  JSON parse error: {e}")
            print(f"   Raw response (first 300 chars): {raw[:300]}")
            return None

    def _store_entries(self, entries: list[dict], batch: dict):
        """Store extracted memory entries in the database."""
        # Determine the source timestamp from the batch
        timestamps = []
        for msg in batch.get("messages", []):
            if msg.get("created_at"):
                timestamps.append(msg["created_at"])
        for task in batch.get("tasks", []):
            if task.get("updated_at"):
                timestamps.append(task["updated_at"])
        # Use the midpoint of the batch as the source timestamp
        source_ts = max(timestamps) if timestamps else None

        for entry in entries:
            try:
                result = self.db.create_memory_entry(
                    content=entry["content"],
                    category=entry["category"],
                    tags=entry.get("tags", ""),
                    source_refs="consolidation",
                    source_timestamp=source_ts,
                    supersedes=entry.get("supersedes"),
                )
                if result.get("is_duplicate"):
                    existing_id = result.get("existing_id")
                    print(f"🔄 Duplicate detected, consolidated with existing entry {existing_id}")
            except Exception as e:
                print(f"⚠️  Failed to store memory entry: {e}")

    def _advance_cursor(self, batch: dict):
        """Advance the consolidation cursor past the processed batch."""
        last_msg_id = 0
        if batch["messages"]:
            last_msg_id = max(m["id"] for m in batch["messages"])

        last_task_time = "1970-01-01 00:00:00"
        if batch["tasks"]:
            times = [t.get("updated_at", "1970-01-01 00:00:00") for t in batch["tasks"]]
            last_task_time = max(times)

        self.db.advance_consolidation_cursor(last_msg_id, last_task_time)


class ConsolidationEngineOffline:
    """
    Offline/testing version that doesn't require an LLM.
    Useful for testing the batch gathering and cursor logic without API calls.
    """

    def __init__(self, db: MiniDatabase):
        self.db = db

    def run_consolidation_pass(self) -> bool:
        if not self.db.has_unconsolidated_data():
            return False

        messages = self.db.get_unconsolidated_messages(limit=10)
        tasks = self.db.get_unconsolidated_tasks(limit=3)

        print(f"[Offline consolidation] Would process {len(messages)} msgs, {len(tasks)} tasks")

        # Advance cursor without actually extracting
        last_msg_id = max((m["id"] for m in messages), default=0)
        last_task_time = max(
            (t.get("updated_at", "1970-01-01 00:00:00") for t in tasks),
            default="1970-01-01 00:00:00"
        )
        self.db.advance_consolidation_cursor(last_msg_id, last_task_time)
        return True
