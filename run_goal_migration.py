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

# Ask K2.6 to keep internal reasoning short. OpenAI-style param — if
# VT's vLLM endpoint respects it, per-call latency drops sharply;
# if it's ignored, we're no worse off. We prefer "low" to disabling
# thinking entirely (K2.5's lighter thinking produced good output and
# we don't want to regress quality; we just want LESS thinking, not
# none).
MIGRATION_EXTRA_BODY = {"reasoning_effort": "low"}


def _build_migration_client() -> OpenAI:
    api_key = os.environ.get("MINI_VT_API_KEY")
    base_url = os.environ.get("MINI_VT_BASE_URL", "https://llm-api.arc.vt.edu/api/v1")
    if not api_key:
        raise EnvironmentError(
            "MINI_VT_API_KEY not set — check .env or shell environment."
        )
    return OpenAI(api_key=api_key, base_url=base_url, timeout=MIGRATION_API_TIMEOUT)

# --- Design pass (rotating slices, goals + edges ONLY, no assignments) ---
DESIGN_MAX_NEW_GOALS = 5
DESIGN_MAX_NEW_EDGES = 5
DESIGN_TASK_GOAL_CHARS_MAX = 60
DESIGN_TASK_GOAL_CHARS_MIN = 25
DESIGN_TARGET_CORPUS_CHARS = 45_000
DESIGN_MAX_CORPUS_CHARS = 60_000
# With streaming enabled (see MIGRATION stream=True in run_design_pass),
# proxy ceiling is effectively a non-issue — the connection stays alive
# as long as tokens keep flowing. So we can afford bigger slices per
# cycle, which means fewer cycles total and less wall time overall.
# If per-cycle wall time becomes uncomfortable (>20 min), drop this.
DESIGN_SENTINEL_CHUNK_SIZE = 80
DESIGN_MIN_CYCLES = 5
DESIGN_MAX_CYCLES = 30

# --- Assign pass (rotating slices, assignments ONLY, stable DAG) ---
# One op per task, so chunk size directly caps output decision count.
# K2.6 handled ~25-30 assignments per call in earlier runs without
# hitting the proxy's ~17-20 min ceiling.
ASSIGN_CHUNK_SIZE = 30
ASSIGN_MIN_CYCLES = 5
ASSIGN_MAX_CYCLES = 60
ASSIGN_RETRY_HEADROOM = 1.5  # extra cycles so tasks skipped once get
                              # another look as the slice rotates.

# --- Review pass (no tasks shown, agent refactors the DAG) ---
REVIEW_CYCLE_CAP = 3
REVIEW_MAX_OPS = 8

# --- Refine pass (decompose each real goal into children) ---
# Iterates through every real goal in priority-desc order. Skips any goal
# whose task count is below REFINE_MIN_TASKS — small goals don't need
# decomposition. Each cycle is scoped to ONE target goal: the agent sees
# that goal's description, all its tasks, plus the full existing DAG
# for context (so cross-cutting relationships to other goals' children
# can emerge). Children created in a refine cycle are auto-edged
# contributes_to target by the runner — the agent doesn't have to
# emit that edge explicitly.
REFINE_MIN_TASKS = 10
REFINE_MAX_CHILDREN = 6       # create_goal cap per cycle
REFINE_MAX_CROSS_EDGES = 6    # add_goal_edge cap for cross-cutting
REFINE_TASK_GOAL_CHARS = 100  # wider budget than design since we scope
                               # to one goal's tasks and need clearer
                               # thematic signal to decide how to split
REFINE_MAX_CORPUS_CHARS = 60_000

REASONING_TAIL = 400


def _design_cycle_count(sentinel_count: int) -> int:
    import math
    if sentinel_count <= 0:
        return 0
    n_slices = math.ceil(sentinel_count / DESIGN_SENTINEL_CHUNK_SIZE)
    # 1.5 headroom so any slice that 504s gets retried on the rotation.
    return max(DESIGN_MIN_CYCLES, min(DESIGN_MAX_CYCLES, int(n_slices * 1.5)))


def _assign_cycle_count(sentinel_count: int) -> int:
    import math
    if sentinel_count <= 0:
        return 0
    n_slices = math.ceil(sentinel_count / ASSIGN_CHUNK_SIZE)
    return max(ASSIGN_MIN_CYCLES, min(ASSIGN_MAX_CYCLES, int(n_slices * ASSIGN_RETRY_HEADROOM)))


def _adaptive_task_chars(n_tasks: int) -> int:
    """Per-task goal-text budget so the rendered corpus aims near
    DESIGN_TARGET_CORPUS_CHARS. Clamped to MIN..MAX."""
    if n_tasks <= 0:
        return DESIGN_TASK_GOAL_CHARS_MAX
    overhead_per_row = 35  # id + [domain/status] brackets + punctuation
    header_overhead = 3_000
    budget = (DESIGN_TARGET_CORPUS_CHARS - header_overhead) // n_tasks - overhead_per_row
    return max(DESIGN_TASK_GOAL_CHARS_MIN, min(DESIGN_TASK_GOAL_CHARS_MAX, budget))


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


class MergeGoalsOp(BaseModel):
    """Review-pass only: absorb from_goal's tasks/edges into to_goal, then delete from_goal."""
    op: Literal["merge_goals"]
    from_goal: str
    to_goal: str
    reason: str


class DeleteGoalOp(BaseModel):
    """Review-pass only: remove a goal that has no tasks (use merge_goals if it does)."""
    op: Literal["delete_goal"]
    goal_id: str
    reason: str


class UpdateGoalDescriptionOp(BaseModel):
    """Review-pass only: rephrase a goal's description for clarity."""
    op: Literal["update_goal_description"]
    goal_id: str
    new_description: str


