"""
Memory retrieval and context assembly for the cognitive pipeline — v2.3

Three responsibilities:
  1. Automatic retrieval: build the brainstormer's initial context by searching
     semantic memory (FTS5) and loading pinned entries + goal neighborhood
  2. Context management: tools the brainstormer uses during explore phase to
     refine its context (recall, forget, pin, unpin, summarize_and_replace)
  3. Prompt assembly: combine all context sections into the brainstormer's
     user-turn content with a context manifest

This module replaces the simple assemble_brainstormer_prompt() from v2.0's
prompt_loader with a richer, brainstormer-controllable context system.
"""

import json
import re
from typing import Callable, Optional

from db import MiniDatabase
from timeutil import now_utc, to_local, age, humanize_age, humanize_duration, format_clock


def _render_draft_head(head: str) -> str:
    """Held-draft excerpts are stored with Locutus's item delimiter (a U+001E
    control character), which must never be shown to a model as-is. Imported
    lazily so context.py keeps no import-time dependency on locutus."""
    try:
        from locutus import render_draft
        return render_draft(head or "")
    except Exception:
        return (head or "").replace("\x1e", "---")


# =========================================================================
# Context Manifest — tracks what's loaded and token budget
# =========================================================================

class ContextManifest:
    """
    Tracks loaded context sections, their token counts, and remaining budget.
    The brainstormer sees this as ## Context manifest in its prompt.
    """

    def __init__(self, total_budget: int = 8000):
        self.total_budget = total_budget
        self.sections: dict[str, dict] = {}  # name → {"content": str, "tokens": int, "forgettable": bool}
        # Absolute "now" anchor line (e.g. "Current time: Friday 2026-05-30,
        # 2:23pm PDT (weekday, afternoon)"), rendered at the top of the manifest
        # so the model always knows what time it is. ContextBuilder.build()
        # stamps it via set_time_header(); None until set. Message/work-timing
        # spec §4 Layer 2 item 1.
        self.time_header: Optional[str] = None

    def set_time_header(self, text: Optional[str]):
        """Set the manifest's "now" anchor line. Empty/None clears it."""
        self.time_header = text or None

    def add_section(self, name: str, content: str, forgettable: bool = True):
        tokens = self._estimate_tokens(content)
        self.sections[name] = {
            "content": content,
            "tokens": tokens,
            "forgettable": forgettable,
        }

    # The brainstormer prompt teaches short snake_case section handles
    # (prompts/brainstormer.yaml), but the live sections carry human-readable
    # titles. Three titles differ enough that plain normalization can't bridge
    # them, so they get explicit aliases here. Without this, forget()/
    # summarize_and_replace() on a documented handle silently failed —
    # "Section 'retrieved_memories' not found" — and the agent burned step
    # budget thrashing on context management (observed in job 539740).
    _SECTION_ALIASES = {
        "project_state": "Current focus + Project state",
        "message_history": "Recent messages",
        "recent_messages": "Recent messages",
        "unread_messages": "New messages from Jason",
        "new_messages": "New messages from Jason",
        "inbound_request": "Inbound request from Jason",
        "inbound_packet": "Inbound request from Jason",
    }

    @staticmethod
    def _normalize_name(name: str) -> str:
        """Lowercase and strip everything but [a-z0-9] for tolerant matching."""
        return re.sub(r"[^a-z0-9]", "", name.lower()) if name else ""

    def resolve_section_name(self, name: str) -> Optional[str]:
        """Map a caller-supplied section name to a live section key.

        Tolerant of the snake_case handles documented in the brainstormer
        prompt, case differences, and minor punctuation/spacing variants.
        Returns the actual section key, or None if nothing matches.
        """
        if not name:
            return None
        # 1. exact
        if name in self.sections:
            return name
        # 2. documented alias (snake_case handle → live title)
        alias = self._SECTION_ALIASES.get(name.strip().lower())
        if alias and alias in self.sections:
            return alias
        # 3. normalized match against live section titles
        target = self._normalize_name(name)
        if not target:
            return None
        for key in self.sections:
            if self._normalize_name(key) == target:
                return key
        # 4. normalized match against alias handles
        for handle, actual in self._SECTION_ALIASES.items():
            if self._normalize_name(handle) == target and actual in self.sections:
                return actual
        return None

    def remove_section(self, name: str) -> int:
        """Remove a section. Returns freed tokens. Raises if not forgettable."""
        key = self.resolve_section_name(name)
        section = self.sections.get(key) if key else None
        if not section:
            available = ", ".join(self.sections.keys()) or "(none)"
            raise ValueError(
                f"Section '{name}' not found in context. Available sections: {available}"
            )
        if not section["forgettable"]:
            raise ValueError(f"Section '{key}' is protected and cannot be forgotten")
        freed = section["tokens"]
        del self.sections[key]
        return freed

    def replace_section(self, name: str, new_content: str):
        """Replace a section's content (used by summarize_and_replace)."""
        key = self.resolve_section_name(name)
        if not key:
            available = ", ".join(self.sections.keys()) or "(none)"
            raise ValueError(
                f"Section '{name}' not found in context. Available sections: {available}"
            )
        old_tokens = self.sections[key]["tokens"]
        new_tokens = self._estimate_tokens(new_content)
        self.sections[key]["content"] = new_content
        self.sections[key]["tokens"] = new_tokens
        return old_tokens - new_tokens  # positive = freed tokens

    # Structural mode surfaces current prompt-stack size via this section so
    # the brainstormer can run the wind-down protocol against a measured
    # value rather than introspecting (which K2.6 can't do reliably). The
    # runner refreshes it before every step; the placeholder text shows up
    # only on step 1 before the first refresh and on the initial build.
    PROMPT_SIZE_SECTION_NAME = "Prompt-size status"

    def set_prompt_size_status(
        self, pct_cap: float, soft_cap_tokens: int = 80_000
    ) -> None:
        """Render the prompt's current % of its soft cap into the prompt-size
        section. The cap was a fixed 80K (briefing §16.2); the runner now
        passes prompt_soft_cap_tokens() for the served model
        (ENGINEERING_PRACTICE §11 F4). The default keeps old callers true."""
        content = (
            f"prompt_pct = {pct_cap:.1f}% of the {soft_cap_tokens:,}-token "
            f"soft cap (wind down past 60-70%)"
        )
        if self.PROMPT_SIZE_SECTION_NAME in self.sections:
            self.replace_section(self.PROMPT_SIZE_SECTION_NAME, content)
        else:
            self.add_section(
                self.PROMPT_SIZE_SECTION_NAME, content, forgettable=False
            )

    def get_used_tokens(self) -> int:
        return sum(s["tokens"] for s in self.sections.values())

    def get_remaining_tokens(self) -> int:
        return self.total_budget - self.get_used_tokens()

    def format_manifest(self) -> str:
        """Format the manifest for the brainstormer to read."""
        lines = []
        # "Now" anchor first — absolute clock/date + live timezone + a
        # day-of-week / part-of-day descriptor, so the agent can reason about
        # Jason's life ("late on a weekday") before reading anything else.
        if self.time_header:
            lines.append(self.time_header)
            lines.append("")
        lines.append(
            "Sections loaded (this is an INDEX — the full content of each "
            "section follows below under its own '## <name>' heading; the "
            "'~N tok' figures are sizes, not the content itself):"
        )
        for name, info in self.sections.items():
            flag = ""
            if not info["forgettable"]:
                flag = " [PROTECTED]"
            lines.append(f"  · {name}: ~{info['tokens']} tok{flag}")
        lines.append(f"Budget remaining: ~{self.get_remaining_tokens()} tok")
        lines.append(f"Available context tools: recall, forget, pin, unpin, summarize_and_replace")
        lines.append(
            "forget/summarize_and_replace accept either the exact section name "
            "above or its short handle (e.g. 'message_history', 'project_state', "
            "'retrieved_memories', 'unread_messages')."
        )
        return "\n".join(lines)

    def assemble_user_content(self) -> str:
        """Assemble all sections into the brainstormer's user-turn content."""
        parts = []
        # Manifest first
        parts.append(f"## Context manifest\n\n{self.format_manifest()}")
        # Then each section in order
        for name, info in self.sections.items():
            if info["content"] and info["content"].strip():
                parts.append(f"## {name}\n\n{info['content']}")
        return "\n\n---\n\n".join(parts)

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        """Rough token estimate. ~4 chars per token for English text."""
        if not text:
            return 0
        return max(1, len(text) // 4)


# =========================================================================
# Context Builder — assembles the initial brainstormer context
# =========================================================================

class ContextBuilder:
    """
    Builds the brainstormer's initial context from all sources.
    Called by the orchestrator before each brainstormer invocation.
    """

    def __init__(
        self,
        db: MiniDatabase,
        token_budget: int = 8000,
        promotion_provider: Optional[Callable[[], list]] = None,
        soft_cap_tokens: int = 80_000,
    ):
        self.db = db
        # The manifest's displayed budget. Display only: nothing trims on
        # it, but the model is shown "Budget remaining" and handed `forget`
        # to stay under it, so it must be true. The 8000 default is the old
        # constant; the live loop passes agents.context_budget_tokens(),
        # derived from the served window (ENGINEERING_PRACTICE §11 F5).
        self.token_budget = token_budget
        # The soft cap the structural prompt-size section reports against
        # before the runner's first refresh (agents.prompt_soft_cap_tokens).
        self.soft_cap_tokens = soft_cap_tokens
        # Optional callable returning the open self-change records (evaluated
        # state dicts from PromotionLedger.list_open). When provided and
        # non-empty, build() surfaces a "Pending self-changes" section so the
        # agent sees deployment status every cycle instead of re-deriving it
        # (PROMOTE_CONFIRM_MVP_SPEC §5.6). Decoupled via callable so context.py
        # never imports the ledger.
        self.promotion_provider = promotion_provider

    def build(
        self,
        root_task: Optional[dict] = None,
        unread_messages: Optional[list[dict]] = None,
        project_state_str: Optional[str] = None,
        structural_mode: bool = False,
        walltime_remaining_s: Optional[float] = None,
        inbound_packet: Optional[dict] = None,
    ) -> ContextManifest:
        """
        Build the full context manifest for a brainstormer invocation.

        Args:
            root_task: The active root task (project), or None if no project
            unread_messages: New messages from Jason (already marked as read)
            project_state_str: Formatted project state string
            structural_mode: When True, the goal-context section renders the
                full DAG (forest by DFS through `contributes_to`) rather than
                the default 3-hop neighborhood. The runner flips this on for
                structural-mode cycles per §19 item 2 / §1g item 7.
            walltime_remaining_s: Seconds left in the Slurm allocation (from
                run_cognitive._walltime_remaining()), surfaced in the Work
                timing section. None when unknown (e.g. start time not yet
                initialized). Spec §4 Layer 3.
            inbound_packet: The Locutus §4.6 inbound packet, when this cycle
                was escalated from a message rather than reached by the
                scheduler. Rendered PROTECTED, above the raw messages: it
                carries Jason's verbatim quote (the spec) plus Locutus's
                advisory read, which the quote outranks.

        Returns:
            A ContextManifest with all sections loaded
        """
        manifest = ContextManifest(total_budget=self.token_budget)

        # --- "Now" anchor + live timezone (message/work-timing spec §4) ---
        # Read Jason's live timezone once and reuse it for the manifest header
        # and every message timestamp below. get_jason_timezone() is validated
        # and falls back to the default, so it never raises in the build path.
        jason_tz = self.db.get_jason_timezone()
        manifest.set_time_header(self._format_now_header(jason_tz))

        # --- Prompt-size status (structural mode only) ---
        # Initialised at 0.0%; the runner refreshes it (with the served
        # model's cap) before every API call in run_brainstormer. §19 item 2
        # piece 1 (prompt-size surfacing).
        if structural_mode:
            manifest.set_prompt_size_status(0.0, self.soft_cap_tokens)

        # --- Drift flags (structural mode only) ---
        # Pulled once before goal-context rendering so the full-DAG render
        # can annotate flagged goals inline AND the dedicated Drift-flags
        # section below can list reasons. The consolidator's §1g item 5
        # detector populates these each pass; the structural cycle reads
        # them as "look here" signals (not "do X").
        drift_rows: list[dict] = []
        drift_by_goal: dict[str, list[str]] = {}
        if structural_mode:
            try:
                drift_rows = self.db.get_drift_flags()
                for r in drift_rows:
                    drift_by_goal.setdefault(r["goal_id"], []).append(
                        r["flag_type"]
                    )
            except Exception as e:
                print(f"⚠️  drift-flag context read failed (non-fatal): {e}")

        # --- Goal context (if project is linked to a goal) ---
        goal_id = root_task.get("goal_id") if root_task else None
        if goal_id:
            if structural_mode:
                goal_context = self._format_full_dag_context(
                    goal_id, drift_flags_by_goal=drift_by_goal
                )
            else:
                goal_context = self._format_goal_context(goal_id)
            manifest.add_section("Goal context", goal_context, forgettable=False)

        # --- Drift flags (structural mode only; §1g item 5) ---
        # Lists every currently-flagged goal with its flag types and the
        # reason the consolidator emitted each flag. The brainstormer
        # cross-references this against the full-DAG render (where
        # flagged goals also carry an inline "🚩" annotation) when
        # deciding whether the flagged condition warrants action on this
        # cycle or whether the structural state has already shifted in a
        # way that should clear the flag on the next consolidator pass.
        if structural_mode and drift_rows:
            flags_text = self._format_drift_flags(drift_rows, focus_goal_id=goal_id)
            manifest.add_section("Drift flags", flags_text, forgettable=False)

        # --- DAG shape stats (structural mode only; §1g item 5 Option-2 add) ---
        # Captures the "task counts unbalanced" example from §7
        # construction-quality slice item 5: summary distributions of
        # branching factor, depth, status, and tasks-per-goal so the
        # brainstormer reads recognized priors rather than recounting
        # from the indented full-DAG render every time.
        if structural_mode:
            try:
                shape = self.db.compute_dag_shape_stats()
                shape_text = self._format_dag_shape_stats(shape)
                manifest.add_section(
                    "DAG shape", shape_text, forgettable=False
                )
            except Exception as e:
                print(f"⚠️  DAG-shape stats render failed (non-fatal): {e}")

        # --- Scratchpad (per goal, persists across invocations) ---
        if goal_id:
            pad = self.db.get_scratchpad(goal_id)
            pad_content = pad["content"] if pad and pad["content"] else ""
            if pad_content:
                manifest.add_section("Scratchpad", pad_content, forgettable=False)
            else:
                manifest.add_section(
                    "Scratchpad",
                    "(empty — use scratchpad_write or scratchpad_append to record deliberation that should persist across cycles)",
                    forgettable=False,
                )


        # --- Goal-relevant traps (global traps store, FTS-matched on goal terms) ---
        # The trap-injection gate: on every context build with an active goal,
        # FTS-query the global traps store for terms extracted from the goal
        # description and inject the top-3 matches as a PROTECTED section, so
        # every brainstormer decision is made with goal-relevant traps in view.
        # trap_query never raises; an error dict or count==0 degrades to "no
        # section". The [TrapInjection] line logs every run, hits or not.
        if goal_id:
            query = ""
            count = 0
            try:
                goal_row = self.db.get_goal(goal_id)
                goal_desc = goal_row.get("description", "") if goal_row else ""
                query = " ".join(self._extract_terms(goal_desc))
                if query:
                    trap_result = self.db.trap_query(query, limit=3)
                    if isinstance(trap_result, dict) and "error" not in trap_result:
                        count = trap_result.get("count", 0) or 0
                        if count > 0:
                            trap_lines = [
                                f"- {r['content'][:300].strip()}"
                                for r in trap_result.get("results", [])[:3]
                            ]
                            manifest.add_section(
                                "Known traps",
                                "\n".join(trap_lines),
                                forgettable=False,
                            )
            except Exception as e:
                print(f"⚠️  Trap-injection read failed (non-fatal): {e}")
            print(f"[TrapInjection] goal_id={goal_id} query='{query}' hits={count}")

        # --- Active deliberations (DELIBERATION_SPEC §5) ---
        # Rendered ONLY when at least one active deliberation exists — no
        # standing advertisement, so starting one stays a deliberate act
        # (the §38.3 over-watching-attractor warning). Protected: this is
        # the pointer back into the journal, cheap by construction.
        try:
            active_delibs = self.db.get_active_deliberations()
        except Exception as e:
            print(f"⚠️  Active-deliberations context read failed (non-fatal): {e}")
            active_delibs = []
        if active_delibs:
            lines = []
            for d in active_delibs:
                age_str = ""
                if d.get("last_entry_at"):
                    try:
                        from timeutil import age, humanize_age
                        age_str = f", last entry {humanize_age(age(d['last_entry_at']))}"
                    except Exception:
                        age_str = f", last entry at {d['last_entry_at']}"
                stall = ""
                if d.get("consecutive_no_delta", 0) >= 2:
                    stall = (f" ⚠ {d['consecutive_no_delta']} consecutive "
                             f"no-delta entries — pivot or converge")
                last_delta = ""
                if d.get("last_delta"):
                    last_delta = f"\n  last delta: {d['last_delta'][:160]}"
                lines.append(
                    f"- {d['id']} · {d['title'][:60]} · phase={d['phase']} · "
                    f"{d.get('entry_count', 0)} entries{age_str}{stall}"
                    f"{last_delta}"
                )
            lines.append(
                "(Reorient with journal_read before continuing one. End any "
                "cycle that advanced a deliberation with a journal_append — "
                "honest delta_kind, no_delta included.)"
            )
            manifest.add_section(
                "Active deliberations", "\n".join(lines), forgettable=False
            )

        # --- Held outbound draft (Locutus living draft) ---
        # Rendered ONLY when a draft is held. Without this the held report
        # is invisible to later cycles: nothing lands in messages until the
        # flush, so a fresh cycle finds no evidence the report was ever
        # produced and redoes the work (observed in run 617798 — the same
        # question re-deliberated 7x behind a shut door). Protected: it is
        # tiny, and forgetting it recreates the blindness it exists to fix.
        try:
            draft = self.db.get_pending_draft_meta()
        except Exception as e:
            print(f"⚠️  Held-draft context read failed (non-fatal): {e}")
            draft = None
        if draft:
            try:
                from timeutil import age, humanize_age
                held_for = humanize_age(age(draft["created_at"]))
            except Exception:
                held_for = f"since {draft['created_at']} UTC"
            dnd_until = None
            hold_until = None
            try:
                dnd_until = self.db.get_dnd_until()
            except Exception:
                pass
            try:
                hold_until = self.db.get_draft_hold_until()
                if hold_until:
                    # Stored as UTC "%Y-%m-%d %H:%M:%S" — lexicographic
                    # compare is chronological for this fixed format.
                    from datetime import datetime, timezone as _tz
                    now_s = datetime.now(_tz.utc).strftime("%Y-%m-%d %H:%M:%S")
                    if hold_until <= now_s:
                        hold_until = None
            except Exception:
                hold_until = None
            if dnd_until:
                door = (f"shut by an availability override "
                        f"(expires {dnd_until} UTC)")
            elif hold_until:
                # Salience dedup (OPEN_ITEMS #6): a send similar to a recent
                # one collapsed into the draft; the hold keeps the open-door
                # poll from re-pinging Jason with a near-duplicate.
                door = (f"open, but the draft is in a dedup flush-hold "
                        f"until {hold_until} UTC (a similar message "
                        f"recently reached Jason)")
            else:
                door = "shut for quiet hours"
            draft_lines = [
                f"A held outbound draft EXISTS: {draft['chars']} chars, "
                f"accumulating for {held_for}. The send door is {door}.",
                f"It begins: \"{_render_draft_head(draft['head'])}…\"",
                "Everything already held delivers automatically as ONE "
                "message the moment the door opens — next morning, or "
                "immediately if Jason sends anything. Do NOT re-send, "
                "re-summarize, or re-derive content that is already in the "
                "draft; work it reports is DONE and its report is queued.",
                "The draft is editable, not append-only: read_pending_draft "
                "shows the full text; rewrite_pending_draft replaces it — "
                "refine the held report before it goes out (empty string "
                "clears it).",
            ]
            manifest.add_section(
                "Held outbound draft", "\n".join(draft_lines),
                forgettable=False,
            )

        # --- Pinned memories (always present) ---
        pinned = self.db.get_pinned_memories()
        if pinned:
            pinned_text = self._format_memory_entries(pinned, show_ids=True)
            manifest.add_section("Pinned memories", pinned_text, forgettable=False)

        # --- Current focus + Project state ---
        if root_task:
            focus = root_task.get("goal", "(no goal)")
            stuck = root_task.get("stuck_iterations", 0)
            state_text = f"Project: {focus}\nstuck_iterations: {stuck}"
            if root_task.get("reactivated_at"):
                state_text += f"\n🔄 Reactivated at: {root_task['reactivated_at']}"
            if project_state_str:
                state_text += f"\n\n{project_state_str}"
            manifest.add_section("Current focus + Project state", state_text, forgettable=True)
        else:
            manifest.add_section(
                "Current focus + Project state",
                "(no active project — this is a fresh start)",
                forgettable=True,
            )

        # --- Work timing (the agent's own temporal footprint; spec §4 L3) ---
        work_text = self._format_work_timing(root_task, jason_tz, walltime_remaining_s)
        if work_text:
            manifest.add_section("Work timing", work_text, forgettable=True)

        # --- Inbound request packet (PROTECTED, LOCUTUS_SPEC §4.6) ---
        # Sits ABOVE the raw messages on purpose: the packet names which part
        # is the specification (the verbatim quote) and which part is a read
        # that can be wrong (Locutus's framing). The fast path this replaces
        # kept neither — it classified the batch to one word and dropped it.
        if inbound_packet:
            try:
                from locutus import render_inbound_packet
                packet_text = render_inbound_packet(inbound_packet)
            except Exception as e:
                print(f"⚠️  Inbound-packet render failed (non-fatal): {e}")
                packet_text = ""
            if packet_text:
                manifest.add_section("Inbound request from Jason",
                                     packet_text, forgettable=False)

        # --- Unread messages (PROTECTED) ---
        if unread_messages:
            msg_text = self._format_message_lines(unread_messages, jason_tz)
            manifest.add_section("New messages from Jason", msg_text, forgettable=False)

        # --- Recent messages ---
        recent = self.db.get_recent_messages(limit=5)
        if recent:
            recent_text = self._format_message_lines(recent, jason_tz)
            manifest.add_section("Recent messages", recent_text, forgettable=True)

        # --- Auto-retrieved memories (FTS5 search) ---
        retrieved = self._auto_retrieve_memories(root_task, unread_messages)
        if retrieved:
            retrieved_text = self._format_memory_entries(retrieved, show_ids=True)
            manifest.add_section("Retrieved memories", retrieved_text, forgettable=True)

        # --- Worker notes on this goal (worker_notes.py) ---
        # Raw, unconsolidated notes workers left for each other. Here
        # because a `need` note has no other reader able to act on it.
        # Goal-less projects scope by the root task, which misses notes
        # from deeper decomposition levels — acceptable while goal-less
        # tasks stay rare.
        if root_task:
            from worker_notes import render_notes
            notes_text = render_notes(
                self.db, goal_id=goal_id, parent_task_id=root_task.get("id"),
                limit=8, audience="brainstormer")
            if notes_text:
                manifest.add_section("Worker notes", notes_text, forgettable=True)

        # --- Other active/paused projects ---
        exclude_id = root_task["id"] if root_task else None
        other_projects = self.db.get_other_projects_summary(exclude_root_id=exclude_id)
        if other_projects:
            proj_lines = []
            for p in other_projects:
                goal_desc = ""
                if p.get("goal_id"):
                    g = self.db.get_goal(p["goal_id"])
                    if g:
                        goal_desc = f" (goal: {g['description'][:40]})"
                proj_lines.append(
                    f"- [{p['status']}] {p['id']}: {p['goal'][:60]}{goal_desc}"
                )
            manifest.add_section("Other projects", "\n".join(proj_lines), forgettable=True)

        # --- Pending self-changes (PROMOTE_CONFIRM_MVP_SPEC §5.6) ---
        # Lists open staged/promoted self-modifications so the agent carries
        # deployment status across cycles (same philosophy as the scratchpad
        # carrying intent), rather than re-deriving it from diffs.
        if self.promotion_provider is not None:
            try:
                pending = self.promotion_provider() or []
            except Exception as e:
                print(f"⚠️  pending self-changes context read failed (non-fatal): {e}")
                pending = []
            if pending:
                lines = []
                for c in pending:
                    rt = " [restart]" if c.get("requires_restart") else ""
                    lines.append(
                        f"- {c.get('change_id', '?')} · {c.get('target_path', '?')} · "
                        f"{c.get('state', '?')}{rt} — {c.get('reason') or c.get('reason_text') or ''}"
                    )
                manifest.add_section(
                    "Pending self-changes",
                    "\n".join(lines)
                    + "\n\n(Call confirm_change(change_id) to verify deployment; "
                    "prompts hot-reload — do NOT restart_system for a prompt.)",
                    forgettable=True,
                )

        # --- DB schema quick reference (§57 cheap-fix) ---
        # 618486 burned ~15 steps per deliberation re-discovering the schema:
        # PRAGMA was rejected by the validator (now allowed read-only),
        # columns were guessed wrong, DB paths were guessed wrong. One
        # compact table-and-columns line per main table ends the guessing.
        # Forgettable: it re-renders every cycle and holds no state.
        try:
            schema_text = self._format_schema_reference()
        except Exception as e:
            print(f"⚠️  Schema-reference context build failed (non-fatal): {e}")
            schema_text = ""
        if schema_text:
            manifest.add_section(
                "DB schema quick reference", schema_text, forgettable=True
            )

        # --- Recalled memories (empty at start, populated by recall tool) ---
        manifest.add_section("Recalled memories", "", forgettable=True)

        # Log the brainstormer context
        if self.db:
            context_sections = {}
            for name, info in manifest.sections.items():
                context_sections[name] = {
                    "content_preview": info["content"][:200] if info["content"] else "",
                    "tokens": info["tokens"]
                }
            task_id = root_task["id"] if root_task else None
            full_context = manifest.assemble_user_content()
            self.db.log_agent_context(
                agent_type="brainstormer",
                task_id=task_id,
                invocation_type="brainstormer_full",
                context_sections=context_sections,
                total_tokens=manifest.get_used_tokens(),
                full_context_text=full_context
            )
        return manifest

    # -------------------------------------------------------------
    # Time rendering — "now" header + message timestamps (spec §4 Layer 2)
    # -------------------------------------------------------------

    @staticmethod
    def _part_of_day(hour: int) -> str:
        """Coarse part-of-day bucket from a local 24h hour.

        Lets the agent reason about Jason's life ("late on a weekday") without
        re-deriving it from the clock. Buckets are deliberately human, not
        astronomical.
        """
        if hour < 5:
            return "late night"
        if hour < 8:
            return "early morning"
        if hour < 12:
            return "morning"
        if hour < 17:
            return "afternoon"
        if hour < 21:
            return "evening"
        return "night"

    def _format_now_header(self, tz: str) -> str:
        """Build the manifest's "Current time" anchor line.

        Absolute clock + date + live timezone abbreviation, plus day-of-week
        and a weekday/weekend + part-of-day descriptor. Best-effort: any
        failure returns "" so the build path can never crash on time rendering.
        """
        try:
            local = to_local(now_utc(), tz)
            clock = format_clock(local)
            tzabbr = local.strftime("%Z") or tz
            weekday = local.strftime("%A")
            date = local.strftime("%Y-%m-%d")
            kind = "weekend" if local.weekday() >= 5 else "weekday"
            part = self._part_of_day(local.hour)
            return (
                f"Current time: {weekday} {date}, {clock} {tzabbr} "
                f"({kind}, {part})"
            )
        except Exception as e:
            print(f"⚠️  now-header render failed (non-fatal): {e}")
            return ""

    def _message_timestamp(self, ts, tz, now) -> str:
        """Render a ' (relative · absolute)' stamp for one message.

        Relative age drives intuition ("2h ago"); the absolute anchor prevents
        drift. The anchor adapts to age: a clock for messages inside the last
        day ("· 12:15pm"), nothing extra for "yesterday 9:15pm" (the relative
        form already carries the clock), and a date for older messages
        ("· May 27"). Returns "" when there is no timestamp or on any error.
        """
        if not ts:
            return ""
        try:
            local = to_local(ts, tz)
            delta = age(ts, now)
            rel = humanize_age(delta, when_local=local)
            days = delta.total_seconds() / 86400.0
            if days < 1:
                anchor = format_clock(local)
            elif rel.startswith("yesterday"):
                anchor = None
            else:
                anchor = local.strftime("%b ") + str(local.day)
            return f" ({rel} · {anchor})" if anchor else f" ({rel})"
        except Exception:
            return ""

    def _format_message_lines(self, messages: list, tz: str) -> str:
        """Render message rows as "- Sender (2h ago · 12:15pm): content".

        Used for both the "New messages from Jason" and "Recent messages"
        sections. Restores the created_at the rows already carry (db.py
        get_recent_messages / get_unread_messages both SELECT *) but that the
        old renderer discarded — spec §1 gap 2.
        """
        now = now_utc()
        lines = []
        for m in messages:
            sender = (m.get("sender") or "unknown").capitalize()
            content = m.get("content", "")
            stamp = self._message_timestamp(m.get("created_at"), tz, now)
            lines.append(f"- {sender}{stamp}: {content}")
        return "\n".join(lines)

    def _format_work_timing(self, root_task, tz: str, walltime_remaining_s) -> str:
        """Build the "Work timing" section — the agent's own temporal footprint.

        All DB-derived (spec §4 Layer 3), so the agent maintains no bookkeeping:
        time since it last replied to Jason, the active task's age, and the
        walltime left in this run. Cycle elapsed is intentionally NOT here — it
        is ~0 at build time; the get_current_time tool reports it live mid-cycle
        (the staleness fix). Best-effort; returns "" on total failure.
        """
        now = now_utc()
        lines = []

        # Time since the system last replied to Jason (max created_at,
        # sender='system'). "never" when the system has sent nothing yet.
        try:
            last_reply = self.db.get_last_message_time(sender="system")
            if last_reply:
                rel = humanize_age(age(last_reply, now), when_local=to_local(last_reply, tz))
                lines.append(f"Last reply to Jason: {rel}")
            else:
                lines.append("Last reply to Jason: never (no outgoing message yet)")
        except Exception as e:
            print(f"⚠️  work-timing last-reply read failed (non-fatal): {e}")

        # Active task age (since created_at). Framed as a duration, not "ago".
        if root_task and root_task.get("created_at"):
            try:
                started = root_task["created_at"]
                dur = humanize_duration(age(started, now))
                local = to_local(started, tz)
                lines.append(
                    f"Active task age: {dur} (started {local.strftime('%b ')}{local.day})"
                )
            except Exception as e:
                print(f"⚠️  work-timing task-age read failed (non-fatal): {e}")

        # Walltime remaining in the Slurm allocation (passed in by the runner).
        if walltime_remaining_s is not None:
            try:
                lines.append(
                    f"Walltime remaining this run: {humanize_duration(walltime_remaining_s)}"
                )
            except Exception as e:
                print(f"⚠️  work-timing walltime render failed (non-fatal): {e}")

        if not lines:
            return ""
        lines.append(
            "(Call get_current_time for a fresh read mid-cycle — this anchor is "
            "stamped at cycle start and a cycle can run 60–90 min.)"
        )
        return "\n".join(lines)

    # -------------------------------------------------------------
    # Auto-retrieval — weighted, diversified, multi-query
    # -------------------------------------------------------------
    #
    # Why the old implementation was broken
    # -------------------------------------
    # The previous version collected *every* alphanumeric word longer than
    # three characters from both the project goal AND the unread Matrix
    # messages into a single set, OR'd the first ten into one FTS query,
    # and returned the top results. That had three fatal flaws:
    #
    #   1. **No weighting.** Conversational noise from an "okay cool, try
    #      that then" Matrix reply contributed equally to the query as the
    #      domain terms from the actual project goal. BM25 has no idea
    #      which terms matter, so the ranking collapsed.
    #   2. **No diversification.** The top ten results could — and
    #      regularly did — all come from one duplicated memory cluster,
    #      leaving genuinely distinct domain memories entirely unsurfaced.
    #      (Concrete example from the 434643 run: mem_10a83518 about
    #      container_runtime.py never appeared despite 28 memories
    #      matching "docker" in the store.)
    #   3. **No stopword filtering.** Common English tokens like "with",
    #      "that", "need", "want" passed the len>3 filter and tanked
    #      precision.
    #
    # New design
    # ----------
    # Retrieval is now issued as three *separate* weighted FTS searches:
    #
    #   * **Goal query**    — terms from ``root_task['goal']`` and
    #                         ``root_task['description']``. Weight 3.0.
    #                         Highest-priority signal.
    #   * **Project query** — terms from ``root_task['reviewer_verdict']``
    #                         and the goal description of the linked
    #                         ``goal_id`` (if any). Weight 2.0.
    #   * **Inbox query**   — terms from the unread Matrix messages.
    #                         Weight 1.0. Chat noise can *nudge* retrieval
    #                         but never dominate it.
    #
    # Each sub-query is OR-joined (FTS5 default) but the union of results
    # is folded into a single dict keyed by ``memory_id`` and scored by
    # ``Σ source_weight * (1 / (rank_in_sub_query + 1))`` — i.e. reciprocal
    # rank fusion, which is robust to the fact that BM25 ranks between
    # separate queries aren't directly comparable. We then pluck the top
    # ``limit`` entries, diversifying by category so we don't return five
    # near-duplicates from one cluster.
    #
    # Stopword filter and a tokeniser that preserves snake_case / dotted
    # identifiers (``container_runtime.py``, ``run_cognitive``) are shared
    # between all three sub-queries.

    _STOPWORDS = frozenset("""
        the and for with that this have from they will been your about
        into what when were than them some more were also such been
        very much most many both just like time make made does done
        each here there their them then being want need said would could
        should might other same over under while where which these those
        because before after above below between within without around
        among still only even upon including against through during
        okay yeah yeah sure alright fine nice cool good great awesome
        thing things stuff really actually basically maybe probably
        definitely obviously sort kind thing things way ways back
    """.split())

    @staticmethod
    def _extract_terms(text: str) -> list[str]:
        """Tokenise free-form text into retrieval terms.

        Preserves identifier-style tokens like ``container_runtime.py`` and
        ``run_cognitive`` as single units (FTS5's default tokenizer will
        split them further, but keeping them grouped here lets us phrase-
        match code-adjacent vocab).
        """
        import re as _re
        if not text:
            return []
        raw = _re.findall(r"[A-Za-z][A-Za-z0-9_./\-]{2,}", text)
        out = []
        seen = set()
        for tok in raw:
            lower = tok.lower().strip(".-_/")
            if len(lower) < 4:
                continue
            if lower in ContextBuilder._STOPWORDS:
                continue
            if lower in seen:
                continue
            seen.add(lower)
            out.append(lower)
        return out

    def _weighted_subquery(
        self,
        terms: list[str],
        weight: float,
        limit_per_query: int,
    ) -> list[tuple[str, float, dict]]:
        """Run one FTS sub-query and return (mem_id, weighted_rr_score, entry).

        Reciprocal rank fusion: score contribution = weight / (position + 1),
        so rank-1 contributes ``weight / 2``, rank-2 contributes
        ``weight / 3``, and so on. This is order-preserving within the
        sub-query and dimensionless across sub-queries.
        """
        from db import sanitize_fts_query
        if not terms:
            return []
        raw_query = " OR ".join(terms[:12])
        query = sanitize_fts_query(raw_query)
        if not query:
            return []
        try:
            results = self.db.search_memories(
                query, limit=limit_per_query, active_only=True
            )
        except Exception as e:
            print(f"⚠️  Auto-retrieval sub-query failed: {e}")
            return []
        out = []
        for position, entry in enumerate(results):
            rr = weight / (position + 1)
            out.append((entry["id"], rr, entry))
        return out

    def _auto_retrieve_memories(
        self,
        root_task: Optional[dict],
        unread_messages: Optional[list[dict]],
        limit: int = 10,
    ) -> list[dict]:
        """Weighted multi-query FTS retrieval with RRF fusion + diversification.

        See the long design comment above this method for the rationale.
        """
        # -------------------------------------------------------------
        # 1. Gather term lists per source
        # -------------------------------------------------------------
        goal_terms: list[str] = []
        project_terms: list[str] = []
        inbox_terms: list[str] = []

        if root_task:
            goal_terms.extend(self._extract_terms(root_task.get("goal", "")))
            goal_terms.extend(self._extract_terms(root_task.get("description", "")))
            project_terms.extend(
                self._extract_terms(root_task.get("reviewer_verdict", ""))
            )
            linked_goal_id = root_task.get("goal_id")
            if linked_goal_id:
                try:
                    g = self.db.get_goal(linked_goal_id)
                    if g:
                        project_terms.extend(
                            self._extract_terms(g.get("description", ""))
                        )
                except Exception:
                    pass

        if unread_messages:
            for msg in unread_messages:
                inbox_terms.extend(self._extract_terms(msg.get("content", "")))

        # Remove duplicates between tiers — higher tiers win. This prevents
        # the same word being counted in two sub-queries and double-boosting
        # an unrelated result.
        project_terms = [t for t in project_terms if t not in set(goal_terms)]
        inbox_terms = [
            t for t in inbox_terms
            if t not in set(goal_terms) and t not in set(project_terms)
        ]

        if not (goal_terms or project_terms or inbox_terms):
            return []

        # -------------------------------------------------------------
        # 2. Issue three weighted sub-queries + reciprocal-rank fusion
        # -------------------------------------------------------------
        per_query = max(limit * 2, 8)
        scored: dict[str, list] = {}  # mem_id → [total_score, entry, sources_set]

        for terms, weight, label in (
            (goal_terms, 3.0, "goal"),
            (project_terms, 2.0, "project"),
            (inbox_terms, 1.0, "inbox"),
        ):
            for mem_id, rr, entry in self._weighted_subquery(terms, weight, per_query):
                slot = scored.setdefault(mem_id, [0.0, entry, set()])
                slot[0] += rr
                slot[2].add(label)

        # -------------------------------------------------------------
        # 2b. Lineage-first leg (OPEN_ITEMS #4b). The FTS fusion above only
        #     finds a memory when it shares vocabulary with the query, so a
        #     goal's own record — worded in its own terms — reads as
        #     global_fallback even with a non-empty lineage pool. Pull that
        #     pool directly (by weight/recency, no term match) and merge it
        #     into `scored` so the tier sort below can prefer it. Merged
        #     with a zero base score: an entry that ALSO matched the FTS
        #     fusion keeps its earned score and leads within tier-0; a
        #     purely-lineage entry sits at score 0 but still outranks every
        #     out-of-lineage result on tier. Runs before the empty check so
        #     a goal whose query matched nothing still surfaces its record.
        # -------------------------------------------------------------
        lineage: set = set()
        if root_task and root_task.get("goal_id"):
            try:
                lineage = self.db.get_goal_lineage(root_task["goal_id"])
            except Exception as e:
                print(f"⚠️  goal lineage lookup failed: {e}")

        if lineage:
            try:
                for entry in self.db.get_active_memories_for_goals(
                    lineage, limit=max(limit * 2, 8)
                ):
                    # setdefault so an FTS-matched entry keeps its score/sources
                    scored.setdefault(entry["id"], [0.0, entry, set()])
            except Exception as e:
                print(f"⚠️  lineage-first memory fetch failed: {e}")

        if not scored:
            return []

        # -------------------------------------------------------------
        # 3. Sort by fused score, then diversify by category.
        #    Goal-scoped filtering: if the active root has a goal, prefer
        #    memories tagged with a goal in that lineage; pad with global
        #    (NULL goal_id) memories up to ``limit``. Memories tagged with
        #    an out-of-lineage goal sink to the last tier, used only if
        #    nothing else fills the slot.
        # -------------------------------------------------------------

        def _tier(entry_goal_id):
            if not lineage:
                return 0
            if entry_goal_id in lineage:
                return 0
            if entry_goal_id is None:
                return 1
            return 2

        ranked = sorted(
            scored.items(),
            key=lambda kv: (
                _tier(kv[1][1].get("goal_id")),
                -kv[1][0],
                -kv[1][1].get("weight", 1.0),
            ),
        )

        # Category cap: at most ⌈limit/3⌉ from any single category so the
        # top-N can't collapse into one memory cluster. If the cap leaves
        # fewer than ``limit`` entries, we fall back to pure score order
        # to fill the remainder.
        cap_per_category = max(1, (limit + 2) // 3)
        chosen: list[dict] = []
        chosen_ids: set[str] = set()
        cat_counts: dict[str, int] = {}
        for mem_id, (score, entry, sources) in ranked:
            cat = entry.get("category", "?")
            if cat_counts.get(cat, 0) >= cap_per_category:
                continue
            chosen.append(entry)
            chosen_ids.add(mem_id)
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
            if len(chosen) >= limit:
                break

        if len(chosen) < limit:
            for mem_id, (score, entry, sources) in ranked:
                if mem_id in chosen_ids:
                    continue
                chosen.append(entry)
                chosen_ids.add(mem_id)
                if len(chosen) >= limit:
                    break

        # -------------------------------------------------------------
        # 4. Touch each returned entry (update access tracking)
        # -------------------------------------------------------------
        for entry in chosen:
            try:
                self.db.touch_memory(entry["id"])
            except Exception:
                pass

        # -------------------------------------------------------------
        # 5. Retrieval-path log (pre-boot observable).
        #    Verifies the §1a tiered goal-lineage retrieval is actually
        #    narrowing the search, rather than collapsing to global
        #    fallback every call. Grep-able as `[RetrievalPath]`.
        #      path='lineage'       — at least one returned entry was in
        #                             the goal lineage (tier 0).
        #      path='global_fallback' — lineage was set but no lineage
        #                             memories surfaced; padded with NULL
        #                             goal_id entries.
        #      path='no_lineage'    — no active goal lineage (e.g. the
        #                             root has no goal_id). All hits read
        #                             as tier 0 in this case.
        # -------------------------------------------------------------
        active_goal_id = root_task.get("goal_id") if root_task else None
        hits_in_lineage = 0
        hits_global = 0
        hits_other = 0
        for entry in chosen:
            eg = entry.get("goal_id")
            if lineage and eg in lineage:
                hits_in_lineage += 1
            elif eg is None:
                hits_global += 1
            else:
                hits_other += 1
        if not lineage:
            path = "no_lineage"
        elif hits_in_lineage > 0:
            path = "lineage"
        else:
            path = "global_fallback"
        print(
            f"[RetrievalPath] path={path} goal_id={active_goal_id} "
            f"lineage_size={len(lineage)} hits={len(chosen)} "
            f"in_lineage={hits_in_lineage} global={hits_global} "
            f"other={hits_other}"
        )

        return chosen

    def _format_goal_context(self, goal_id: str) -> str:
        """Format the goal DAG neighborhood for the brainstormer."""
        neighborhood = self.db.get_goal_neighborhood(goal_id, max_hops=3)
        goals = neighborhood["goals"]
        edges = neighborhood["edges"]

        if not goals:
            return "(no goal context available)"

        lines = ["Goal hierarchy (neighborhood):"]
        for g in goals:
            marker = "→" if g["id"] == goal_id else " "
            lines.append(
                f"  {marker} [{g['status']}] {g['id']}: {g['description']}"
                f" (priority: {g['priority']})"
            )

        if edges:
            lines.append("\nRelationships:")
            for e in edges:
                lines.append(f"  {e['from_goal']} --{e['relation']}--> {e['to_goal']}")

        # Show projects linked to visible goals
        goal_ids = [g["id"] for g in goals]
        for gid in goal_ids:
            projects = self.db.get_projects_for_goal(gid)
            if projects:
                for p in projects:
                    lines.append(f"  Project under {gid}: [{p['status']}] {p['id']}: {p['goal'][:50]}")

        return "\n".join(lines)

    def _format_full_dag_context(
        self,
        focus_goal_id: str,
        drift_flags_by_goal: Optional[dict[str, list[str]]] = None,
    ) -> str:
        """Render the entire goal DAG as a forest by DFS through `contributes_to`.

        Multi-parent goals appear fully under the first parent encountered
        (DFS order) and as a one-line stub under subsequent parents. The
        full rendering annotates other parents inline. A trailing section
        lists `requires` edges as flat cross-cutting dependencies. The
        focused goal is marked with →. Drift-flagged goals get an inline
        "🚩 ..." annotation listing their active flag types (§1g item 5);
        the dedicated "Drift flags" context section carries the reasons.
        """
        dag = self.db.get_full_dag()
        goals = dag["goals"]
        edges = dag["edges"]

        if not goals:
            return "(no goals in DAG)"

        goals_by_id = {g["id"]: g for g in goals}
        drift_flags_by_goal = drift_flags_by_goal or {}

        # `child contributes_to parent`: from_goal is the child, to_goal the parent.
        children_of: dict[str, list[dict]] = {}
        parents_of: dict[str, list[str]] = {}
        for e in edges:
            if e["relation"] != "contributes_to":
                continue
            parent_id, child_id = e["to_goal"], e["from_goal"]
            if parent_id not in goals_by_id or child_id not in goals_by_id:
                continue
            children_of.setdefault(parent_id, []).append(goals_by_id[child_id])
            parents_of.setdefault(child_id, []).append(parent_id)

        def sort_key(g: dict):
            return (-(g.get("priority") or 0), g.get("created_at") or "")

        for kids in children_of.values():
            kids.sort(key=sort_key)

        roots = [g for g in goals if g["id"] not in parents_of]
        roots.sort(key=sort_key)

        def fmt_status(g: dict) -> str:
            st = g.get("status", "?")
            ds = g.get("decomposition_status")
            base = f"[{st} | {ds}]" if ds else f"[{st}]"
            flags = drift_flags_by_goal.get(g["id"])
            if flags:
                # Compact rendering of multiple flag types as a comma list
                # inside one bracketed token; full reasons live in the
                # dedicated "Drift flags" context section.
                base += f" [🚩 {', '.join(flags)}]"
            return base

        rendered: set[str] = set()
        primary_parent_of: dict[str, Optional[str]] = {}
        lines = ["Goal DAG (structural hierarchy via contributes_to):"]

        def render(goal: dict, depth: int, ancestors: list[str]) -> None:
            gid = goal["id"]
            indent = "  " * depth
            marker = "→ " if gid == focus_goal_id else ""
            prio = goal.get("priority") or 0

            if gid in rendered:
                primary = primary_parent_of.get(gid)
                ref = f"[see above under {primary}]" if primary else "[see above as root]"
                lines.append(
                    f"{indent}- {marker}{gid} {fmt_status(goal)} (p:{prio}) {ref}"
                )
                return
            rendered.add(gid)

            entering_via = ancestors[-1] if ancestors else None
            primary_parent_of[gid] = entering_via
            extras = [p for p in parents_of.get(gid, []) if p != entering_via]
            annotation = (
                f" [also contributes_to: {', '.join(extras)}]" if extras else ""
            )
            desc = goal.get("description") or ""
            lines.append(
                f"{indent}- {marker}{gid} {fmt_status(goal)} (p:{prio}): {desc}{annotation}"
            )

            for child in children_of.get(gid, []):
                if child["id"] in ancestors:
                    # Defensive: edges are insert-time cycle-checked, but don't
                    # infinite-loop if something slips through.
                    continue
                render(child, depth + 1, ancestors + [gid])

        for root in roots:
            render(root, 0, [])

        # Goals unreachable from any root (cycle-locked or orphaned-with-children).
        unrendered = [g for g in goals if g["id"] not in rendered]
        if unrendered:
            unrendered.sort(key=sort_key)
            lines.append("")
            lines.append("Disconnected goals (no path from any root):")
            for g in unrendered:
                marker = "→ " if g["id"] == focus_goal_id else ""
                prio = g.get("priority") or 0
                desc = g.get("description") or ""
                lines.append(
                    f"  - {marker}{g['id']} {fmt_status(g)} (p:{prio}): {desc}"
                )

        req_edges = [
            e for e in edges
            if e["relation"] == "requires"
            and e["from_goal"] in goals_by_id
            and e["to_goal"] in goals_by_id
        ]
        if req_edges:
            lines.append("")
            lines.append("Cross-cutting dependencies (requires):")
            for e in req_edges:
                lines.append(f"  - {e['from_goal']} --requires--> {e['to_goal']}")

        return "\n".join(lines)

    @staticmethod
    def _format_drift_flags(rows: list[dict], focus_goal_id: Optional[str]) -> str:
        """Render the drift-flags section the structural-mode build emits.

        Groups rows by goal_id so a goal with multiple flag types
        appears once with its flag types and reasons listed under it.
        The focus goal (if currently flagged) gets a "→" marker so the
        brainstormer reads "your focus is flagged because …" at a
        glance.
        """
        by_goal: dict[str, list[dict]] = {}
        for r in rows:
            by_goal.setdefault(r["goal_id"], []).append(r)

        if not by_goal:
            return "(no active drift flags)"

        # Stable ordering: focus goal first (if flagged), then by
        # earliest first_flagged_at across each goal's flags.
        def goal_sort_key(gid: str):
            earliest = min(
                (r["first_flagged_at"] or "" for r in by_goal[gid]),
                default="",
            )
            return (0 if gid == focus_goal_id else 1, earliest)

        ordered_gids = sorted(by_goal.keys(), key=goal_sort_key)

        lines = []
        for gid in ordered_gids:
            marker = "→ " if gid == focus_goal_id else ""
            lines.append(f"{marker}{gid}:")
            for r in by_goal[gid]:
                ft = r.get("flag_type", "?")
                reason = r.get("reason") or "(no reason recorded)"
                first = r.get("first_flagged_at") or "?"
                lines.append(f"  - [{ft}] (since {first}) {reason}")
        return "\n".join(lines)

    @staticmethod
    def _format_dag_shape_stats(stats: dict) -> str:
        """Render the DAG-shape summary stats section (Option-2 addition).

        Compact text designed to be read alongside the indented full-DAG
        render, not as a substitute for it. The example from §7
        construction-quality slice item 5 — "task counts per goal are
        unbalanced" — lives in the tasks_per_goal_top block.
        """
        lines = ["DAG shape (priors, not rules — see §1g item 10):"]

        gbs = stats.get("goals_by_status") or {}
        if gbs:
            parts = ", ".join(f"{k}={v}" for k, v in sorted(gbs.items()))
            lines.append(f"  status counts: {parts}")

        gbds = stats.get("goals_by_decomposition_status") or {}
        if gbds:
            parts = ", ".join(f"{k}={v}" for k, v in sorted(gbds.items()))
            lines.append(f"  decomposition_status counts: {parts}")

        bfh = stats.get("branching_factor_histogram") or {}
        if bfh:
            parts = ", ".join(
                f"{n_children}-children×{n_parents}"
                for n_children, n_parents in sorted(bfh.items())
            )
            lines.append(f"  branching factor (typical 3–7): {parts}")
        else:
            lines.append("  branching factor: (no contributes_to parents)")

        dh = stats.get("depth_histogram") or {}
        if dh:
            parts = []
            for d, n in sorted(dh.items()):
                if d == -1:
                    parts.append(f"unreachable×{n}")
                else:
                    parts.append(f"d={d}×{n}")
            lines.append(f"  depth from roots (typical 3–5): {', '.join(parts)}")

        top = stats.get("tasks_per_goal_top") or []
        if top:
            lines.append("  top active goals by direct task count:")
            for entry in top:
                gid = entry.get("id", "?")
                cnt = entry.get("task_count", 0)
                desc = (entry.get("description") or "")[:80]
                lines.append(f"    {gid} ({cnt} task{'s' if cnt != 1 else ''}): {desc}")

        return "\n".join(lines)

    # Main tables worth advertising; helper/index tables (FTS shadows,
    # triggers) would only add noise. Order matches how often 618486's
    # deliberations actually needed each one.
    _SCHEMA_REFERENCE_TABLES = (
        "tasks", "goals", "goal_edges", "memory_entries", "messages",
        "deliberations", "journal_entries", "scratchpads", "cycle_summary",
        "goal_drift_flags", "system_state", "outbound_drafts",
    )

    def _format_schema_reference(self) -> str:
        """One 'table(col, col, …)' line per main table, read live from
        sqlite_master so it never goes stale against migrations."""
        if not self.db:
            return ""
        lines = []
        with self.db._get_connection() as conn:
            for table in self._SCHEMA_REFERENCE_TABLES:
                try:
                    cols = [r["name"] for r in conn.execute(
                        f"PRAGMA table_info({table})").fetchall()]
                except Exception:
                    continue
                if cols:
                    lines.append(f"{table}({', '.join(cols)})")
        if not lines:
            return ""
        lines.append(
            "(database_query accepts SELECT and read-only PRAGMA "
            "table_info/table_list/index_list/foreign_key_list. This is the "
            "live DB at data/cognitive_run.db — no other path.)"
        )
        return "\n".join(lines)

    @staticmethod
    def _format_memory_entries(entries: list[dict], show_ids: bool = False) -> str:
        """Format memory entries for display in the brainstormer's context."""
        lines = []
        for entry in entries:
            prefix = f"[{entry['id']}] " if show_ids else ""
            cat = entry.get("category", "?")
            content = entry.get("content", "")
            source_ts = entry.get("source_timestamp", "")
            ts_note = f" (from: {source_ts})" if source_ts else ""

            lines.append(f"{prefix}({cat}){ts_note} {content}")

        return "\n\n".join(lines)


# =========================================================================
# Context Tools — brainstormer's explore-phase context management
# =========================================================================

class ContextTools:
    """
    Tools the brainstormer uses during the explore phase to refine its context.
    Each tool modifies the ContextManifest and returns an observation string.
    """

    def __init__(self, db: MiniDatabase, manifest: ContextManifest, summarize_fn=None):
        """
        Args:
            db: Database instance
            manifest: The active ContextManifest for this invocation
            summarize_fn: Optional callable(text) -> str for summarize_and_replace.
                          If None, summarize_and_replace will return an error.
        """
        self.db = db
        self.manifest = manifest
        self.summarize_fn = summarize_fn

    def recall(self, query: str) -> str:
        """Search semantic memory and append results to context."""
        if not query or not query.strip():
            return json.dumps({"error": "Empty query. Provide search terms."})

        results = self.db.search_memories(query.strip(), limit=5, active_only=True)

        if not results:
            return json.dumps({"results": [], "note": "No matching memories found."})

        # Touch each result (access tracking)
        for entry in results:
            self.db.touch_memory(entry["id"])

        # Format results
        formatted_entries = []
        for entry in results:
            formatted_entries.append({
                "id": entry["id"],
                "category": entry.get("category", "?"),
                "content": entry.get("content", ""),
                "tags": entry.get("tags", ""),
                "source_timestamp": entry.get("source_timestamp", ""),
            })

        # Append to the recalled memories section in the manifest
        recall_text = ContextBuilder._format_memory_entries(results, show_ids=True)
        existing = self.manifest.sections.get("Recalled memories", {}).get("content", "")
        if existing and existing.strip():
            new_content = existing + "\n\n" + recall_text
        else:
            new_content = recall_text
        self.manifest.replace_section("Recalled memories", new_content)

        return json.dumps({
            "results": formatted_entries,
            "count": len(formatted_entries),
            "budget_remaining": self.manifest.get_remaining_tokens(),
        })

    def forget(self, section_name: str) -> str:
        """Drop a context section to free tokens."""
        resolved = self.manifest.resolve_section_name(section_name)
        try:
            freed = self.manifest.remove_section(section_name)
            return json.dumps({
                "forgotten": resolved or section_name,
                "freed_tokens": freed,
                "budget_remaining": self.manifest.get_remaining_tokens(),
            })
        except ValueError as e:
            return json.dumps({
                "error": str(e),
                "available_sections": list(self.manifest.sections.keys()),
            })

    def pin(self, memory_id: str) -> str:
        """Pin a memory entry for persistence across invocations."""
        entry = self.db.get_memory_entry(memory_id)
        if not entry:
            return json.dumps({"error": f"Memory {memory_id} not found."})
        if entry.get("pinned"):
            return json.dumps({"error": f"Memory {memory_id} is already pinned."})
        # A superseded/decayed entry is unpinnable: pin_memory's UPDATE is
        # guarded on status='active'. Checked here rather than inferred from
        # a False return, so the budget error below stays truthful — with
        # this guard and the not-found guard above, False means budget.
        if entry.get("status") != "active":
            return json.dumps({
                "error": f"Memory {memory_id} is {entry.get('status')}, not "
                         f"active — superseded and decayed entries cannot be "
                         f"pinned. Recall it by content instead.",
            })

        success = self.db.pin_memory(memory_id)
        if not success:
            return json.dumps({
                "error": "Pin budget exceeded (max 8). Unpin something first.",
                "current_pins": [m["id"] for m in self.db.get_pinned_memories()],
            })

        return json.dumps({
            "pinned": memory_id,
            "content_preview": entry["content"][:100],
            "total_pins": len(self.db.get_pinned_memories()),
        })

    def unpin(self, memory_id: str) -> str:
        """Unpin a memory entry."""
        entry = self.db.get_memory_entry(memory_id)
        if not entry:
            return json.dumps({"error": f"Memory {memory_id} not found."})
        if not entry.get("pinned"):
            return json.dumps({"error": f"Memory {memory_id} is not pinned."})

        self.db.unpin_memory(memory_id)
        return json.dumps({
            "unpinned": memory_id,
            "total_pins": len(self.db.get_pinned_memories()),
        })

    def summarize_and_replace(self, section_name: str) -> str:
        """Compress a context section via LLM summarization."""
        if not self.summarize_fn:
            return json.dumps({"error": "Summarization not available (no LLM configured)."})

        key = self.manifest.resolve_section_name(section_name)
        section = self.manifest.sections.get(key) if key else None
        if not section:
            return json.dumps({
                "error": f"Section '{section_name}' not found.",
                "available_sections": list(self.manifest.sections.keys()),
            })
        if not section["forgettable"]:
            return json.dumps({"error": f"Section '{key}' is protected."})

        original_content = section["content"]
        if not original_content or not original_content.strip():
            return json.dumps({"error": f"Section '{key}' is empty."})

        try:
            summary = self.summarize_fn(original_content)
            freed = self.manifest.replace_section(key, summary)
            return json.dumps({
                "summarized": key,
                "freed_tokens": freed,
                "budget_remaining": self.manifest.get_remaining_tokens(),
            })
        except Exception as e:
            return json.dumps({"error": f"Summarization failed: {e}"})
