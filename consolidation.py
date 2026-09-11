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
import os
import traceback
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, model_validator

from db import MiniDatabase, MAX_REACTIVATIONS
from prompt_loader import PromptLoader
import goals as goals_mod

# Goal-failure scan (GROUNDING_AUDIT-adjacent; docs/audit/LIVE_DEAD_CENSUS
# #46). 'on' runs the scan and marks failure_state; 'detect' logs what it
# would mark without writing; 'off' skips it entirely. A knob rather than a
# bare call because this is the first thing ever to write goals.failure_state
# on a live database, and a kill switch that needs no deploy is cheap.
GOAL_FAILURE_SCAN = os.environ.get(
    "LEVIATHAN_GOAL_FAILURE_SCAN", "on").strip().lower()


class MemoryEntry(BaseModel):
    """A single memory entry extracted from chronicle data."""
    content: str
    category: str = "fact"
    tags: str = ""
    supersedes: Optional[str] = None


class ConsolidationResponse(BaseModel):
    """Response format for consolidation LLM calls."""
    entries: list[MemoryEntry]

    @model_validator(mode="before")
    @classmethod
    def _coerce_envelope(cls, data):
        """§57 cheap-fix: the consolidator reliably slips on single entries,
        emitting a bare ``{"content": …}`` (or a bare list) instead of the
        ``{"entries": […]}`` envelope. Each slip used to cost a full
        format-recovery API round-trip in AgentRunner._parse_response.
        Coerce the two observed shapes here, before validation; anything
        else still fails and takes the recovery path."""
        if isinstance(data, list):
            return {"entries": data}
        if isinstance(data, dict) and "entries" not in data and "content" in data:
            return {"entries": [data]}
        return data


# Drift-flag thresholds for the consolidator's self-data emission.
# Both expressed in main-loop iterations per briefing §1g item 5
# ("probably 5-10 cycles to start; tune from data"). N is short because
# an active leaf with no descendants is suspicious quickly; M is longer
# because subtrees legitimately go quiet during long-running work and
# we want the flag to mean "something has stopped flowing", not "today
# was slow."
ORPHAN_THRESHOLD_CYCLES = 5
STALLED_THRESHOLD_CYCLES = 10

# GROUNDING Part 2: the direction drift lane. A direction (goals.kind=
# 'direction') is exempt from both rules above — it is never 'stalled'
# and never an 'orphan' because it is never going to complete anything
# itself (§4: wrong question). Its replacement sensor asks the §5
# question instead: is anything advancing this? Mechanically: has any
# descendant task moved inside the unserved window? Wall-clock days,
# not loop iterations — a direction's health changes on the timescale
# of deliverables shipping, not 55-second polls (job 627421: the
# iteration-clocked stalled flag re-fired every pass forever).
# DIRECTION_RENOTIFY_DAYS bounds the surfacing lane: a direction that
# STAYS unserved after its post-mortem concluded gets a fresh
# post-mortem at most once per window — a slow, terminating heartbeat
# instead of either the hourly structural no-op burn or silence.
DIRECTION_UNSERVED_THRESHOLD_DAYS = float(
    os.environ.get("LEVIATHAN_DIRECTION_UNSERVED_D", "7"))
DIRECTION_RENOTIFY_DAYS = float(
    os.environ.get("LEVIATHAN_DIRECTION_RENOTIFY_D", "14"))


def _parse_ts(value) -> Optional[datetime]:
    """Parse a SQLite timestamp string; None when absent/unparseable."""
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.strptime(str(value), fmt)
        except ValueError:
            continue
    return None