MigrationOp = Union[
    CreateGoalOp,
    AddGoalEdgeOp,
    AssignTaskOp,
    MergeGoalsOp,
    DeleteGoalOp,
    UpdateGoalDescriptionOp,
]


class MigrationAction(BaseModel):
    reasoning: str
    operations: list[MigrationOp] = Field(default_factory=list)
    status: Literal["continue", "done"] = "continue"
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


def _format_design_corpus(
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
    if len(text) > DESIGN_MAX_CORPUS_CHARS:
        text = text[:DESIGN_MAX_CORPUS_CHARS] + "\n  ... [TRUNCATED — corpus exceeds hard ceiling]"
        truncated = True
    return text, truncated, task_chars


def _build_design_user_content(
    db: MiniDatabase,
    prev_reasoning: str,
    cycle: int,
    virtual_goals: Optional[list[dict]] = None,
) -> str:
    """Build the design-pass prompt. virtual_goals is used in dry-run mode
    to simulate accumulated goals across cycles."""
    goals = _list_real_goals(db)
    if virtual_goals:
        goals = goals + virtual_goals
    tasks = _list_all_tasks_compact(db)
    sentinel_total = sum(1 for t in tasks if t.get("goal_id") == MIGRATION_DEFAULT_GOAL_ID)

    if DESIGN_SENTINEL_CHUNK_SIZE and sentinel_total > DESIGN_SENTINEL_CHUNK_SIZE:
        n_slices = (sentinel_total + DESIGN_SENTINEL_CHUNK_SIZE - 1) // DESIGN_SENTINEL_CHUNK_SIZE
        slice_idx = (cycle - 1) % n_slices
        start = slice_idx * DESIGN_SENTINEL_CHUNK_SIZE
        end = min(start + DESIGN_SENTINEL_CHUNK_SIZE, sentinel_total)
        sentinel_slice = (start, end)
        slice_note = f"slice {slice_idx + 1}/{n_slices} (tasks {start}-{end-1})"
    else:
        sentinel_slice = None
        slice_note = "full sentinel set"

    corpus, truncated, task_chars = _format_design_corpus(tasks, sentinel_slice)
    trunc_note = " (truncated — treat as representative)" if truncated else ""
    print(f"  Design corpus: {slice_note}, "
          f"per-task budget={task_chars} chars, total={len(corpus)} chars")
    return (
        f"CYCLE {cycle} — DESIGN PASS (create goals and edges)\n"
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
        f"Design new goals and edges only — do NOT assign tasks in this "
        f"pass. Up to {DESIGN_MAX_NEW_GOALS} create_goal and "
        f"{DESIGN_MAX_NEW_EDGES} add_goal_edge ops per cycle. Use "
        f"NEW_GOAL_N to reference a goal created earlier in the same "
        f"operations list.\n"
        f"\n"
        f"Across cycles the slice rotates through the full sentinel set. "
        f"Set status='done' once every slice has been seen and the DAG "
        f"covers the corpus coherently — the assign pass handles actual "
        f"task-to-goal placement after you're done."
    )


def _build_assign_user_content(
    db: MiniDatabase,
    prev_reasoning: str,
    cycle: int,
) -> tuple[str, list[str]]:
    """Build the assign-pass prompt. Returns (user_content, slice_task_ids).
    The agent sees the full (stable) real-goal list and a rotating slice
    of sentinel tasks it should assign this cycle."""
    goals = _list_real_goals(db)
    sentinel_total = _count_sentinel_tasks(db)

    # Pull the rotating slice of sentinel tasks.
    with db._get_connection() as conn:
        cur = conn.execute(
            """
            SELECT t.id, t.goal AS goal_text, t.domain, t.status,
                   t.parent_id, p.goal_id AS parent_goal_id
            FROM tasks t
            LEFT JOIN tasks p ON p.id = t.parent_id
            WHERE t.goal_id = ?
            ORDER BY t.id
            LIMIT ? OFFSET ?
            """,
            (
                MIGRATION_DEFAULT_GOAL_ID,
                ASSIGN_CHUNK_SIZE,
                ((cycle - 1) * ASSIGN_CHUNK_SIZE) % max(sentinel_total, 1),
            ),
        )
        slice_tasks = [dict(r) for r in cur.fetchall()]

    slice_ids = [t["id"] for t in slice_tasks]

    def fmt(t: dict) -> str:
        gt = (t.get("goal_text") or "").replace("\n", " ").strip()
        if len(gt) > 160:
            gt = gt[:157] + "..."
        parent_bits = ""
        if t.get("parent_id"):
            parent_bits = f" parent={t['parent_id']} parent_goal={t.get('parent_goal_id') or '-'}"
        return (
            f"  - {t['id']} [{t.get('domain') or '-'}/{t.get('status') or '-'}]"
            f"{parent_bits}: {gt}"
        )

    slice_body = "\n".join(fmt(t) for t in slice_tasks) if slice_tasks else "  (no sentinel tasks this cycle)"
    print(f"  Assign slice: {len(slice_tasks)} tasks, sentinel remaining={sentinel_total}")

    user_content = (
        f"CYCLE {cycle} — ASSIGN PASS (place tasks onto the finished DAG)\n"
        f"============================================================\n"
        f"The design pass is closed. The DAG below is stable — your only\n"
        f"job is to place each task in this slice onto the goal it best\n"
        f"contributes to.\n"
        f"\n"
        f"STATE HEADER\n"
        f"  real_goals: {len(goals)}\n"
        f"  goal_edges: {_count_edges(db)}\n"
        f"  tasks_on_sentinel: {sentinel_total}\n"
        f"  slice_size: {len(slice_tasks)}\n"
        f"\n"
        f"EXISTING GOALS\n{_format_goal_list(goals)}\n"
        f"\n"
        f"SENTINEL TASKS TO ASSIGN THIS CYCLE\n{slice_body}\n"
        f"\n"
        f"PREVIOUS CYCLE REASONING TAIL\n  {prev_reasoning or '(none)'}\n"
        f"\n"
        f"Emit up to {ASSIGN_CHUNK_SIZE} assign_task ops. Only assign_task\n"
        f"is valid — no create_goal, no add_goal_edge (the DAG is closed\n"
        f"for this pass). Skip a task only when no goal genuinely fits;\n"
        f"the rotation will bring it back. Set status='done' when the\n"
        f"sentinel count in the state header reaches zero (or near-zero)."
    )
    return user_content, slice_ids


def _format_review_dag(db: MiniDatabase) -> str:
    """Render the DAG for the review pass: every goal with task counts,
    every edge. No task text — focus is structural critique."""
    goals = _list_real_goals(db)
    counts = db.count_tasks_per_goal()
    lines = ["GOALS (id, priority, status, task_count, description):"]
    for g in goals:
        n = counts.get(g["id"], 0)
        desc = g["description"]
        if len(desc) > 200:
            desc = desc[:197] + "..."
        lines.append(
            f"  - {g['id']} [p={g['priority']} {g['status']} tasks={n}]: {desc}"
        )

    with db._get_connection() as conn:
        cur = conn.execute(
            "SELECT from_goal, to_goal, relation FROM goal_edges "
            "ORDER BY from_goal, to_goal"
        )
        edges = [dict(r) for r in cur.fetchall()]
    if edges:
        lines.append("")
        lines.append("EDGES (from --relation--> to):")
        for e in edges:
            lines.append(f"  - {e['from_goal']} --{e['relation']}--> {e['to_goal']}")
    else:
        lines.append("")
        lines.append("EDGES: (none)")

    sentinel_count = _count_sentinel_tasks(db)
    lines.append("")
    lines.append(f"REMAINING ON SENTINEL: {sentinel_count} tasks")
    if sentinel_count:
        lines.append(
            "  (these are tasks the design pass could not place; they will "
            "stay on the sentinel unless the review surfaces a gap.)"
        )
    return "\n".join(lines)


def _build_review_user_content(
    db: MiniDatabase, prev_reasoning: str, cycle: int
) -> str:
    dag = _format_review_dag(db)
    return (
        f"CYCLE {cycle}/{REVIEW_CYCLE_CAP} — REVIEW PASS (refactor the DAG)\n"
        f"============================================================\n"
        f"The design pass is complete. Step back and audit the DAG you built.\n"
        f"You see the goals + edges + per-goal task counts only — no task\n"
        f"text. The job is structural critique, not assignment.\n"
        f"\n"
        f"{dag}\n"
        f"\n"
        f"PREVIOUS CYCLE REASONING TAIL\n  {prev_reasoning or '(none)'}\n"
        f"\n"
        f"VALID OPERATIONS THIS PASS:\n"
        f"  - merge_goals(from_goal, to_goal, reason): when two goals are\n"
        f"    semantic duplicates or one is strictly subsumed by another.\n"
        f"    Tasks/edges from from_goal move to to_goal, then from_goal\n"
        f"    is deleted.\n"
        f"  - delete_goal(goal_id, reason): only for goals with zero tasks.\n"
        f"    Use when a goal turned out to be unnecessary.\n"
        f"  - update_goal_description(goal_id, new_description): rephrase\n"
        f"    a goal for clarity. Don't change its meaning, just sharpen it.\n"
        f"  - add_goal_edge(from, to, relation): if you spot missing\n"
        f"    structural relationships during the audit.\n"
        f"\n"
        f"create_goal and assign_task are NOT valid here — design pass is\n"
        f"closed. Up to {REVIEW_MAX_OPS} ops total per cycle.\n"
        f"\n"
        f"Set status='done' when the DAG is internally clean (no obvious\n"
        f"duplicates, no orphans, descriptions are sharp). If everything\n"
        f"looks fine on cycle 1, status='done' immediately is the right\n"
        f"answer."
    )


def _list_goals_with_counts(db: MiniDatabase) -> list[dict]:
    """Every real goal with a 'task_count' field, ordered priority desc."""
    counts = db.count_tasks_per_goal()
    goals = _list_real_goals(db)
    for g in goals:
        g["task_count"] = counts.get(g["id"], 0)
    return goals


def _list_tasks_for_goal(db: MiniDatabase, goal_id: str) -> list[dict]:
    with db._get_connection() as conn:
        cur = conn.execute(
            "SELECT id, goal, domain, status, parent_id "
            "FROM tasks WHERE goal_id = ? ORDER BY id",
            (goal_id,),
        )
        return [dict(r) for r in cur.fetchall()]


def _build_refine_user_content(
    db: MiniDatabase,
    target: dict,
    prev_reasoning: str,
) -> tuple[str, list[str]]:
    """Build the refine-pass prompt for ONE target goal. Returns
    (user_content, target_task_ids) — the runner uses target_task_ids
    to gate assign_task ops to this goal's own tasks.
    """
    goals = _list_goals_with_counts(db)
    tasks = _list_tasks_for_goal(db, target["id"])
    target_task_ids = [t["id"] for t in tasks]

    # Rendered task budget: wider than design (one goal at a time).
    per_task_chars = REFINE_TASK_GOAL_CHARS

    def fmt_task(t: dict) -> str:
        g = (t.get("goal") or "").replace("\n", " ").strip()
        if len(g) > per_task_chars:
            g = g[: per_task_chars - 3] + "..."
        return f"    - {t['id']} [{t.get('domain') or '-'}/{t.get('status') or '-'}]: {g}"

    # Goal context: every real goal + task count + description (truncated).
    goal_lines = []
    for g in sorted(goals, key=lambda x: (-x["priority"], x["id"])):
        desc = (g["description"] or "").replace("\n", " ").strip()
        if len(desc) > 120:
            desc = desc[:117] + "..."
        marker = " ← TARGET" if g["id"] == target["id"] else ""
        goal_lines.append(
            f"  - {g['id']} [p={g['priority']} tasks={g['task_count']}]{marker}: {desc}"
        )
    goals_block = "\n".join(goal_lines)

    # Edge list so agent sees structure.
    with db._get_connection() as conn:
        cur = conn.execute(
            "SELECT from_goal, to_goal, relation FROM goal_edges "
            "ORDER BY from_goal, to_goal"
        )
        edges = [dict(r) for r in cur.fetchall()]
    edges_block = (
        "\n".join(f"  - {e['from_goal']} --{e['relation']}--> {e['to_goal']}"
                  for e in edges)
        if edges else "  (no edges yet)"
    )

    tasks_block = "\n".join(fmt_task(t) for t in tasks) if tasks \
        else "  (no tasks on this goal)"
    if len(tasks_block) > REFINE_MAX_CORPUS_CHARS:
        tasks_block = tasks_block[:REFINE_MAX_CORPUS_CHARS] + \
            "\n  ... [TRUNCATED — task list exceeds hard ceiling]"

    target_desc = (target["description"] or "").strip()

    print(f"  Refine target: {target['id']} [p={target['priority']} "
          f"tasks={len(tasks)}]")

    user_content = (
        f"REFINE PASS — target goal: {target['id']}\n"
        f"============================================================\n"
        f"TARGET GOAL\n"
        f"  id:          {target['id']}\n"
        f"  priority:    {target['priority']}\n"
        f"  description: {target_desc}\n"
        f"  task_count:  {len(tasks)}\n"
        f"\n"
        f"FULL DAG CONTEXT (existing goals, task counts, priorities)\n"
        f"{goals_block}\n"
        f"\n"
        f"EXISTING EDGES\n{edges_block}\n"
        f"\n"
        f"TASKS CURRENTLY ON THE TARGET GOAL\n{tasks_block}\n"
        f"\n"
        f"PREVIOUS CYCLE REASONING TAIL\n  {prev_reasoning or '(none)'}\n"
        f"\n"
        f"YOUR JOB: decompose this target into appropriately-sized child\n"
        f"goals if warranted. For each child you create, assign the\n"
        f"subset of the target's tasks that belong to it.\n"
        f"\n"
        f"VALID OPERATIONS THIS CYCLE:\n"
        f"  - create_goal: up to {REFINE_MAX_CHILDREN}. Each new goal is\n"
        f"    auto-edged contributes_to the target ({target['id']}) by the\n"
        f"    runner — do NOT emit that edge yourself.\n"
        f"  - assign_task: only for tasks currently on the target. Use\n"
        f"    NEW_GOAL_N to refer to a child created this cycle. Tasks\n"
        f"    that don't fit a new child can be left on the target.\n"
        f"  - add_goal_edge: for CROSS-CUTTING relationships only —\n"
        f"    related or requires edges between your new children and\n"
        f"    existing goals from OTHER subtrees. Don't re-emit\n"
        f"    contributes_to edges to the target (auto-added).\n"
        f"\n"
        f"NOT valid: merge_goals, delete_goal, update_goal_description,\n"
        f"update_goal_priority — those are review-pass ops.\n"
        f"\n"
        f"IF THE GOAL IS FINE AS-IS: emit zero operations and\n"
        f"status='done' with a one-sentence justification. A broad goal\n"
        f"with few semantic clusters is better left whole than forced\n"
        f"into artificial children."
    )
    return user_content, target_task_ids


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
        elif isinstance(op, AssignTaskOp):
            resolved.append(
                AssignTaskOp(
                    op="assign_task",
                    task_id=op.task_id,
                    goal_id=resolve(op.goal_id),
                )
            )
        else:
            resolved.append(op)
    return resolved


# =====================================================================
# Operation dispatchers
# =====================================================================

def _apply_design_cycle(
    db: MiniDatabase,
    action: MigrationAction,
    dry_run: bool,
    virtual_goals: Optional[list[dict]] = None,
) -> dict:
    """Apply a design-pass MigrationAction. Goals + edges only.

    If virtual_goals is provided (dry-run mode), created goals are
    appended to it instead of the DB so subsequent cycles see them.
    """
    stats = {"goals": 0, "edges": 0, "rejected": 0}
    new_goal_ids: list[str] = []

    goal_ops = [o for o in action.operations if isinstance(o, CreateGoalOp)]
    other_ops = [o for o in action.operations if not isinstance(o, CreateGoalOp)]

    if len(goal_ops) > DESIGN_MAX_NEW_GOALS:
        print(f"⚠️  Trimming {len(goal_ops) - DESIGN_MAX_NEW_GOALS} create_goal ops (cap: {DESIGN_MAX_NEW_GOALS})")
        stats["rejected"] += len(goal_ops) - DESIGN_MAX_NEW_GOALS
        goal_ops = goal_ops[:DESIGN_MAX_NEW_GOALS]

    for op in goal_ops:
        goal_id = make_id("goal")
        if dry_run:
            print(f"  [dry-run] create_goal({goal_id}, p={op.goal_priority}): {op.goal_description}")
            new_goal_ids.append(goal_id)
            stats["goals"] += 1
            if virtual_goals is not None:
                virtual_goals.append({
                    "id": goal_id,
                    "description": op.goal_description,
                    "priority": op.goal_priority,
                    "status": "active",
                })
            continue
        try:
            db.create_goal(goal_id, op.goal_description, priority=op.goal_priority)
            new_goal_ids.append(goal_id)
            stats["goals"] += 1
        except Exception as e:
            print(f"⚠️  create_goal failed: {e}")
            stats["rejected"] += 1

    try:
        resolved = _resolve_new_goal_refs(other_ops, new_goal_ids)
    except ValueError as e:
        print(f"⚠️  NEW_GOAL_N resolution failed: {e}")
        stats["rejected"] += len(other_ops)
        return stats

    edge_ops = [o for o in resolved if isinstance(o, AddGoalEdgeOp)]
    bad_ops = [o for o in resolved if not isinstance(o, AddGoalEdgeOp)]

    for op in bad_ops:
        print(f"⚠️  Design pass rejects op type: {op.op} (assignments happen in assign pass)")
        stats["rejected"] += 1

    if len(edge_ops) > DESIGN_MAX_NEW_EDGES:
        print(f"⚠️  Trimming {len(edge_ops) - DESIGN_MAX_NEW_EDGES} edge ops (cap: {DESIGN_MAX_NEW_EDGES})")
        stats["rejected"] += len(edge_ops) - DESIGN_MAX_NEW_EDGES
        edge_ops = edge_ops[:DESIGN_MAX_NEW_EDGES]

    for op in edge_ops:
        if dry_run:
            print(f"  [dry-run] add_goal_edge({op.from_goal} --{op.relation}--> {op.to_goal})")
            stats["edges"] += 1
            continue
        try:
            db.add_goal_edge(op.from_goal, op.to_goal, op.relation)
            stats["edges"] += 1
        except Exception as e:
            print(f"⚠️  add_goal_edge failed ({op.from_goal} -> {op.to_goal}): {e}")
            stats["rejected"] += 1

    return stats


def _apply_assign_cycle(
    db: MiniDatabase,
    action: MigrationAction,
    dry_run: bool,
    expected_slice_ids: list[str],
) -> dict:
    """Apply an assign-pass MigrationAction. Only assign_task ops are valid."""
    stats = {"assigned": 0, "rejected": 0}
    assign_ops = [o for o in action.operations if isinstance(o, AssignTaskOp)]
    other_ops = [o for o in action.operations if not isinstance(o, AssignTaskOp)]

    for op in other_ops:
        print(f"⚠️  Assign pass rejects op type: {op.op}")
        stats["rejected"] += 1

    if len(assign_ops) > ASSIGN_CHUNK_SIZE:
        print(f"⚠️  Trimming {len(assign_ops) - ASSIGN_CHUNK_SIZE} assign_task ops (cap: {ASSIGN_CHUNK_SIZE})")
        stats["rejected"] += len(assign_ops) - ASSIGN_CHUNK_SIZE
        assign_ops = assign_ops[:ASSIGN_CHUNK_SIZE]

    expected_set = set(expected_slice_ids)
    for op in assign_ops:
        if op.goal_id == MIGRATION_DEFAULT_GOAL_ID:
            print(f"⚠️  Refusing assign_task({op.task_id} -> sentinel)")
            stats["rejected"] += 1
            continue
        if expected_set and op.task_id not in expected_set:
            print(f"⚠️  assign_task({op.task_id}) — not in this slice; applying anyway")
        if dry_run:
            print(f"  [dry-run] assign_task({op.task_id} -> {op.goal_id})")
            stats["assigned"] += 1
            continue
        try:
            db.update_task_goal(op.task_id, op.goal_id)
            stats["assigned"] += 1
        except Exception as e:
            print(f"⚠️  assign_task failed ({op.task_id} -> {op.goal_id}): {e}")
            stats["rejected"] += 1

    placed = sum(1 for op in assign_ops if op.task_id in expected_set)
    skipped = max(0, len(expected_slice_ids) - placed)
    if skipped:
        print(f"  ℹ️  {skipped}/{len(expected_slice_ids)} slice tasks left for a later cycle")

    return stats


def _apply_review_cycle(
    db: MiniDatabase, action: MigrationAction, dry_run: bool
) -> dict:
    """Apply a review-pass MigrationAction.

    Valid ops: merge_goals, delete_goal, update_goal_description, add_goal_edge.
    Anything else is rejected.
    """
    stats = {"merged": 0, "deleted": 0, "updated": 0, "edges": 0, "rejected": 0}
    ops = action.operations
    if len(ops) > REVIEW_MAX_OPS:
        print(f"⚠️  Trimming {len(ops) - REVIEW_MAX_OPS} ops (cap: {REVIEW_MAX_OPS})")
        stats["rejected"] += len(ops) - REVIEW_MAX_OPS
        ops = ops[:REVIEW_MAX_OPS]

    for op in ops:
        if isinstance(op, MergeGoalsOp):
            if dry_run:
                print(f"  [dry-run] merge_goals({op.from_goal} -> {op.to_goal}): {op.reason}")
                stats["merged"] += 1
                continue
            try:
                db.bulk_reassign_tasks(op.from_goal, op.to_goal)
                with db._get_connection() as conn:
                    conn.execute(
                        "UPDATE goal_edges SET from_goal = ? "
                        "WHERE from_goal = ? AND to_goal != ?",
                        (op.to_goal, op.from_goal, op.to_goal),
                    )
                    conn.execute(
                        "UPDATE OR IGNORE goal_edges SET to_goal = ? "
                        "WHERE to_goal = ? AND from_goal != ?",
                        (op.to_goal, op.from_goal, op.to_goal),
                    )
                    conn.commit()
                db.delete_goal(op.from_goal, force=False)
                stats["merged"] += 1
            except Exception as e:
                print(f"⚠️  merge_goals failed ({op.from_goal} -> {op.to_goal}): {e}")
                stats["rejected"] += 1
        elif isinstance(op, DeleteGoalOp):
            if dry_run:
                print(f"  [dry-run] delete_goal({op.goal_id}): {op.reason}")
                stats["deleted"] += 1
                continue
            try:
                db.delete_goal(op.goal_id, force=False)
                stats["deleted"] += 1
            except Exception as e:
                print(f"⚠️  delete_goal failed ({op.goal_id}): {e}")
                stats["rejected"] += 1
        elif isinstance(op, UpdateGoalDescriptionOp):
            if dry_run:
                print(f"  [dry-run] update_goal_description({op.goal_id}): {op.new_description[:60]}")
                stats["updated"] += 1
                continue
            try:
                db.update_goal_description(op.goal_id, op.new_description)
                stats["updated"] += 1
            except Exception as e:
                print(f"⚠️  update_goal_description failed ({op.goal_id}): {e}")
                stats["rejected"] += 1
        elif isinstance(op, AddGoalEdgeOp):
            if dry_run:
                print(f"  [dry-run] add_goal_edge({op.from_goal} --{op.relation}--> {op.to_goal})")
                stats["edges"] += 1
                continue
            try:
                db.add_goal_edge(op.from_goal, op.to_goal, op.relation)
                stats["edges"] += 1
            except Exception as e:
                print(f"⚠️  add_goal_edge failed ({op.from_goal} -> {op.to_goal}): {e}")
                stats["rejected"] += 1
        else:
            print(f"⚠️  Review pass rejects op type: {op.op}")
            stats["rejected"] += 1

    return stats


def _apply_refine_cycle(
    db: MiniDatabase,
    action: MigrationAction,
    target_id: str,
    dry_run: bool,
    target_task_ids: list[str],
) -> dict:
    """Apply a refine-pass MigrationAction for one target goal.

    Accepts: create_goal (auto-edged contributes_to target), assign_task
    (target's tasks only), add_goal_edge (cross-cutting related/requires).
    Rejects everything else.
    """
    stats = {"children": 0, "assigned": 0, "edges": 0, "rejected": 0}
    new_goal_ids: list[str] = []

    goal_ops = [o for o in action.operations if isinstance(o, CreateGoalOp)]
    other_ops = [o for o in action.operations if not isinstance(o, CreateGoalOp)]

    if len(goal_ops) > REFINE_MAX_CHILDREN:
        print(f"⚠️  Trimming {len(goal_ops) - REFINE_MAX_CHILDREN} create_goal "
              f"ops (cap: {REFINE_MAX_CHILDREN})")
        stats["rejected"] += len(goal_ops) - REFINE_MAX_CHILDREN
        goal_ops = goal_ops[:REFINE_MAX_CHILDREN]

    # Create children + auto-edge each to target.
    for op in goal_ops:
        goal_id = make_id("goal")
        if dry_run:
            print(f"  [dry-run] create_goal({goal_id}, p={op.goal_priority}): {op.goal_description}")
            print(f"  [dry-run] auto-edge: {goal_id} --contributes_to--> {target_id}")
            new_goal_ids.append(goal_id)
            stats["children"] += 1
            continue
        try:
            db.create_goal(goal_id, op.goal_description, priority=op.goal_priority)
            new_goal_ids.append(goal_id)
            stats["children"] += 1
            try:
                db.add_goal_edge(goal_id, target_id, "contributes_to")
                stats["edges"] += 1
            except Exception as e:
                print(f"⚠️  auto-edge failed ({goal_id} -> {target_id}): {e}")
                stats["rejected"] += 1
        except Exception as e:
            print(f"⚠️  create_goal failed: {e}")
            stats["rejected"] += 1

    try:
        resolved = _resolve_new_goal_refs(other_ops, new_goal_ids)
    except ValueError as e:
        print(f"⚠️  NEW_GOAL_N resolution failed: {e}")
        stats["rejected"] += len(other_ops)
        return stats

    # Cross-cutting edges.
    edge_ops = [o for o in resolved if isinstance(o, AddGoalEdgeOp)]
    if len(edge_ops) > REFINE_MAX_CROSS_EDGES:
        print(f"⚠️  Trimming {len(edge_ops) - REFINE_MAX_CROSS_EDGES} edge ops")
        stats["rejected"] += len(edge_ops) - REFINE_MAX_CROSS_EDGES
        edge_ops = edge_ops[:REFINE_MAX_CROSS_EDGES]

    for op in edge_ops:
        # Don't re-emit contributes_to edges to target (auto-added).
        if op.to_goal == target_id and op.relation == "contributes_to" \
                and op.from_goal in new_goal_ids:
            continue
        if dry_run:
            print(f"  [dry-run] add_goal_edge({op.from_goal} --{op.relation}--> {op.to_goal})")
            stats["edges"] += 1
            continue
        try:
            db.add_goal_edge(op.from_goal, op.to_goal, op.relation)
            stats["edges"] += 1
        except Exception as e:
            print(f"⚠️  add_goal_edge failed ({op.from_goal} -> {op.to_goal}): {e}")
            stats["rejected"] += 1

    # Assignments — only for target's tasks, only to new children.
    expected_set = set(target_task_ids)
    new_goal_set = set(new_goal_ids)
    assign_ops = [o for o in resolved if isinstance(o, AssignTaskOp)]

    for op in assign_ops:
        if op.task_id not in expected_set:
            print(f"⚠️  assign_task({op.task_id}) — task not on target {target_id}; rejecting")
            stats["rejected"] += 1
            continue
        if op.goal_id == MIGRATION_DEFAULT_GOAL_ID:
            print(f"⚠️  Refusing assign_task({op.task_id} -> sentinel)")
            stats["rejected"] += 1
            continue
        if op.goal_id == target_id:
            # Leaving it on the target is fine but emitting the op is a no-op
            continue
        if op.goal_id not in new_goal_set:
            print(f"⚠️  assign_task({op.task_id}) -> {op.goal_id}: goal was not "
                  f"created this cycle; refine pass only reassigns within target subtree")
            stats["rejected"] += 1
            continue
        if dry_run:
            print(f"  [dry-run] assign_task({op.task_id} -> {op.goal_id})")
            stats["assigned"] += 1
            continue
        try:
            db.update_task_goal(op.task_id, op.goal_id)
            stats["assigned"] += 1
        except Exception as e:
            print(f"⚠️  assign_task failed ({op.task_id} -> {op.goal_id}): {e}")
            stats["rejected"] += 1

    # Anything else: reject.
    for op in resolved:
        if not isinstance(op, (AddGoalEdgeOp, AssignTaskOp)):
            print(f"⚠️  Refine pass rejects op type: {op.op}")
            stats["rejected"] += 1

    return stats


# =====================================================================
# Pass loops
# =====================================================================

def run_design_pass(
    db: MiniDatabase,
    loader: PromptLoader,
    dry_run: bool,
    client: Optional[OpenAI] = None,
) -> str:
    """Design pass: rotating slices of sentinel tasks, agent outputs
    goals + edges only. No assignments in this pass."""
    sentinel_count = _count_sentinel_tasks(db)
    cap = _design_cycle_count(sentinel_count)
    print(f"  Design pass cap sized to corpus ({sentinel_count} sentinel): {cap} cycles")

    agent = AgentRunner(
        role="goal_migration_design", prompt_loader=loader, client=client,
        extra_body=MIGRATION_EXTRA_BODY,
        stream=True,
    )
    prev_reasoning = ""
    virtual_goals: list[dict] = [] if dry_run else []  # dry-run-only accumulator

    for cycle in range(1, cap + 1):
        print(f"\n=== Design / cycle {cycle}/{cap} ===")
        user_content = _build_design_user_content(
            db, prev_reasoning, cycle,
            virtual_goals=virtual_goals if dry_run else None,
        )
        parsed, raw = agent.run_single_turn(user_content, MigrationAction)
        if parsed is None:
            print(f"⚠️  Cycle {cycle}: parse failed. Raw head: {raw[:200]}")
            continue

        print(f"  reasoning: {parsed.reasoning[:300]}")
        stats = _apply_design_cycle(
            db, parsed, dry_run,
            virtual_goals=virtual_goals if dry_run else None,
        )
        print(f"  applied: goals={stats['goals']} edges={stats['edges']} "
              f"rejected={stats['rejected']}")
        prev_reasoning = parsed.reasoning[-REASONING_TAIL:]

        if parsed.status == "done":
            print(f"✅ Design pass done (cycle {cycle}): {parsed.status_note or ''}")
            return "done"

    print(f"  Design pass hit cycle cap ({cap}).")
    return "cap_hit"


def run_assign_pass(
    db: MiniDatabase,
    loader: PromptLoader,
    dry_run: bool,
    client: Optional[OpenAI] = None,
) -> str:
    """Assign pass: rotating slices of sentinel tasks, agent assigns
    each to an existing real goal. No goal creation in this pass."""
    sentinel_count = _count_sentinel_tasks(db)
    cap = _assign_cycle_count(sentinel_count)
    print(f"  Assign pass cap sized to corpus ({sentinel_count} sentinel): {cap} cycles")

    agent = AgentRunner(
        role="goal_migration_assign", prompt_loader=loader, client=client,
        extra_body=MIGRATION_EXTRA_BODY,
        stream=True,
    )
    prev_reasoning = ""

    for cycle in range(1, cap + 1):
        remaining = _count_sentinel_tasks(db)
        if remaining == 0:
            print(f"✅ Sentinel is empty (cycle {cycle}). Assign pass complete.")
            return "done"
        print(f"\n=== Assign / cycle {cycle}/{cap} (sentinel remaining: {remaining}) ===")
        user_content, slice_ids = _build_assign_user_content(db, prev_reasoning, cycle)
        parsed, raw = agent.run_single_turn(user_content, MigrationAction)
        if parsed is None:
            print(f"⚠️  Cycle {cycle}: parse failed. Raw head: {raw[:200]}")
            continue

        print(f"  reasoning: {parsed.reasoning[:300]}")
        stats = _apply_assign_cycle(db, parsed, dry_run, slice_ids)
        print(f"  applied: assigned={stats['assigned']} rejected={stats['rejected']}")
        prev_reasoning = parsed.reasoning[-REASONING_TAIL:]

        if parsed.status == "done":
            print(f"✅ Assign pass done (cycle {cycle}): {parsed.status_note or ''}")
            return "done"

    print(f"  Assign pass hit cycle cap ({cap}).")
    return "cap_hit"


def run_review_pass(
    db: MiniDatabase,
    loader: PromptLoader,
    dry_run: bool,
    client: Optional[OpenAI] = None,
) -> str:
    """Run the review pass: agent sees the DAG (no tasks), proposes
    refactors. Up to REVIEW_CYCLE_CAP cycles."""
    agent = AgentRunner(
        role="goal_migration_review", prompt_loader=loader, client=client,
        extra_body=MIGRATION_EXTRA_BODY,
        stream=True,
    )
    prev_reasoning = ""

    for cycle in range(1, REVIEW_CYCLE_CAP + 1):
        print(f"\n=== Review / cycle {cycle}/{REVIEW_CYCLE_CAP} ===")
        user_content = _build_review_user_content(db, prev_reasoning, cycle)
        parsed, raw = agent.run_single_turn(user_content, MigrationAction)
        if parsed is None:
            print(f"⚠️  Cycle {cycle}: parse failed. Raw head: {raw[:200]}")
            continue

        print(f"  reasoning: {parsed.reasoning[:300]}")
        stats = _apply_review_cycle(db, parsed, dry_run)
        print(f"  applied: merged={stats['merged']} deleted={stats['deleted']} "
              f"updated={stats['updated']} edges={stats['edges']} "
              f"rejected={stats['rejected']}")
        prev_reasoning = parsed.reasoning[-REASONING_TAIL:]

        if parsed.status == "done":
            print(f"✅ Review pass done (cycle {cycle}): {parsed.status_note or ''}")
            return "done"

    print(f"  Review pass hit cycle cap ({REVIEW_CYCLE_CAP}).")
    return "cap_hit"


def run_refine_pass(
    db: MiniDatabase,
    loader: PromptLoader,
    dry_run: bool,
    client: Optional[OpenAI] = None,
) -> str:
    """Refine pass: decompose each real goal into child goals.
    Iterates priority-desc. Skips goals with fewer than REFINE_MIN_TASKS.
    Children created this cycle are auto-edged contributes_to the target."""
    goals = _list_goals_with_counts(db)
    # Priority desc, id asc as tiebreak. Exclude the sentinel.
    goals = [g for g in goals if g["id"] != MIGRATION_DEFAULT_GOAL_ID]
    goals.sort(key=lambda g: (-g["priority"], g["id"]))

    refineable = [g for g in goals if g["task_count"] >= REFINE_MIN_TASKS]
    skipped = [g for g in goals if g["task_count"] < REFINE_MIN_TASKS]

    print(f"  Refine plan: {len(refineable)} goals to refine, "
          f"{len(skipped)} skipped (< {REFINE_MIN_TASKS} tasks)")
    for g in skipped:
        print(f"    skip: {g['id']} [p={g['priority']} tasks={g['task_count']}]")

    agent = AgentRunner(
        role="goal_migration_refine", prompt_loader=loader, client=client,
        extra_body=MIGRATION_EXTRA_BODY,
        stream=True,
    )

    prev_reasoning = ""
    totals = {"children": 0, "assigned": 0, "edges": 0, "rejected": 0}

    for i, target in enumerate(refineable, start=1):
        print(f"\n=== Refine / goal {i}/{len(refineable)}: {target['id']} ===")
        user_content, target_task_ids = _build_refine_user_content(
            db, target, prev_reasoning
        )
        parsed, raw = agent.run_single_turn(user_content, MigrationAction)
        if parsed is None:
            print(f"⚠️  Refine {target['id']}: parse failed. Raw head: {raw[:200]}")
            continue

        print(f"  reasoning: {parsed.reasoning[:300]}")
        stats = _apply_refine_cycle(
            db, parsed, target["id"], dry_run, target_task_ids
        )
        print(f"  applied: children={stats['children']} "
              f"assigned={stats['assigned']} edges={stats['edges']} "
              f"rejected={stats['rejected']}")
        for k in totals:
            totals[k] += stats[k]
        prev_reasoning = parsed.reasoning[-REASONING_TAIL:]

    print(f"\n  Refine pass totals: children={totals['children']} "
          f"assigned={totals['assigned']} edges={totals['edges']} "
          f"rejected={totals['rejected']}")
    return "done"


def main():
    parser = argparse.ArgumentParser(
        description="Goal DAG migration runner (design → assign → review)"
    )
    parser.add_argument(
        "--pass", dest="which_pass",
        choices=["design", "assign", "refine", "review", "all"],
        default="all",
        help="Which pass to run. Default: all four in order "
             "(design → assign → refine → review).",
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Print operations without applying to DB.")
    args = parser.parse_args()

    print("🚀 Goal DAG migration starting...")
    print(f"  DB:      {DB_PATH}")
    print(f"  Prompts: {PROMPTS_DIR}")
    print(f"  Dry run: {args.dry_run}")
    print(f"  Pass:    {args.which_pass}")

    db = MiniDatabase(DB_PATH)
    loader = PromptLoader(PROMPTS_DIR)
    client = _build_migration_client()
    print(f"  API timeout: {MIGRATION_API_TIMEOUT:.0f}s")

    start_sentinel = _count_sentinel_tasks(db)
    start_goals = len(_list_real_goals(db))
    print(f"  Starting state: {start_goals} real goals, {start_sentinel} sentinel tasks")

    if args.which_pass in ("design", "all"):
        run_design_pass(db, loader, args.dry_run, client=client)

    if args.which_pass in ("assign", "all"):
        run_assign_pass(db, loader, args.dry_run, client=client)

    if args.which_pass in ("refine", "all"):
        run_refine_pass(db, loader, args.dry_run, client=client)

    if args.which_pass in ("review", "all"):
        run_review_pass(db, loader, args.dry_run, client=client)

    end_sentinel = _count_sentinel_tasks(db)
    end_goals = len(_list_real_goals(db))
    print(f"\n📦 Migration complete.")
    print(f"   Sentinel tasks: {start_sentinel} → {end_sentinel}")
    print(f"   Real goals:     {start_goals} → {end_goals}")


if __name__ == "__main__":
    main()
