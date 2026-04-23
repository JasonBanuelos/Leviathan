"""
Goal DAG Migration Runner — Sub-stage 1a of Leviathan v2.3 Stage 1.

Architecture: runner-builds-context, agent-emits-structured-action.
Each cycle the runner queries the DB for a state header + task sample,
passes it to the agent via run_single_turn, parses a MigrationAction
Pydantic payload, and dispatches each operation against the DB.

Two phases:
  Phase 1 (goal_migration_phase_1) — create_goal + add_goal_edge.
  Phase 2 (goal_migration_phase_2) — assign_task. May emit a
    request_phase_1_reopen status, which flips the runner back to
    Phase 1 for one more pass before resuming Phase 2.

This is intentionally a one-off script. It is NOT part of the live
cognitive loop. Run it once (or a few times if you want to iterate
on the prompts) and then the pipeline can start normally.

Usage:
  python3 run_goal_migration.py              # auto: phase 1, then phase 2
  python3 run_goal_migration.py --phase 1    # only phase 1
  python3 run_goal_migration.py --phase 2    # only phase 2
  python3 run_goal_migration.py --dry-run    # print ops without applying
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)


def _load_dotenv(path: str = ".env") -> None:
    """Populate os.environ from a KEY=value file. Shell-exported vars win.
    Silent no-op if the file is missing."""
    if not os.path.isfile(path):
        return
    with open(path) as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:]
            if "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            os.environ.setdefault(key, val)


_load_dotenv()

from db import MiniDatabase, MIGRATION_DEFAULT_GOAL_ID, make_id
from prompt_loader import PromptLoader
from agents import AgentRunner, get_model_name

from openai import OpenAI


DB_PATH = os.environ.get("MINI_DB_PATH", "data/cognitive_run.db")
PROMPTS_DIR = os.environ.get("MINI_PROMPTS_DIR", "prompts")

# Migration prompts are bigger than the live pipeline's — corpus dumps
# can approach 20K input tokens, and Kimi via VT's proxy can take a few
# minutes to return. Use a dedicated long-timeout client.
MIGRATION_API_TIMEOUT = 900.0  # 15 minutes


def _build_migration_client() -> OpenAI:
    api_key = os.environ.get("MINI_VT_API_KEY")
    base_url = os.environ.get("MINI_VT_BASE_URL", "https://llm-api.arc.vt.edu/api/v1")
    if not api_key:
        raise EnvironmentError(
            "MINI_VT_API_KEY not set — check .env or shell environment."
        )
    return OpenAI(api_key=api_key, base_url=base_url, timeout=MIGRATION_API_TIMEOUT)

PHASE1_CYCLE_CAP = 15
PHASE1_MAX_NEW_GOALS = 5
PHASE1_MAX_NEW_EDGES = 5
SAMPLE_SIZE = 25  # Phase 2 only
PHASE1_TASK_GOAL_CHARS_MAX = 60
PHASE1_TASK_GOAL_CHARS_MIN = 25
PHASE1_TARGET_CORPUS_CHARS = 45_000  # aims ~12K tokens — fast round-trip
PHASE1_MAX_CORPUS_CHARS = 60_000     # hard ceiling; truncates above this
# Phase 1 shows a rotating slice of sentinel tasks per cycle so each
# prompt stays small enough that VT's openresty proxy (60-120s cap)
# doesn't 504. All already-assigned goals are shown every cycle, so
# coverage accumulates — the agent never loses context about what it
# has already built, only rotates through fresh sentinel clusters.
PHASE1_SENTINEL_CHUNK_SIZE = 150


def _adaptive_task_chars(n_tasks: int) -> int:
    """Pick a per-task goal-text budget so the rendered corpus aims
    near PHASE1_TARGET_CORPUS_CHARS. Returns MIN..MAX clamped."""
    if n_tasks <= 0:
        return PHASE1_TASK_GOAL_CHARS_MAX
    overhead_per_row = 35  # id + [domain/status] brackets + punctuation
    header_overhead = 3_000
    budget = (PHASE1_TARGET_CORPUS_CHARS - header_overhead) // n_tasks - overhead_per_row
    return max(PHASE1_TASK_GOAL_CHARS_MIN, min(PHASE1_TASK_GOAL_CHARS_MAX, budget))
# Phase 2 can assign every task it sees — don't starve a cycle that
# already has all the context it needs.
PHASE2_MAX_ASSIGNS = SAMPLE_SIZE
# Phase 2's cap is sized to the corpus: minimum cycles needed is
# ceil(N / MAX_ASSIGNS); ×3 covers partial cycles, reopens, and
# tasks the agent legitimately leaves for later. Floor at 50 so tiny
# corpora still get a few attempts, cap at 500 as a runaway guard.
PHASE2_CYCLE_MIN = 50
PHASE2_CYCLE_MAX = 500
PHASE2_HEADROOM = 3
REASONING_TAIL = 400


def _phase2_cycle_cap(initial_sentinel_count: int) -> int:
    import math
    needed = math.ceil(initial_sentinel_count / max(PHASE2_MAX_ASSIGNS, 1))
    return max(PHASE2_CYCLE_MIN, min(PHASE2_CYCLE_MAX, needed * PHASE2_HEADROOM))


# =====================================================================
# Pydantic schemas for MigrationAction
# =====================================================================

class CreateGoalOp(BaseModel):
    op: Literal["create_goal"]
    goal_description: str
    goal_priority: int = 0


class AddGoalEdgeOp(BaseModel):
    op: Literal["add_goal_edge"]
    from_goal: str
    to_goal: str
    relation: Literal["contributes_to", "requires", "related"]


class AssignTaskOp(BaseModel):
    op: Literal["assign_task"]
    task_id: str
    goal_id: str


MigrationOp = Union[CreateGoalOp, AddGoalEdgeOp, AssignTaskOp]


class MigrationAction(BaseModel):
    reasoning: str
    operations: list[MigrationOp] = Field(default_factory=list)
    status: Literal["continue", "done", "request_phase_1_reopen"] = "continue"
    status_note: Optional[str] = None


# =====================================================================
# State-header + task-sample builders
# =====================================================================

def _list_real_goals(db: MiniDatabase) -> list[dict]:
    """Every goal except the sentinel, ordered by priority desc then id."""
    with db._get_connection() as conn:
        cur = conn.execute(
            """
            SELECT id, description, priority, status
            FROM goals
            WHERE id != ?
            ORDER BY priority DESC, id ASC
            """,
            (MIGRATION_DEFAULT_GOAL_ID,),
        )
        return [dict(r) for r in cur.fetchall()]


def _count_edges(db: MiniDatabase) -> int:
    with db._get_connection() as conn:
        cur = conn.execute("SELECT COUNT(*) AS n FROM goal_edges")
        return cur.fetchone()["n"]


def _count_sentinel_tasks(db: MiniDatabase) -> int:
    with db._get_connection() as conn:
        cur = conn.execute(
            "SELECT COUNT(*) AS n FROM tasks WHERE goal_id = ?",
            (MIGRATION_DEFAULT_GOAL_ID,),
        )
        return cur.fetchone()["n"]


def _sample_sentinel_tasks(db: MiniDatabase, limit: int) -> list[dict]:
    """Random sample of sentinel tasks, annotated with parent goal_id."""
    with db._get_connection() as conn:
        cur = conn.execute(
            """
            SELECT
                t.id,
                t.goal AS goal_text,
                t.domain,
                t.status,
                t.parent_id,
                p.goal_id AS parent_goal_id,
                p.goal   AS parent_goal_text
            FROM tasks t
            LEFT JOIN tasks p ON p.id = t.parent_id
            WHERE t.goal_id = ?
            ORDER BY RANDOM()
            LIMIT ?
            """,
            (MIGRATION_DEFAULT_GOAL_ID, limit),
        )
        return [dict(r) for r in cur.fetchall()]


def _format_goal_list(goals: list[dict]) -> str:
    if not goals:
        return "  (no real goals yet)"
    lines = []
    for g in goals:
        desc = g["description"]
        if len(desc) > 120:
            desc = desc[:117] + "..."
        lines.append(f"  - {g['id']} [p={g['priority']} {g['status']}]: {desc}")
    return "\n".join(lines)


def _format_task_sample(tasks: list[dict]) -> str:
    if not tasks:
        return "  (no sentinel tasks sampled)"
    lines = []
    for t in tasks:
        goal_text = (t["goal_text"] or "").replace("\n", " ")
        if len(goal_text) > 160:
            goal_text = goal_text[:157] + "..."
        parent_bits = ""
        if t.get("parent_id"):
            parent_bits = (
                f" parent={t['parent_id']}"
                f" parent_goal={t.get('parent_goal_id') or '-'}"
            )
        lines.append(
            f"  - {t['id']} [{t.get('domain') or '-'}/{t.get('status') or '-'}]"
            f"{parent_bits}: {goal_text}"
        )
    return "\n".join(lines)


def _list_all_tasks_compact(db: MiniDatabase) -> list[dict]:
    """Every task with {id, domain, status, goal_text, goal_id}. Root-first order."""
    with db._get_connection() as conn:
        cur = conn.execute(
            """
            SELECT id, domain, status, goal, goal_id, parent_id
            FROM tasks
            ORDER BY (parent_id IS NULL) DESC, goal_id, id
            """
        )
        return [dict(r) for r in cur.fetchall()]


def _format_phase1_corpus(
    tasks: list[dict],
    sentinel_slice: Optional[tuple[int, int]] = None,
) -> tuple[str, bool, int]:
    """Render the task corpus grouped by current goal_id.

    If sentinel_slice=(start, end) is provided, only that slice of
    sentinel tasks is rendered (rotating chunk). All already-assigned
    goals are always rendered in full so the agent sees its accumulated
    coverage.

    Returns (rendered_text, was_truncated, per_task_char_budget).
    """
    by_goal: dict[Optional[str], list[dict]] = {}
    for t in tasks:
        by_goal.setdefault(t.get("goal_id"), []).append(t)

    all_sentinel = by_goal.get(MIGRATION_DEFAULT_GOAL_ID, [])
    if sentinel_slice is not None:
        start, end = sentinel_slice
        sentinel_shown = all_sentinel[start:end]
    else:
        sentinel_shown = all_sentinel

    # Budget based on what's actually being rendered, not the full corpus.
    rendered_count = len(tasks) - len(all_sentinel) + len(sentinel_shown)
    task_chars = _adaptive_task_chars(rendered_count)

    def fmt_task(t: dict) -> str:
        g = (t.get("goal") or "").replace("\n", " ").strip()
        if len(g) > task_chars:
            g = g[: max(task_chars - 3, 1)] + "..."
        return f"    - {t['id']} [{t.get('domain') or '-'}/{t.get('status') or '-'}]: {g}"

    sections: list[str] = []

    assigned_ids = [gid for gid in by_goal.keys()
                    if gid and gid != MIGRATION_DEFAULT_GOAL_ID]
    if assigned_ids:
        sections.append("ALREADY ASSIGNED (grouped by goal):")
        for gid in sorted(assigned_ids):
            sections.append(f"  {gid}:")
            sections.extend(fmt_task(t) for t in by_goal[gid])

    if sentinel_shown:
        if sentinel_slice is not None:
            start, end = sentinel_slice
            sections.append(
                f"\nSENTINEL SLICE [{start}:{end}] of {len(all_sentinel)} "
                f"({len(sentinel_shown)} tasks this cycle):"
            )
        else:
            sections.append(f"\nUNASSIGNED (on sentinel, {len(sentinel_shown)} tasks):")
        sections.extend(fmt_task(t) for t in sentinel_shown)

    null_tasks = by_goal.get(None, [])
    if null_tasks:
        sections.append(f"\nNULL goal_id ({len(null_tasks)} tasks, should be backfilled):")
        sections.extend(fmt_task(t) for t in null_tasks)

    text = "\n".join(sections) if sections else "  (no tasks in DB)"
    truncated = False
    if len(text) > PHASE1_MAX_CORPUS_CHARS:
        text = text[:PHASE1_MAX_CORPUS_CHARS] + "\n  ... [TRUNCATED — corpus exceeds hard ceiling]"
        truncated = True
    return text, truncated, task_chars


def _build_phase1_user_content(
    db: MiniDatabase, prev_reasoning: str, cycle: int
) -> str:
    goals = _list_real_goals(db)
    tasks = _list_all_tasks_compact(db)
    sentinel_total = sum(1 for t in tasks if t.get("goal_id") == MIGRATION_DEFAULT_GOAL_ID)

    # Rotate through sentinel tasks across cycles. Cycle 1 shows slice 0,
    # cycle 2 shows slice 1, ... wrapping around at the end.
    if PHASE1_SENTINEL_CHUNK_SIZE and sentinel_total > PHASE1_SENTINEL_CHUNK_SIZE:
        n_slices = (sentinel_total + PHASE1_SENTINEL_CHUNK_SIZE - 1) // PHASE1_SENTINEL_CHUNK_SIZE
        slice_idx = (cycle - 1) % n_slices
        start = slice_idx * PHASE1_SENTINEL_CHUNK_SIZE
        end = min(start + PHASE1_SENTINEL_CHUNK_SIZE, sentinel_total)
        sentinel_slice = (start, end)
        slice_note = f"slice {slice_idx + 1}/{n_slices} (tasks {start}-{end-1})"
    else:
        sentinel_slice = None
        slice_note = "full sentinel set"

    corpus, truncated, task_chars = _format_phase1_corpus(tasks, sentinel_slice)
    trunc_note = " (truncated — treat as representative)" if truncated else ""
    print(f"  Phase 1 corpus: {slice_note}, "
          f"per-task budget={task_chars} chars, total={len(corpus)} chars")
    return (
        f"CYCLE {cycle} — PHASE 1 (create goals)\n"
        f"============================================================\n"
        f"STATE HEADER\n"
        f"  real_goals: {len(goals)}\n"
        f"  goal_edges: {_count_edges(db)}\n"
        f"  total_tasks: {len(tasks)}\n"
        f"  tasks_on_sentinel: {sentinel_total}\n"
        f"  showing: {slice_note}\n"
        f"\n"
        f"EXISTING GOALS\n{_format_goal_list(goals)}\n"
        f"\n"
        f"TASK CORPUS{trunc_note}\n{corpus}\n"
        f"\n"
        f"PREVIOUS CYCLE REASONING TAIL\n  {prev_reasoning or '(none)'}\n"
        f"\n"
        f"This cycle shows a rotating slice of sentinel tasks; all goals "
        f"you've already created are shown in full above. Across cycles "
        f"the slice rotates through the entire sentinel set. Emit a "
        f"MigrationAction with up to {PHASE1_MAX_NEW_GOALS} create_goal "
        f"and {PHASE1_MAX_NEW_EDGES} add_goal_edge ops. Use NEW_GOAL_N to "
        f"reference a goal created earlier in the same operations list. "
        f"Set status='done' only after you've seen every slice at least "
        f"once and every sentinel task plausibly fits somewhere — Phase 2 "
        f"handles actual assignment."
    )


def _build_phase2_user_content(
    db: MiniDatabase, prev_reasoning: str, cycle: int
) -> str:
    goals = _list_real_goals(db)
    sample = _sample_sentinel_tasks(db, SAMPLE_SIZE)
    return (
        f"CYCLE {cycle} — PHASE 2 (assign tasks)\n"
        f"============================================================\n"
        f"STATE HEADER\n"
        f"  real_goals: {len(goals)}\n"
        f"  tasks_on_sentinel: {_count_sentinel_tasks(db)}\n"
        f"\n"
        f"EXISTING GOALS\n{_format_goal_list(goals)}\n"
        f"\n"
        f"SENTINEL TASKS TO ASSIGN\n{_format_task_sample(sample)}\n"
        f"\n"
        f"PREVIOUS CYCLE REASONING TAIL\n  {prev_reasoning or '(none)'}\n"
        f"\n"
        f"Emit a MigrationAction with up to {PHASE2_MAX_ASSIGNS} assign_task ops. "
        f"Only assign_task is valid this phase. Set status='request_phase_1_reopen' "
        f"if you find a cluster of tasks that no existing goal fits."
    )


# =====================================================================
# NEW_GOAL_N resolution
# =====================================================================

def _resolve_new_goal_refs(ops: list[MigrationOp], new_goal_ids: list[str]) -> list[MigrationOp]:
    """Replace NEW_GOAL_N tokens in add_goal_edge ops with real ids.

    NEW_GOAL_1 = new_goal_ids[0], etc. Raises ValueError on an invalid index.
    """
    def resolve(token: str) -> str:
        if not token.startswith("NEW_GOAL_"):
            return token
        try:
            idx = int(token.split("_")[-1]) - 1
        except ValueError as e:
            raise ValueError(f"Malformed NEW_GOAL token: {token}") from e
        if idx < 0 or idx >= len(new_goal_ids):
            raise ValueError(
                f"NEW_GOAL_{idx+1} references a goal not created this cycle "
                f"(only {len(new_goal_ids)} new goals in this batch)"
            )
        return new_goal_ids[idx]

    resolved: list[MigrationOp] = []
    for op in ops:
        if isinstance(op, AddGoalEdgeOp):
            resolved.append(
                AddGoalEdgeOp(
                    op="add_goal_edge",
                    from_goal=resolve(op.from_goal),
                    to_goal=resolve(op.to_goal),
                    relation=op.relation,
                )
            )
        else:
            resolved.append(op)
    return resolved


# =====================================================================
# Operation dispatchers
# =====================================================================

def _apply_phase1(
    db: MiniDatabase, action: MigrationAction, dry_run: bool
) -> tuple[int, int, int]:
    """Apply a Phase-1 MigrationAction. Returns (created_goals, created_edges, rejected)."""
    created_goals = 0
    created_edges = 0
    rejected = 0
    new_goal_ids: list[str] = []

    # First pass: create_goal ops (so NEW_GOAL_N tokens are resolvable)
    goal_ops = [o for o in action.operations if isinstance(o, CreateGoalOp)]
    other_ops = [o for o in action.operations if not isinstance(o, CreateGoalOp)]

    if len(goal_ops) > PHASE1_MAX_NEW_GOALS:
        print(f"⚠️  Rejecting cycle: {len(goal_ops)} create_goal ops exceeds cap of {PHASE1_MAX_NEW_GOALS}")
        return 0, 0, len(action.operations)

    for op in goal_ops:
        goal_id = make_id("goal")
        if dry_run:
            print(f"  [dry-run] create_goal({goal_id}, p={op.goal_priority}): {op.goal_description}")
            new_goal_ids.append(goal_id)
            created_goals += 1
            continue
        try:
            db.create_goal(goal_id, op.goal_description, priority=op.goal_priority)
            new_goal_ids.append(goal_id)
            created_goals += 1
        except Exception as e:
            print(f"⚠️  create_goal failed: {e}")
            rejected += 1

    # Resolve NEW_GOAL_N references in edge ops
    try:
        resolved = _resolve_new_goal_refs(other_ops, new_goal_ids)
    except ValueError as e:
        print(f"⚠️  Edge resolution failed: {e}")
        return created_goals, 0, rejected + len(other_ops)

    edge_ops = [o for o in resolved if isinstance(o, AddGoalEdgeOp)]
    if len(edge_ops) > PHASE1_MAX_NEW_EDGES:
        print(f"⚠️  Dropping {len(edge_ops) - PHASE1_MAX_NEW_EDGES} edge ops (cap: {PHASE1_MAX_NEW_EDGES})")
        edge_ops = edge_ops[:PHASE1_MAX_NEW_EDGES]

    for op in edge_ops:
        if dry_run:
            print(f"  [dry-run] add_goal_edge({op.from_goal} --{op.relation}--> {op.to_goal})")
            created_edges += 1
            continue
        try:
            db.add_goal_edge(op.from_goal, op.to_goal, op.relation)
            created_edges += 1
        except Exception as e:
            print(f"⚠️  add_goal_edge failed ({op.from_goal} -> {op.to_goal}): {e}")
            rejected += 1

    for op in resolved:
        if not isinstance(op, AddGoalEdgeOp):
            print(f"⚠️  Phase 1 rejects non-goal op: {op.op}")
            rejected += 1

    return created_goals, created_edges, rejected


def _apply_phase2(
    db: MiniDatabase, action: MigrationAction, dry_run: bool
) -> tuple[int, int]:
    """Apply a Phase-2 MigrationAction. Returns (assigned, rejected)."""
    assigned = 0
    rejected = 0

    assign_ops = [o for o in action.operations if isinstance(o, AssignTaskOp)]
    non_assign = [o for o in action.operations if not isinstance(o, AssignTaskOp)]

    for op in non_assign:
        print(f"⚠️  Phase 2 rejects non-assign op: {op.op}")
        rejected += 1

    if len(assign_ops) > PHASE2_MAX_ASSIGNS:
        print(f"⚠️  Dropping {len(assign_ops) - PHASE2_MAX_ASSIGNS} assign ops (cap: {PHASE2_MAX_ASSIGNS})")
        assign_ops = assign_ops[:PHASE2_MAX_ASSIGNS]

    for op in assign_ops:
        if op.goal_id == MIGRATION_DEFAULT_GOAL_ID:
            print(f"⚠️  Refusing to assign task {op.task_id} to the sentinel goal")
            rejected += 1
            continue
        if dry_run:
            print(f"  [dry-run] assign_task({op.task_id} -> {op.goal_id})")
            assigned += 1
            continue
        try:
            db.update_task_goal(op.task_id, op.goal_id)
            assigned += 1
        except Exception as e:
            print(f"⚠️  assign_task failed ({op.task_id} -> {op.goal_id}): {e}")
            rejected += 1

    return assigned, rejected


# =====================================================================
# Phase loops
# =====================================================================

def run_phase(
    phase: Literal[1, 2],
    db: MiniDatabase,
    loader: PromptLoader,
    dry_run: bool,
    client: Optional[OpenAI] = None,
) -> str:
    """Run one phase to completion. Returns the terminal status."""
    role = f"goal_migration_phase_{phase}"
    if phase == 1:
        cap = PHASE1_CYCLE_CAP
    else:
        cap = _phase2_cycle_cap(_count_sentinel_tasks(db))
        print(f"  Phase 2 cycle cap sized to corpus: {cap}")
    build_ctx = _build_phase1_user_content if phase == 1 else _build_phase2_user_content
    apply = _apply_phase1 if phase == 1 else _apply_phase2

    agent = AgentRunner(role=role, prompt_loader=loader, client=client)
    prev_reasoning = ""

    for cycle in range(1, cap + 1):
        print(f"\n=== Phase {phase} / cycle {cycle}/{cap} ===")
        user_content = build_ctx(db, prev_reasoning, cycle)
        parsed, raw = agent.run_single_turn(user_content, MigrationAction)
        if parsed is None:
            print(f"⚠️  Cycle {cycle}: parse failed. Raw head: {raw[:200]}")
            continue

        print(f"  reasoning: {parsed.reasoning[:300]}")
        result = apply(db, parsed, dry_run)
        if phase == 1:
            g, e, r = result
            print(f"  applied: goals={g} edges={e} rejected={r}")
        else:
            a, r = result
            print(f"  applied: assigned={a} rejected={r}")

        prev_reasoning = parsed.reasoning[-REASONING_TAIL:]

        if parsed.status == "done":
            print(f"✅ Phase {phase} done (cycle {cycle}): {parsed.status_note or ''}")
            return "done"
        if parsed.status == "request_phase_1_reopen":
            print(f"↩️  Phase {phase} requested reopen: {parsed.status_note or ''}")
            return "request_phase_1_reopen"

    print(f"⚠️  Phase {phase} hit cycle cap ({cap}). Stopping.")
    return "cap_hit"


def main():
    parser = argparse.ArgumentParser(description="Goal DAG migration runner")
    parser.add_argument("--phase", type=int, choices=[1, 2], default=None,
                        help="Run only a specific phase. Default: run 1 then 2.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print operations without applying to DB.")
    parser.add_argument("--allow-reopen", action="store_true", default=True,
                        help="Allow Phase 2 to trigger a single Phase 1 reopen pass (default: on).")
    parser.add_argument("--no-reopen", dest="allow_reopen", action="store_false",
                        help="Disable the Phase 1 reopen escape hatch.")
    args = parser.parse_args()

    print("🚀 Goal DAG migration starting...")
    print(f"  DB:      {DB_PATH}")
    print(f"  Prompts: {PROMPTS_DIR}")
    print(f"  Dry run: {args.dry_run}")

    db = MiniDatabase(DB_PATH)
    loader = PromptLoader(PROMPTS_DIR)
    client = _build_migration_client()
    print(f"  API timeout: {MIGRATION_API_TIMEOUT:.0f}s")

    start = _count_sentinel_tasks(db)
    print(f"  Sentinel tasks at start: {start}")

    phases_to_run: list[int] = [1, 2] if args.phase is None else [args.phase]
    reopened_once = False

    i = 0
    while i < len(phases_to_run):
        phase = phases_to_run[i]
        status = run_phase(phase, db, loader, args.dry_run, client=client)
        if status == "request_phase_1_reopen" and args.allow_reopen and not reopened_once:
            print("↩️  Reopening Phase 1 for one pass, then resuming Phase 2.")
            reopened_once = True
            # Re-run phase 1, then phase 2 again
            phases_to_run = phases_to_run[:i] + [1, 2] + phases_to_run[i+1:]
        i += 1

    end = _count_sentinel_tasks(db)
    print(f"\n📦 Migration complete. Sentinel tasks: {start} → {end}")


if __name__ == "__main__":
    main()