def _days_since(value, now: Optional[datetime] = None) -> Optional[float]:
    """Days elapsed since a SQLite UTC timestamp; None when unparseable."""
    ts = _parse_ts(value)
    if ts is None:
        return None
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    return (now - ts).total_seconds() / 86400.0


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

        # Drift-flag emission (§1g item 5). Pure-SQL detection, no LLM
        # calls. Runs every iteration so flags reflect current state for
        # the next structural cycle. Non-fatal on error; partial state is
        # fine because everything re-derives from the goals/tasks tables.
        try:
            emitted, cleared, re_emitted = self._emit_drift_flags()
            if emitted or cleared or re_emitted:
                did_work = True
                print(f"🚩 Drift flags: +{emitted} emitted, "
                      f"-{cleared} cleared, ↻{re_emitted} re-fired.")
            # Persist per-pass flux to drift_flag_flux for post-boot
            # inspection. Re-fires climbing without state change is the
            # "recognized but not repaired" signal for the deferred-1g
            # maintenance ops gap. Best-effort; iteration counter falls
            # back to 0 if the read fails.
            try:
                cur_iter = self.db.get_main_loop_iteration()
            except Exception:
                cur_iter = 0
            try:
                self.db.insert_drift_flag_flux(
                    iteration=cur_iter,
                    emitted=emitted,
                    cleared=cleared,
                    re_emitted=re_emitted,
                )
            except Exception as e:
                print(f"⚠️  drift_flag_flux insert error (non-fatal): "
                      f"{type(e).__name__}: {e}")
        except Exception as e:
            print(f"⚠️  Drift-flag emission error (non-fatal): {type(e).__name__}: {e}")
            traceback.print_exc()

        # Reactivation-cap surfacing (STAGE_1_FAILURE_AUDIT D2 + the
        # visibility half of the 618459 idle-livelock fix). Pure-SQL
        # detection + at most a few cheap inserts; no LLM calls.
        try:
            if self._surface_capped_roots() > 0:
                did_work = True
        except Exception as e:
            print(f"⚠️  Reactivation-cap surfacing error (non-fatal): "
                  f"{type(e).__name__}: {e}")
            traceback.print_exc()

        # Unserved-direction surfacing (GROUNDING Part 2). Runs after
        # _emit_drift_flags so it reads this pass's fresh flag state.
        # Pure-SQL detection + at most a few cheap inserts; no LLM calls.
        try:
            if self._surface_unserved_directions() > 0:
                did_work = True
        except Exception as e:
            print(f"⚠️  Unserved-direction surfacing error (non-fatal): "
                  f"{type(e).__name__}: {e}")
            traceback.print_exc()

        # Goal-failure scan (LIVE_DEAD_CENSUS #46). Task-level failures have
        # been captured all along — db.record_failure writes the `failures`
        # table from five sites — but nothing turned that stream into
        # goal-level state, so goals.failure_state was NULL for every goal
        # regardless of how many of its tasks died. goals.py existed to close
        # that and was never called. Pure-SQL detection, no LLM calls; sits
        # with the other detectors and before the LLM section for the same
        # reason they do.
        try:
            if self._scan_goal_failures() > 0:
                did_work = True
        except Exception as e:
            print(f"⚠️  Goal-failure scan error (non-fatal): "
                  f"{type(e).__name__}: {e}")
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

    def _emit_drift_flags(self) -> tuple[int, int, int]:
        """Refresh per-goal drift state and emit/clear aspirational-orphan
        and stalled-subtree flags per §1g item 5, and direction-unserved
        flags per GROUNDING Part 2.

        Steps per pass:
          1. Read the current main-loop iteration counter.
          2. For each active goal, refresh
             last_descendant_activity_{at, iteration} when descendant
             tasks have moved since the last refresh.
          3. Apply the detection rules by goal kind: directions get the
             served/not-served rule (wall-clock days since descendant
             task activity); destinations and untyped goals get the two
             original rules. Flags are upserted while conditions hold;
             flags whose conditions stopped holding are cleared so the
             brainstormer never sees stale signals.

        Returns (emitted_new, cleared, re_emitted). re_emitted is the
        count of flags that already existed and were refreshed because
        the condition still holds — the recognized-but-not-repaired
        signal. The construction-quality slice can detect more failure
        modes (merge / delete / repriotize) than it can act on; climbing
        re_emitted counts surface those gaps as a visible number.
        """
        current_iter = self.db.get_main_loop_iteration()
        goals = self.db.get_all_active_goals_with_drift_state()
        if not goals:
            return 0, 0, 0

        # Existing flags keyed by (goal_id, flag_type) so we can detect
        # which need clearing this pass.
        existing = {
            (f["goal_id"], f["flag_type"]): f for f in self.db.get_drift_flags()
        }

        emitted_new = 0
        cleared = 0
        re_emitted = 0

        for g in goals:
            gid = g["id"]
            child_tasks = g.get("child_task_count") or 0
            child_goals = g.get("child_goal_count") or 0
            has_descendants = child_tasks > 0 or child_goals > 0

            # --- Refresh descendant-activity tracking ---
            try:
                max_at = self.db.get_max_descendant_task_activity(gid)
            except Exception:
                max_at = None
            if max_at:
                # Update only when newer than the stored value; the method
                # is idempotent if nothing moved.
                self.db.update_goal_descendant_activity(gid, max_at, current_iter)

            # --- Derive cycles-since values ---
            iter_at_creation = g.get("iteration_at_creation")
            if iter_at_creation is None:
                cycles_since_creation = 0
            else:
                cycles_since_creation = max(0, current_iter - iter_at_creation)

            # Re-read activity iteration after the potential update above.
            # The DB row in `g` is stale at this point, so refetch.
            try:
                refreshed = self.db.get_goal(gid) or g
            except Exception:
                refreshed = g
            last_activity_iter = refreshed.get("last_descendant_activity_iteration")
            if last_activity_iter is None:
                # No descendant activity ever observed; fall back to
                # iteration_at_creation so stalled-subtree timing starts
                # ticking from when the parent goal was created.
                baseline_iter = iter_at_creation if iter_at_creation is not None else current_iter
            else:
                baseline_iter = last_activity_iter
            cycles_since_activity = max(0, current_iter - baseline_iter)

            # --- Direction lane (GROUNDING Part 2) ---
            # A direction is exempt from BOTH destination rules below —
            # "stalled" and "orphan" are destination questions (§4), and
            # asking them of goal_argmax_jason_r-shaped goals is what
            # manufactured the chronic false alarms of §55/§56 and job
            # 627421 (the meta-goal exemption, done properly: by kind,
            # not by a hardcoded id list). The exemption ships WITH its
            # replacement sensor: served / not-served. A direction with
            # no drift lane at all would be silently parked forever.
            if (g.get("kind") or "") == "direction":
                # Standing flags from before this goal was typed (or from
                # a kind correction) are the wrong lane — clear them.
                for legacy in ("aspirational_orphan", "stalled_subtree"):
                    if (gid, legacy) in existing:
                        if self.db.clear_drift_flag(gid, legacy):
                            cleared += 1
                            print(f"🧭 {legacy} on {gid} cleared: goal is a "
                                  f"direction — wrong lane (GROUNDING §4).")

                # Served = a descendant task moved inside the window.
                # Freshest evidence wins: this pass's subtree MAX(updated_at),
                # the denormalized column, else creation time (grace window
                # for a direction with no deliverables under it yet).
                candidates = [
                    _parse_ts(max_at),
                    _parse_ts(refreshed.get("last_descendant_activity_at")),
                    _parse_ts(refreshed.get("created_at")),
                ]
                candidates = [c for c in candidates if c is not None]
                unserved_key = (gid, "direction_unserved")
                if candidates:
                    days = _days_since(
                        max(candidates).strftime("%Y-%m-%d %H:%M:%S"))
                else:
                    days = None
                if days is None:
                    # No parseable timestamp anywhere — same verdict the
                    # stale-leaf gate gives an unparseable age: flag it.
                    is_unserved = True
                    reason = (
                        f"direction with no parseable activity or creation "
                        f"timestamp — treating as unserved (threshold "
                        f"{DIRECTION_UNSERVED_THRESHOLD_DAYS:g}d)"
                    )
                else:
                    is_unserved = days >= DIRECTION_UNSERVED_THRESHOLD_DAYS
                    reason = (
                        f"direction: no descendant task activity for "
                        f"{days:.1f} days (threshold "
                        f"{DIRECTION_UNSERVED_THRESHOLD_DAYS:g}d) — a "
                        f"direction is measured by the deliverables flowing "
                        f"under it (GROUNDING §5)"
                    )
                if is_unserved:
                    if self.db.upsert_drift_flag(
                            gid, "direction_unserved", reason):
                        emitted_new += 1
                    else:
                        re_emitted += 1
                elif unserved_key in existing:
                    if self.db.clear_drift_flag(gid, "direction_unserved"):
                        cleared += 1
                continue

            # A destination (or untyped goal) carrying a direction_unserved
            # flag means its kind was corrected since the flag fired —
            # clear the wrong-lane flag.
            if (gid, "direction_unserved") in existing:
                if self.db.clear_drift_flag(gid, "direction_unserved"):
                    cleared += 1

            # --- Aspirational orphan rule ---
            # Active leaf (no descendants of either kind), N+ cycles since
            # creation. "leaf" here means structurally childless, not
            # 'decomposition_status=needed' — a needed-but-empty goal can
            # be both freshly-marked-needed AND an aspirational orphan,
            # which is fine; the brainstormer reads the reasons together.
            is_orphan = (
                not has_descendants
                and cycles_since_creation >= ORPHAN_THRESHOLD_CYCLES
            )
            orphan_key = (gid, "aspirational_orphan")
            if is_orphan:
                reason = (
                    f"active leaf, no child tasks/goals, "
                    f"{cycles_since_creation} cycles since creation "
                    f"(threshold {ORPHAN_THRESHOLD_CYCLES})"
                )
                if self.db.upsert_drift_flag(gid, "aspirational_orphan", reason):
                    emitted_new += 1
                else:
                    re_emitted += 1
            elif orphan_key in existing:
                if self.db.clear_drift_flag(gid, "aspirational_orphan"):
                    cleared += 1

            # --- Stalled subtree rule ---
            # Non-leaf goal whose descendants exist but haven't moved
            # past the stalled threshold. Requires has_descendants so
            # this never overlaps the orphan rule.
            is_stalled = (
                has_descendants
                and cycles_since_activity >= STALLED_THRESHOLD_CYCLES
            )
            stalled_key = (gid, "stalled_subtree")
            if is_stalled:
                # Reactivation-cap awareness (618459 idle-livelock). A
                # subtree whose ONLY incomplete tasks sit under roots the
                # scheduler gave up on (MAX_REACTIVATIONS) is frozen by
                # design, not stalled: the condition holds forever, the
                # flag re-fires every pass, and every idle slot burns a
                # structural cycle that correctly concludes there is
                # nothing structural to do. Suppress the flag — the capped
                # roots surface through _surface_capped_roots' post-mortem
                # deliberations instead, which is a lane that terminates.
                try:
                    bd = self.db.get_goal_subtree_incomplete_breakdown(gid)
                except Exception as e:
                    print(f"⚠️  cap-awareness check failed for {gid} "
                          f"(non-fatal, flag stands): {e}")
                    bd = None
                if (
                    bd
                    and bd["incomplete_total"] > 0
                    and bd["incomplete_capped"] == bd["incomplete_total"]
                ):
                    is_stalled = False
                    if stalled_key in existing:
                        # Print only on the clearing transition, not on
                        # every pass the suppression holds.
                        print(
                            f"🧊 stalled_subtree on {gid} suppressed: all "
                            f"{bd['incomplete_total']} incomplete descendant "
                            f"task(s) are frozen under reactivation-capped "
                            f"root(s). Clearing — the remainder's fate is "
                            f"the post-mortem deliberation's to decide."
                        )
            if is_stalled:
                if last_activity_iter is None:
                    activity_clause = (
                        f"never observed (baseline = iteration_at_creation)"
                    )
                else:
                    activity_clause = (
                        f"{cycles_since_activity} cycles ago"
                    )
                reason = (
                    f"non-leaf with descendants "
                    f"(tasks={child_tasks}, child_goals={child_goals}); "
                    f"last descendant activity {activity_clause} "
                    f"(threshold {STALLED_THRESHOLD_CYCLES})"
                )
                if self.db.upsert_drift_flag(gid, "stalled_subtree", reason):
                    emitted_new += 1
                else:
                    re_emitted += 1
            elif stalled_key in existing:
                if self.db.clear_drift_flag(gid, "stalled_subtree"):
                    cleared += 1

        # Sweep flags pointing at goals that are no longer active. These
        # don't appear in `goals` (the source query filters status='active'),
        # so the per-goal loop above doesn't see them. The drift surface
        # should not retain stale pointers — a done/paused goal isn't a
        # candidate for structural attention.
        active_ids = {g["id"] for g in goals}
        for (gid, flag_type), _row in existing.items():
            if gid not in active_ids:
                if self.db.clear_drift_flag(gid, flag_type):
                    cleared += 1

        return emitted_new, cleared, re_emitted

    def _surface_capped_roots(self) -> int:
        """Surface roots the scheduler permanently gave up on (D2).

        A root that hits MAX_REACTIVATIONS with incomplete children prints
        one ⏹️ console line per iteration and is otherwise invisible: no
        message, no flag (stalled_subtree is suppressed for exactly these
        subtrees), no dispatch. This pass gives each such root, once ever:

          1. a post-mortem deliberation — the idle-slot deliberation lane
             picks it up, so the system THINKS about the frozen remainder
             (retire / re-scope / escalate to Jason) instead of either
             spinning structural cycles on it or going silent;
          2. a [REACTIVATION_CAP] system message — lands in the chronicle,
             gets consolidated into memory, and shows in recent-messages
             context.

        Dedup anchors on the deliberation's deterministic title (any
        status), so a concluded post-mortem is never reopened. Returns the
        number of roots newly surfaced.
        """
        roots = self.db.get_capped_roots_with_incomplete()
        surfaced = 0
        for root in roots:
            title = f"Reactivation-cap post-mortem: {root['id']}"
            if self.db.deliberation_exists_with_title(title):
                continue
            question = (
                f"Root task {root['id']} ('{(root['goal'] or '')[:200]}') is "
                f"marked done but still has {root['incomplete_count']} "
                f"incomplete descendant task(s), and it has hit the "
                f"reactivation cap (MAX_REACTIVATIONS={MAX_REACTIVATIONS}) — "
                f"the scheduler will never auto-reactivate it, and its "
                f"stalled-subtree drift flag is suppressed for the same "
                f"reason. This deliberation is the only lane where the "
                f"frozen remainder gets thought about. Decide its fate: "
                f"(a) retire the remainder explicitly and record why as a "
                f"memory entry, (b) re-scope what is still worth doing into "
                f"a fresh root task or project, or (c) surface it to Jason "
                f"with a recommendation. Conclude with a report."
            )
            delib_id = self.db.create_deliberation(
                title=title, question=question, goal_id=root.get("goal_id"),
            )
            self.db.save_message(
                "system",
                f"[REACTIVATION_CAP] Root {root['id']} hit MAX_REACTIVATIONS "
                f"({MAX_REACTIVATIONS}) with {root['incomplete_count']} "
                f"incomplete descendant task(s). It stays 'done' and will "
                f"not be auto-reactivated. Post-mortem deliberation "
                f"{delib_id} opened to decide the remainder's fate.",
                root["id"],
            )
            surfaced += 1
            print(f"🧭 Surfaced reactivation-capped root {root['id']} "
                  f"({root['incomplete_count']} incomplete) → {delib_id}")
        return surfaced

    def _surface_unserved_directions(self) -> int:
        """Surface directions whose direction_unserved flag is standing
        (GROUNDING Part 2 — the actuator half of the served/not-served
        sensor, Law 5: an observation the system may ignore is not an
        observation).

        An unserved direction never enters structural dispatch (its flag
        is excluded from get_drift_flagged_goals): the structural cycle's
        vocabulary — decompose / rephrase / close — has nothing for "no
        deliverable is advancing this", which is why job 627421 burned two
        no-op structural cycles per hour forever. Instead each unserved
        direction gets, per unserved stretch:

          1. a post-mortem deliberation — the idle-slot deliberation lane
             advances it, so the system THINKS about what deliverable the
             direction needs (spawn a destination under it, link existing
             work, pause it if Jason holds the area, or surface to Jason);
          2. a [DIRECTION_UNSERVED] system message — chronicle, memory,
             recent-messages context.

        Dedup anchors on the deterministic title: an ACTIVE post-mortem
        blocks re-surfacing outright; a CONCLUDED one blocks it for
        DIRECTION_RENOTIFY_DAYS. A direction that stays unserved therefore
        gets a fresh post-mortem at most once per renotify window — the
        condition is standing, so once-ever dedup (the capped-root rule)
        would be silently-parked-forever, which is the exact shape this
        lane exists to prevent. Returns the number surfaced.
        """
        unserved = [f for f in self.db.get_drift_flags()
                    if f["flag_type"] == "direction_unserved"]
        surfaced = 0
        for flag in unserved:
            gid = flag["goal_id"]
            goal = self.db.get_goal(gid)
            if goal is None or goal.get("status") != "active":
                # Stale flag (paused/closed goal) — the next emit pass
                # sweeps it; not this lane's job.
                continue
            title = f"Unserved direction: {gid}"
            prev = self.db.latest_deliberation_with_title(title)
            if prev is not None:
                if prev.get("status") == "active":
                    continue
                age_d = _days_since(
                    prev.get("concluded_at") or prev.get("created_at"))
                if age_d is not None and age_d < DIRECTION_RENOTIFY_DAYS:
                    continue
                # Unparseable age falls through to reopen: a garbage
                # timestamp must not permanently disable the lane, and the
                # new ACTIVE deliberation immediately blocks repeats.
            desc = (goal.get("description") or "")[:200]
            question = (
                f"Direction {gid} ('{desc}') is unserved: "
                f"{flag.get('reason') or 'no descendant task activity inside the unserved window'}. "
                f"A direction is never 'done' and never 'stalled' — it is "
                f"measured by the stream of verified deliverables beneath it "
                f"(GROUNDING §5), and right now nothing is flowing. Decide "
                f"the next move: (a) spawn a concrete destination goal or "
                f"task under it, with a declared done_condition, that would "
                f"actually advance it; (b) link existing active work to it "
                f"via contributes_to edges if the work exists but the DAG "
                f"doesn't show it; (c) if Jason has this area on hold, PAUSE "
                f"the direction — the honest silencer; or (d) surface it to "
                f"Jason with a recommendation. Conclude with a report."
            )
            delib_id = self.db.create_deliberation(
                title=title, question=question, goal_id=gid,
            )
            self.db.save_message(
                "system",
                f"[DIRECTION_UNSERVED] Direction {gid} has had no descendant "
                f"task activity inside the unserved window "
                f"({DIRECTION_UNSERVED_THRESHOLD_DAYS:g}d). Directions never "
                f"close and are exempt from stalled/orphan flags; this lane "
                f"is their drift signal. Post-mortem deliberation {delib_id} "
                f"opened to decide the next move — spawn a deliverable / "
                f"link existing work / pause / escalate.",
            )
            surfaced += 1
            print(f"🧭 Surfaced unserved direction {gid} → {delib_id}")
        return surfaced

    def _scan_goal_failures(self) -> int:
        """Derive goal-level failure state from the tasks below each goal.

        Thin wrapper over goals.detect_goal_failures (a PURE READ) plus
        goals.mark_goal_failed for each hit. Returns the number of goals
        newly marked — 0 in 'detect' mode, which logs without writing.

        Why marking and not detection alone: detect_goal_failures selects
        goals WHERE failure_state IS NULL OR = 'recovering', so a detect-only
        wiring re-reports the identical set every pass, forever, and never
        accumulates anything. Detect-then-mark is the module's design.

        Marking is safe on a live database: failure_state has no reader that
        changes behaviour — the column was migrated ahead of the code that
        would write it (db.py:862-865) and has been NULL for every goal since.
        Worst case is a wrong advisory value on a column nothing acts on.

        The scan runs in BOTH directions, and that is load-bearing rather
        than a nicety. detect_goal_failures only considers goals WHERE
        failure_state IS NULL OR = 'recovering', so marking alone would make
        NULL -> 'failed' a one-way door: automatic in, manual-only out, with
        a goal whose tasks were later retried and succeeded keeping
        failure_state = 'failed' forever. db.reset_goal_failure existed the
        whole time and nothing called it — a reversal verb nothing invokes
        is not an exit (ENGINEERING_PRACTICE §9 clause 2), which is exactly
        the defect this scan was written to sense, one level up.

        So: detect_recovered_goals is the mirror of detect_goal_failures over
        the same shared rule evaluation (goals._rule_hits). Sharing it is
        what stops the two disagreeing — if they ever diverge, one marks
        what the other clears and the scan oscillates once per pass.

        Returns marked + cleared, so a pass that only heals still counts as
        work done.
        """
        if GOAL_FAILURE_SCAN == "off":
            return 0

        # One snapshot for both directions — see goals.scan_failure_state on
        # why this is not two calls.
        detected, recovered = goals_mod.scan_failure_state(self.db)
        if not detected and not recovered:
            return 0

        if GOAL_FAILURE_SCAN == "detect":
            for goal_id, reason in detected:
                print(f"🩺 [GOAL_FAILURE:detect] would mark {goal_id}: {reason}")
            for goal_id in recovered:
                print(f"🩺 [GOAL_FAILURE:detect] would clear {goal_id}")
            return 0

        changed = 0
        for goal_id, reason in detected:
            try:
                goals_mod.mark_goal_failed(self.db, goal_id, reason)
                changed += 1
                print(f"🩺 [GOAL_FAILURE] {goal_id} → failed ({reason})")
            except Exception as e:
                # mark_goal_failed already follows the never-raises pattern;
                # this is belt-and-braces so one bad goal cannot cost the rest.
                print(f"⚠️  [GOAL_FAILURE] could not mark {goal_id}: "
                      f"{type(e).__name__}: {e}")
        for goal_id in recovered:
            try:
                goals_mod.clear_goal_failure(self.db, goal_id)
                changed += 1
                print(f"🩺 [GOAL_RECOVERED] {goal_id} → failure_state cleared")
            except Exception as e:
                print(f"⚠️  [GOAL_RECOVERED] could not clear {goal_id}: "
                      f"{type(e).__name__}: {e}")
        return changed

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
                content = msg.get("content") or ""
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
            content = msg.get("content") or ""
            # Simple extraction: first few words of content
            words = content.split()[:5]
            terms.extend(words)

        for task in batch.get("tasks", []):
            goal = task.get("goal") or ""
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
        """Build the user content for the consolidation LLM call.

        The consolidator system prompt is applied by the AgentRunner
        (role="consolidator"), not here — this builds only the user turn.
        """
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
        """Store extracted memory entries in the database.

        Entries are stamped with the batch's goal_id when — and only when —
        the batch is unambiguously single-goal (every task in it shares one
        non-NULL goal_id) AND carries no Jason messages. A cross-goal or
        messages-only batch leaves goal_id NULL: the consolidation LLM
        extracts each entry from the merged batch text, so there is no
        honest per-entry attribution to recover, and guessing one would
        poison context.py's lineage-tiered retrieval (OPEN_ITEMS #4).

        The Jason-message guard exists because mis-tagging is WORSE than
        not tagging: an out-of-lineage tagged memory ranks tier-2 — below
        untagged (tier-1) — for every other goal, so a cross-cutting fact
        from a Jason message (a preference, life context) stamped with
        whatever project happened to dominate the batch gets actively
        buried for the rest of the graph. Jason's words are not
        goal-scoped; only the system's own task record is. System-sender
        chronicle messages don't block the stamp — they narrate the same
        goal-scoped work the tasks are.

        Single-goal task batches are the common case while the system is
        heads-down on one project — exactly when lineage-scoped recall
        matters — so this tags the memories retrieval can actually use
        without fabricating the rest. Historical NULL rows are left as-is
        (their source attribution is already gone); the corpus heals
        forward.
        """
        # Determine the source timestamp from the batch (latest event in it)
        timestamps = []
        for msg in batch.get("messages", []):
            if msg.get("created_at"):
                timestamps.append(msg["created_at"])
        for task in batch.get("tasks", []):
            if task.get("updated_at"):
                timestamps.append(task["updated_at"])
        source_ts = max(timestamps) if timestamps else None

        # Single-goal batch with no Jason messages → stamp it; anything
        # else → NULL (see docstring for why mis-tagging is worse than
        # not tagging).
        batch_goal_ids = {
            t.get("goal_id") for t in batch.get("tasks", []) if t.get("goal_id")
        }
        has_jason_msgs = any(
            m.get("sender") == "jason" for m in batch.get("messages", [])
        )
        batch_goal_id = (
            next(iter(batch_goal_ids))
            if len(batch_goal_ids) == 1 and not has_jason_msgs
            else None
        )
        if batch_goal_id:
            print(f"   ↳ tagging entries to goal {batch_goal_id} "
                  f"(single-goal batch)")
        elif len(batch_goal_ids) == 1 and has_jason_msgs:
            print("   ↳ batch carries Jason message(s) — entries left "
                  "goal-untagged (Jason's words are not goal-scoped)")
        elif len(batch_goal_ids) > 1:
            print(f"   ↳ batch spans {len(batch_goal_ids)} goals — entries left "
                  f"goal-untagged (no honest per-entry attribution)")

        for entry in entries:
            try:
                result = self.db.create_memory_entry(
                    content=entry["content"],
                    category=entry["category"],
                    tags=entry.get("tags", ""),
                    source_refs="consolidation",
                    source_timestamp=source_ts,
                    supersedes=entry.get("supersedes"),
                    goal_id=batch_goal_id,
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
