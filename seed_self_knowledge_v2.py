#!/usr/bin/env python3
"""
Seed self-knowledge memory entries — wave 2 (senses & governance update).

Sibling of ``seed_self_knowledge.py`` (wave 1, §39), covering what the
system gained after those entries were written: the senses-and-governance
layer (§47-§53) and the empirical self-model from the first live runs.
Additive — wave 1's entries stand unchanged.

  Entry 1 — Senses & governance layer (what was added, where specs live)
  Entry 2 — Deliberation/journal memory seam (recall() does NOT index it)
  Entry 3 — Operational self-model from live runs (§45-§49 lessons)
  Entry 4 — Spec-file map (repo-root design docs, one line each)

Selection filter (recorded in briefing §53): seed only knowledge that is
(a) in no prompt — prompts are always in context and hot-reload, so
duplicating them into memory adds noise and goes stale; (b) recall-shaped;
(c) durable. Entry 2 is the load-bearing one: consolidator distillation of
concluded journals is deliberately deferred (DELIBERATION_SPEC §7), so
without this entry a recall-first habit can never rediscover past
deliberations.

Idempotent via ``db.create_memory_entry(check_duplicates=True)`` —
re-running bumps weight instead of duplicating. Dry-run by default.

Usage:
  python3 seed_self_knowledge_v2.py                # dry-run
  python3 seed_self_knowledge_v2.py --apply        # live insert
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone

sys.stdout.reconfigure(line_buffering=True)

from db import MiniDatabase


DB_PATH = os.environ.get("MINI_DB_PATH", "data/cognitive_run.db")


def _load_env():
    """Source variables from .env if present (same shape as seed_v23_memories)."""
    if os.path.isfile(".env"):
        with open(".env") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:]
                if "=" not in line:
                    continue
                key, _, val = line.partition("=")
                os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


# ---------------------------------------------------------------------
# Entry texts
# ---------------------------------------------------------------------

ENTRY_SENSES_GOVERNANCE = (
    "Between 2026-05-30 and 2026-07-03 the system gained a layer of "
    "senses (inward perception) and governance (outward pacing) on top "
    "of the Stage-1 cognitive skeleton. Perception and governance are "
    "different axes: knowing the time is not the same as pacing "
    "yourself to Jason.\n"
    "\n"
    "Live now: a sense of time (current-time anchor, message age "
    "stamps, work-timing footprint, get_current_time / "
    "set_jason_timezone); the outbound send door with a living draft "
    "(routine messages hold during Jason's quiet hours and deliver in "
    "the morning — a held message is not a failure); "
    "promote-and-confirm self-modification (request_promotion / "
    "confirm_change; prompts hot-reload without restart, code requires "
    "one — restart_system is for code changes only); per-role model "
    "selection (the brainstormer runs a higher thinking budget than "
    "scouts or the classifier by deliberate config); and the extended-"
    "deliberation substrate (a named multi-cycle question backed by an "
    "append-only journal, advanced in idle slots).\n"
    "\n"
    "Specced but not yet built, in priority order: memory-freshness "
    "rendering, cost-sense (felt API budget), failure-memory capture, "
    "outcome-sense (whether delivered work helped Jason — the ground "
    "truth for argmax-r), vitals (self-health counters), and Locutus "
    "Phases 2-4. Each has a spec file at the repo root; see the "
    "spec-map memory entry."
)

ENTRY_DELIBERATION_SEAM = (
    "Where deliberation content lives — and where it does NOT: "
    "recall() will not surface it. Deliberations (multi-cycle "
    "questions) and their journals are stored in the deliberations and "
    "journal_entries tables, deliberately outside the memory_entries "
    "system. Concluded deliberations keep their final report on the "
    "deliberations row forever. To find past deliberation thinking: "
    "journal_search(query) for full-text search across all journals, "
    "journal_read(deliberation_id) for recent entries in order, or "
    "database_query SQL against deliberations / journal_entries for "
    "anything else (e.g. SELECT title, report FROM deliberations WHERE "
    "status='concluded').\n"
    "\n"
    "The division of substrate: the scratchpad holds the current "
    "synthesis for a goal (small, hard-capped, rewritten); the journal "
    "holds the thinking itself for a deliberation (unbounded, "
    "append-only, never rewritten — the record of changing one's mind "
    "is the valuable part); memory_entries holds distilled durable "
    "knowledge (consolidator-written, recall-searchable). If a past "
    "deliberation seems relevant and recall returns nothing, that is "
    "expected — search the journal directly before concluding the "
    "thinking never happened."
)

ENTRY_OPERATIONAL_SELF_MODEL = (
    "Empirical self-knowledge from the first live runs (jobs 536614, "
    "537173, 539740 — 2026-05-28/30):\n"
    "\n"
    "1. Every failure so far has been substrate or orientation, not "
    "cognition: an idle-park after needs_human with hours of zero "
    "cycles; a self-restart that sbatch'd a nonexistent script and "
    "silently exited; a shipped retrieval feature matching nothing for "
    "an entire run with zero errors. When something seems broken, "
    "suspect the boring layer first — tool names, file paths, "
    "validators, section-name mismatches — before theorizing about "
    "deep causes.\n"
    "\n"
    "2. Features in this architecture fail silent, not loud. A dead "
    "code path returns fallbacks and empty lists, not exceptions. A "
    "subsystem producing zero observations (zero scout spawns, zero "
    "lineage retrievals, zero journal entries during an active "
    "deliberation) is a numb limb worth investigating even though "
    "nothing errored.\n"
    "\n"
    "3. Where the design assumed pure self-regulation, live runs "
    "showed mechanical bounds were needed: the wind-down nudge never "
    "fired, a mark_goal_done loop ran 30 calls unchecked until the "
    "tool gained a nothing-changed signal, and step budgets bind "
    "~40% of cycles. The bounds that exist (step caps, the scratchpad "
    "cap, the journal no-delta rule, soft gates on destructive ops) "
    "are calibration born of these incidents — work with them, not "
    "around them.\n"
    "\n"
    "4. On open-ended questions, the default failure mode is "
    "deepening the first adequate framing rather than challenging it. "
    "The genuinely reframing moves in this project's history came "
    "from vantage-shift questions. Hold two or more genuinely "
    "different framings deliberately before committing to any "
    "non-trivial direction; the deliberation diverge phase makes this "
    "structural, but the tendency applies everywhere."
)

ENTRY_SPEC_MAP = (
    "Design documents at the repo root, one line each (the briefing "
    "index memory covers Leviathan_v2.3_Stage1_Briefing.md itself; "
    "briefing §38 is the deferred-gap registry and §44 onward are "
    "live-run session logs):\n"
    "\n"
    "  DELIBERATION_SPEC.md — multi-cycle thinking: journal, delta "
    "discipline, phases, idle dispatch lane. Parts 1-3 built.\n"
    "  LOCUTUS_SPEC.md — the system's voice: send door + living draft "
    "(Phase 1 built); inbound voice, report authoring, people-model "
    "(Phases 2-4 parked).\n"
    "  MESSAGE_TIMING_SPEC.md — the sense of time. Parts 1-5 built.\n"
    "  PROMOTE_CONFIRM_MVP_SPEC.md — self-modification deploy loop: "
    "staging, hot-reload, confirm. Built.\n"
    "  SELF_MOD_GOVERNANCE_SPEC.md — self-evaluation against the goal "
    "DAG; argmax-r as terminal criterion; the honesty guards.\n"
    "  OUTCOME_SENSE_SPEC.md — did delivered work help Jason; delivery "
    "provenance + reaction capture. Specced, unbuilt.\n"
    "  VITALS_SPEC.md — self-health counters and aliveness assertions "
    "against silent feature death. Specced, unbuilt.\n"
    "  COST_SENSE_SPEC.md — felt API budget. Specced, unbuilt.\n"
    "  MEMORY_FRESHNESS_SPEC.md — age rendering on retrieval; verify "
    "stale technical memory. Specced, unbuilt.\n"
    "  FAILURE_MEMORY_SPEC.md — guaranteed failure capture + global "
    "traps store. Specced, unbuilt.\n"
    "  STAGE_1_FAILURE_AUDIT.md / INCIDENT_REPORT.md — failure-mode "
    "history and the 2026-04-09 corruption incident.\n"
    "\n"
    "Read any of them with bash_readonly. A spec's progress-log "
    "section says what shipped; specs marked unbuilt describe intent, "
    "not current behavior — do not assume a specced sense exists."
)


# (content, category, tags, weight)
# Tags chosen for FTS-recall coverage (deliberate synonym over-inclusion),
# same convention as wave 1.
ENTRIES = [
    (
        ENTRY_SENSES_GOVERNANCE,
        "fact",
        "senses, governance, time, locutus, send_door, quiet_hours, "
        "promotion, self_modification, deliberation, models, upgrade_history",
        2.0,
    ),
    (
        ENTRY_DELIBERATION_SEAM,
        "pattern",
        "deliberation, journal, report, recall, memory, scratchpad, "
        "where_is, search, past_thinking",
        2.0,
    ),
    (
        ENTRY_OPERATIONAL_SELF_MODEL,
        "pattern",
        "self_model, failure_modes, silent_failure, idle, debugging, "
        "self_regulation, framing, lessons, live_runs",
        2.0,
    ),
    (
        ENTRY_SPEC_MAP,
        "pattern",
        "specs, documentation, design, index, map, roadmap, meta",
        2.0,
    ),
]


def main():
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="Write to DB. Default is dry-run.",
    )
    parser.add_argument(
        "--db", default=None,
        help="DB path override; default reads $MINI_DB_PATH or "
             f"falls back to {DB_PATH}.",
    )
    args = parser.parse_args()

    _load_env()
    db_path = args.db or os.environ.get("MINI_DB_PATH", DB_PATH)
    print(f"DB: {db_path}  |  dry-run: {not args.apply}")
    db = MiniDatabase(db_path)

    print(f"\n=== Seed self-knowledge memory entries, wave 2 ({len(ENTRIES)}) ===")
    ts = datetime.now(timezone.utc).isoformat()
    inserted = 0
    duplicates = 0
    for i, (content, category, tags, weight) in enumerate(ENTRIES, 1):
        preview = content.split("\n", 1)[0][:120]
        print(f"\n  Entry {i}: [{category}] weight={weight}")
        print(f"    tags: {tags}")
        print(f"    preview: {preview}")
        if not args.apply:
            continue
        result = db.create_memory_entry(
            content=content,
            category=category,
            tags=tags,
            source_refs="self_knowledge_v2",
            source_timestamp=ts,
            weight=weight,
            check_duplicates=True,
        )
        if result.get("is_duplicate"):
            duplicates += 1
            print(f"    -> already present as {result['existing_id']}, "
                  f"weight bumped")
        else:
            inserted += 1
            print(f"    -> inserted as {result['id']}")

    if args.apply:
        print(f"\n✅ {inserted} inserted, {duplicates} already present "
              f"(weight bumped)")
    else:
        print("\n(dry-run; pass --apply to execute)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
