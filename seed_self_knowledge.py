#!/usr/bin/env python3
"""
Seed self-knowledge memory entries.

Sibling script to ``seed_meta_goals.py`` per §39's framing decision —
single-responsibility, runs independently for partial-state recovery.
Inserts five memory entries that point the brainstormer at the
durable design rationale in ``Leviathan_v2.3_Stage1_Briefing.md``:

  Entry 1 — Design overview (§1-§7)
  Entry 2 — Conventions and constraints (§11)
  Entry 3 — Parallel-agent design (§16)
  Entry 4 — Long-term constraints on self-modification (§32)
  Entry 5 — Briefing-index pointer

Wording is verbatim from ``self_knowledge_drafts.md`` (v1), settled
after the §39 wording pass. Four topical entries ship as category
``fact`` (existing schema CHECK accepts it); the index entry ships
as ``pattern``. Both per the drafts file's open-question resolution:
ship under existing categories first, promote to a new
``self_knowledge`` category later only if the slot earns its keep
post-boot.

Idempotent via ``db.create_memory_entry(check_duplicates=True)`` —
re-running bumps the weight on existing entries instead of
duplicating. Same dry-run-by-default / --apply convention as the
other seed scripts.

Usage:
  python3 seed_self_knowledge.py                # dry-run
  python3 seed_self_knowledge.py --apply        # live insert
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
# Entry texts — verbatim from self_knowledge_drafts.md v1
# ---------------------------------------------------------------------

ENTRY_DESIGN_OVERVIEW = (
    "This system is built to be a singular entity that remembers "
    "everything across Jason's projects and life and reasons across the "
    "whole of it. The goal DAG is rooted in Jason's goals; every system-"
    "level goal exists because it serves something further up the tree. "
    "When Jason talks to this system, he is talking to the same entity "
    "that has been thinking about his work for weeks — not a fresh "
    "instance.\n"
    "\n"
    "The underlying architecture is an autonomous multi-agent cognitive "
    "pipeline running under Slurm on a machine Jason controls. The core "
    "loop has four agent roles: a brainstormer that plans and decides, "
    "a worker that executes, a reviewer that critiques, and a "
    "consolidator that distills episodic activity into persistent "
    "semantic memory. The brainstormer is the planner-tier role; the "
    "worker is the executor-tier role. Memory is SQLite with FTS5 and "
    "a tiered goal-lineage retrieval layer. Tasks live in a recursive "
    "tree keyed on parent_id, with goal_id linking each task to a node "
    "in the goal DAG. The DAG carries intent at all levels of generality "
    "— meta-goals down to specific projects.\n"
    "\n"
    "Five primitives are load-bearing for Stage 1: (1) the scout "
    "primitive — a sub-agent that answers one question cheaply, isolates "
    "raw exploration cost into throwaway child contexts, and fans out "
    "in parallel; (2) the persistent scratchpad — a goal-scoped "
    "freeform editable surface where the brainstormer carries "
    "deliberation across cycles; (3) tiered goal-lineage retrieval — "
    "memories tagged with goal_id surface first when the active goal's "
    "lineage matches; (4) goal-DAG enforcement — every task carries a "
    "non-null goal_id, every decomposition decision happens in the "
    "context of where it sits in the DAG; (5) the structural-mode "
    "brainstormer — same agent, addendum prompt + full-DAG context "
    "when the cycle is dispatched against a goal marked "
    "decomposition_status='needed'.\n"
    "\n"
    "The construction-quality slice is the first capability the system "
    "needs to demonstrate: recognize that its current DAG is not "
    "complete and work on improving it. Smart behavior is asking "
    "questions and making inferences to build up, using knowledge and "
    "tools to build down, sustaining deliberation on a single "
    "decomposition across multiple cycles via the scratchpad. The slice "
    "crosses scratchpad + scout primitive + structural-mode addendum + "
    "DAG state context + consolidator drift-flag emission.\n"
    "\n"
    "Full design rationale: Leviathan_v2.3_Stage1_Briefing.md §1-§7."
)

ENTRY_CONVENTIONS = (
    "Load-bearing invariants for any code that runs in this system:\n"
    "\n"
    "Python 3.10.12 is the deployment target. Nested quotes in f-strings "
    "caused a Stage 0 bug; avoid 3.12-only syntax.\n"
    "\n"
    "The database is SQLite in WAL mode. Always use the "
    "_get_connection contextmanager from the DB layer (currently in "
    "db.py); never open raw sqlite3.connect(). The contextmanager "
    "guarantees connection close, sets busy_timeout=5000, pins "
    "synchronous=FULL, and enables foreign_keys + wal_autocheckpoint. "
    "The 2026-04-09 messages-table corruption incident was caused by "
    "a code path that bypassed the contextmanager and leaked WAL "
    "readers; the fix is now load-bearing.\n"
    "\n"
    "Per-thread connection discipline: each worker thread or scout "
    "thread opens its own connection via _get_connection. Connections "
    "are never shared across threads. WAL plus busy_timeout handles "
    "concurrent readers under this discipline; shared connections "
    "would corrupt isolation.\n"
    "\n"
    "Every agent step calls a heartbeat at the top of the step. The "
    "watchdog reads system_heartbeats and kills the pipeline if no "
    "heartbeat appears within the staleness threshold (currently 900s "
    "after the §34 bump). The brainstormer, worker, reviewer, and "
    "knowledge-scout roles all wire heartbeat_callback in their "
    "AgentRunner construction.\n"
    "\n"
    "JSON output from the model is always run through the sanitizer "
    "(_sanitize_json_string) before pydantic validation. Raw control "
    "bytes from the model crash pydantic; the sanitizer escapes them. "
    "This was a measured ~3.7% step failure rate on K2.5; load-bearing "
    "on K2.6 even if the rate is unknown.\n"
    "\n"
    "Files modify with the syntax gate: run python3 -m py_compile on "
    "every modified file as part of the test loop, not just at the "
    "end. A single syntax error in a hot file (run_cognitive.py, "
    "agents.py, db.py, context.py, handler.py, consolidation.py) "
    "prevents the pipeline from booting at all.\n"
    "\n"
    "The watchdog lives on the host machine outside the workspace. "
    "Pipeline-side code cannot reach it; changes to watchdog.sh "
    "require operator action. The recovery chain (watchdog.sh, Slurm "
    "self-resubmit, the Jason-notification path) is outside "
    "autonomous-modification scope per §32.2's strict-end boundary.\n"
    "\n"
    "Full convention text: Leviathan_v2.3_Stage1_Briefing.md §11."
)

ENTRY_PARALLEL_DESIGN = (
    "The parallel-agent design constraints have been co-derived with "
    "the construction-quality slice; the numbers below supersede any "
    "older numbers elsewhere in design notes.\n"
    "\n"
    "Per-call prompt budget: the soft cap per _call_api invocation is "
    "derived from the serving model's context window (0.75 of ARC's "
    "served window, at most 256K tokens: 96K on GLM-5.3 and "
    "gpt-oss-120b, 256K on DeepSeek-V4.1-Flash). Until 2026-09-24 it "
    "was a fixed 80K, sized below the K2.5 100K accuracy knee. Logged "
    "on every call as the [PromptSize] line with chars / est_tokens / "
    "pct_cap / soft_cap. Structural-mode cycles surface prompt_pct to "
    "the brainstormer in-prompt so the wind-down protocol in the "
    "structural-mode addendum has visibility.\n"
    "\n"
    "Scout fanout: default 3, hard cap 5. Per-scout step cap 5, per-"
    "scout output ~500 tokens. At fanout=5 the parent absorbs at most "
    "~2.5K of new context per spawn_scouts call. Without the rate-"
    "aware scheduler (sub-stage 1d) the cap is hardcoded to 3 in the "
    "dispatcher; raising it requires 1d. Worst-case math at fanout=3 "
    "stays well inside the 1000/hr ceiling.\n"
    "\n"
    "Scratchpad write discipline: single-writer always. Only the parent "
    "brainstormer writes to the scratchpad — scouts do not. The "
    "~8K-char cap (~2K tokens) is enforced at the tool layer, not in "
    "the DB. Exceeding the cap returns an error JSON the brainstormer "
    "sees as an observation. This is the forcing function for pad-as-"
    "distillation behavior; never soften without re-deriving the "
    "substitute pressure.\n"
    "\n"
    "Memory-layer concurrency: FTS5 + weighted multi-query RRF runs "
    "per _auto_retrieve call. Concurrent scouts on the same goal "
    "issue overlapping queries; SQLite WAL + busy_timeout handles "
    "moderate concurrent reads. No retrieval cache yet — log query "
    "hashes to see overlap rates first; build a cache only if data "
    "shows it matters.\n"
    "\n"
    "Three flavors of parallelism ranked by cleanliness: (1) scouts "
    "(bounded research, narrow context, distilled return; compounding "
    "win with the 67:1 input-output token asymmetry) — built; (2) "
    "parallel workers (wall-clock throughput on independent leaves, "
    "2.9x ceiling; concurrent SQLite write coordination) — designed "
    "not built; (3) parallel cognitive postures (bounded executive + "
    "sustained exploratory in parallel) — Stage-2+ design exploration. "
    "Stage 1 runs at most one structural cycle at a time; the "
    "decomposition_status claim primitive's Stage-1 job is crash-"
    "recovery, not concurrency.\n"
    "\n"
    "Hard rate constraints: 16.7 req/min sustained, 30 req/min burst, "
    "3000/3h ceiling. These are the default ARC tier, not architectural "
    "limits — worth pursuing a ticket on if the K2.6 swarm workload "
    "shape argues for more.\n"
    "\n"
    "Full design: Leviathan_v2.3_Stage1_Briefing.md §16."
)

ENTRY_LONG_TERM_CONSTRAINTS = (
    "Discretion over the system's own substrate is bounded by the "
    "irreversibility of the operation. Three concrete strict-end "
    "boundaries are outside autonomous-modification scope until "
    "recovery surfaces around them are built and exercised.\n"
    "\n"
    "Schema-definition code and migration code (currently the "
    "initialize_schema block and the _run_migrations function in "
    "db.py, plus any future migration tooling) are outside "
    "autonomous-modification scope. A bad migration can corrupt or "
    "destroy the durable record in ways no subsequent commit undoes. "
    "The boundary moves outward as backup/restore drills are "
    "rehearsed, dry-run instrumentation lands, and the system "
    "accumulates evidence about its own failure modes.\n"
    "\n"
    "The recovery chain (currently watchdog.sh, ctos_setup.sh and the "
    "scripts it lays down, the Jason-notification path out of the "
    "cognitive pipeline) is outside autonomous-modification scope on "
    "the same evidence-and-rehearsal schedule. Self-modifying a "
    "recovery surface risks the case where the surface is needed to "
    "recover from the modification that just broke it.\n"
    "\n"
    "The READONLY_COMMANDS allowlist (currently in env_adapter.py) "
    "gates which executables the planner-tier agents — the brainstormer "
    "and scouts — can reach via run_bash_readonly. Growing the "
    "allowlist is a reviewed code change visible in version control, "
    "not an autonomous-modification path. The worker tier (full bash) "
    "is unaffected; what's gated is the planner's exploration surface, "
    "not the executor's authoring surface. The asymmetric "
    "worker-write / planner-read split keeps tool-inventory growth in "
    "the surface where code review is the gate.\n"
    "\n"
    "Schema evolution discipline: additive where possible — new column "
    "with default, new table, new index. Destructive only when there "
    "is no additive equivalent, and rehearsed against a representative "
    "DB copy before live execution. Migrations are idempotent by "
    "construction: every migration tests for its own already-applied "
    "condition before running. Forced backups before destructive "
    "changes; restore drills rehearsed periodically.\n"
    "\n"
    "Forward-compat on memory across schema evolution: memory entries, "
    "scratchpads, conversation history, and the DAG itself accumulate "
    "content the system cannot easily recreate. Losing it to schema "
    "drift is the same asymmetric-cost failure case data preservation "
    "names explicitly. When adding a column, default it so existing "
    "rows still parse; when changing tag semantics, keep the old tag "
    "readable until the consolidator has reprocessed it; never assume "
    "a row was written under the current schema.\n"
    "\n"
    "Destructive-operation gating: DAG-topology destructive ops "
    "(delete_goal, merge_goals — when these eventually land in the "
    "brainstormer's mutation surface) get a soft gate — first call "
    "marks the goal for deletion or merge; the next structural cycle "
    "executes if nothing vetoed. Substrate destructive ops (schema "
    "migrations, table drops, large-scale UPDATE/DELETE, file-system "
    "removal of state-bearing artifacts) require authorization rather "
    "than autonomous initiation.\n"
    "\n"
    "Visibility-over-approval throughout: every destructive op writes "
    "a diff line to the scratchpad and is visible in the reasoning "
    "trace. The soft gate adds one veto opportunity for DAG-topology "
    "ops; substrate ops carry the stricter authorization gating "
    "because their cost is irreversible.\n"
    "\n"
    "Full design: Leviathan_v2.3_Stage1_Briefing.md §32."
)

ENTRY_BRIEFING_INDEX = (
    "The durable design rationale and decision history for this system "
    "lives in Leviathan_v2.3_Stage1_Briefing.md at the repo root. "
    "Section index:\n"
    "\n"
    "  §1 — What Leviathan is (the singular-entity framing)\n"
    "  §2-§3 — Where we are; the numbers that motivate the design\n"
    "  §4-§7 — Consolidated Stage 1 design, sub-stage sequencing, and\n"
    "    the construction-quality slice as the deployment target\n"
    "  §10 — Key files (live components)\n"
    "  §11 — Conventions (Python 3.10.12, SQLite WAL, heartbeats,\n"
    "    JSON sanitization, syntax gate, file hygiene)\n"
    "  §16 — Parallel-agent design constraints (per-call prompt budget,\n"
    "    scout fanout caps, scratchpad single-writer rule, memory-layer\n"
    "    concurrency, scheduler priority classes, three flavors of\n"
    "    parallelism ranked)\n"
    "  §32 — Long-term constraints on self-modification (scope\n"
    "    boundaries, schema evolution discipline, destructive-op\n"
    "    gating, the Stage-1 extension surface)\n"
    "\n"
    "Sections §14-§31 and §33+ are session logs documenting how the "
    "system was built. Each ends with \"Open items\" carrying forward "
    "plus \"Don't do\" lists framed at the implementing-Claude audience. "
    "The logs are available if operational history is wanted; they are "
    "not load-bearing for the running system's current behavior. The "
    "design itself lives in the sections above.\n"
    "\n"
    "Read with bash_readonly: head -n 200 to sample the top, grep -n "
    "'^## ' to enumerate sections, sed -n '/^## 32/,/^---$/p' to pull "
    "one section in full.\n"
    "\n"
    "Four targeted self_knowledge memories accompany this index "
    "covering the design overview, conventions, parallel-agent design, "
    "and long-term constraints respectively. Following them gives the "
    "distilled content without reading the full file; the file is the "
    "authoritative source where the distilled content is ambiguous or "
    "silent."
)


# (content, category, tags, weight)
# Tags chosen for FTS-recall coverage (deliberate synonym over-inclusion);
# see self_knowledge_drafts.md for framing rationale.
ENTRIES = [
    (
        ENTRY_DESIGN_OVERVIEW,
        "fact",
        "design, architecture, leviathan, system_overview, self_model, stage_1",
        2.0,
    ),
    (
        ENTRY_CONVENTIONS,
        "fact",
        "conventions, constraints, python, sqlite, heartbeat, code_style, invariants",
        2.0,
    ),
    (
        ENTRY_PARALLEL_DESIGN,
        "fact",
        "parallelism, scout, fanout, prompt_budget, scratchpad, scheduler, concurrency, capacity",
        2.0,
    ),
    (
        ENTRY_LONG_TERM_CONSTRAINTS,
        "fact",
        "self_modification, scope, schema, migration, destructive, allowlist, data_preservation, operational_stability",
        2.0,
    ),
    (
        ENTRY_BRIEFING_INDEX,
        "pattern",
        "design, briefing, index, documentation, self, meta",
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

    print(f"\n=== Seed self-knowledge memory entries ({len(ENTRIES)}) ===")
    ts = datetime.now(timezone.utc).isoformat()
    inserted = 0
    duplicates = 0
    for i, (content, category, tags, weight) in enumerate(ENTRIES, 1):
        # Preview is the first sentence-ish for readability.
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
            source_refs="self_knowledge_v1",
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
