"""Tests for consolidation goal_id tagging (OPEN_ITEMS #4, plumbing half).

Live evidence (diagnose_retrieval.py against the job-627421 DB, 2026-07-16):
894 active memories, only 51 (5.7%) carry a goal_id — and all 51 come from
scratchpad distillation. The 830 `consolidation`-sourced entries were all
NULL-tagged, because `_store_entries` never passed goal_id to
create_memory_entry. That is the corpus-wide reason context.py's tiered
retrieval fell to global_fallback: with the corpus almost entirely
NULL-tagged, a goal's lineage pool is near-empty.

The fix stamps a batch's goal_id onto its extracted entries, but ONLY when
the batch is unambiguously single-goal AND carries no Jason messages — the
consolidation LLM extracts each entry from the merged batch text, so a
cross-goal batch has no honest per-entry attribution, and a fact from a
Jason message (not goal-scoped) stamped with the batch's project would
rank tier-2 (below untagged) for every other goal. Mis-tagging is worse
than not tagging; both shapes are left NULL rather than guessed.

Under test:
  1. get_unconsolidated_tasks carries goal_id into the batch
  2. single-goal batch → entries stamped with that goal_id
  3. cross-goal batch → entries left NULL (no fabricated attribution)
  4. messages-only / untagged-task batch → entries left NULL
  5. single-goal batch with a NULL-goal task mixed in → still stamps
  6. Jason message in the batch → blocks the stamp; a system-sender
     chronicle message does NOT block it

Run: python3 test_consolidation_goal_tagging.py
"""
import os
import tempfile

from db import MiniDatabase
from consolidation import ConsolidationEngine

_passed = 0
_failed = 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ✅ {name}")
    else:
        _failed += 1
        print(f"  ❌ {name}")


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return MiniDatabase(path), path


def _exec(db, sql, params=()):
    with db._get_connection() as conn:
        conn.execute(sql, params)
        conn.commit()


def _insert_goal(db, gid):
    _exec(db, "INSERT INTO goals (id, description, status) VALUES (?, ?, 'active')",
          (gid, f"desc {gid}"))


def _insert_task(db, tid, goal_id, updated_at="2026-07-14 12:00:00"):
    _exec(db,
          "INSERT INTO tasks (id, goal, goal_id, status, created_at, updated_at)"
          " VALUES (?, ?, ?, 'done', ?, ?)",
          (tid, f"task {tid}", goal_id, updated_at, updated_at))


def _entry(n):
    # Kept under the 10-significant-word dedup threshold so each entry
    # stores as its own row (we read goal_id back per row); dedup behaviour
    # is not what this test exercises.
    return {"content": f"Observation {n} recorded.", "category": "fact",
            "tags": f"tag{n}"}


def _goal_ids_of(db, mem_ids):
    return [db.get_memory_entry(m)["goal_id"] for m in mem_ids]


def _store_and_collect(db, entries, batch):
    """Call _store_entries and return the goal_id of each stored memory."""
    before = _all_mem_ids(db)
    ConsolidationEngine(db, None, None)._store_entries(entries, batch)
    after = _all_mem_ids(db)
    new_ids = [m for m in after if m not in before]
    return _goal_ids_of(db, new_ids)


def _all_mem_ids(db):
    with db._get_connection() as conn:
        return [r["id"] for r in conn.execute(
            "SELECT id FROM memory_entries").fetchall()]


# ---------------------------------------------------------------------------
print("\n[1] get_unconsolidated_tasks carries goal_id")
db, path = make_db()
_insert_goal(db, "goal_aaa11111")
_insert_task(db, "task_t1", "goal_aaa11111")
tasks = db.get_unconsolidated_tasks(limit=5)
check("goal_id key present on returned task", tasks and "goal_id" in tasks[0])
check("goal_id value carried through",
      tasks and tasks[0]["goal_id"] == "goal_aaa11111")
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[2] Single-goal batch → entries tagged")
db, path = make_db()
_insert_goal(db, "goal_single01")
batch = {
    "messages": [],
    "tasks": [
        {"id": "task_a", "goal_id": "goal_single01", "updated_at": "2026-07-14 10:00:00"},
        {"id": "task_b", "goal_id": "goal_single01", "updated_at": "2026-07-14 11:00:00"},
    ],
}
gids = _store_and_collect(db, [_entry(1), _entry(2)], batch)
check("both entries stored", len(gids) == 2)
check("every entry stamped with the batch goal",
      gids and all(g == "goal_single01" for g in gids))
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[3] Cross-goal batch → entries left NULL (not guessed)")
db, path = make_db()
_insert_goal(db, "goal_x1")
_insert_goal(db, "goal_x2")
batch = {
    "messages": [],
    "tasks": [
        {"id": "task_a", "goal_id": "goal_x1", "updated_at": "2026-07-14 10:00:00"},
        {"id": "task_b", "goal_id": "goal_x2", "updated_at": "2026-07-14 11:00:00"},
    ],
}
gids = _store_and_collect(db, [_entry(3), _entry(4)], batch)
check("entries stored", len(gids) == 2)
check("no fabricated attribution — all NULL",
      gids and all(g is None for g in gids))
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[4] Messages-only / untagged-task batch → NULL")
db, path = make_db()
# messages-only
gids = _store_and_collect(
    db, [_entry(5)],
    {"messages": [{"id": 1, "created_at": "2026-07-14 09:00:00"}], "tasks": []})
check("messages-only entry left NULL", gids == [None])
# task present but with NULL goal_id
gids = _store_and_collect(
    db, [_entry(6)],
    {"messages": [], "tasks": [{"id": "task_c", "goal_id": None,
                                "updated_at": "2026-07-14 09:00:00"}]})
check("untagged-task entry left NULL", gids == [None])
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[5] Regression: single-goal batch with a NULL-goal task mixed in")
db, path = make_db()
_insert_goal(db, "goal_mix01")
# one real goal + one goalless task: the distinct-non-null set is size 1,
# so this is still an honest single-goal stamp, not a cross-goal ambiguity.
batch = {
    "messages": [],
    "tasks": [
        {"id": "task_a", "goal_id": "goal_mix01", "updated_at": "2026-07-14 10:00:00"},
        {"id": "task_b", "goal_id": None, "updated_at": "2026-07-14 11:00:00"},
    ],
}
gids = _store_and_collect(db, [_entry(7)], batch)
check("one non-null goal in batch → stamped", gids == ["goal_mix01"])
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[6] Jason messages block the stamp; system chronicles don't")
db, path = make_db()
_insert_goal(db, "goal_chat01")
task = {"id": "task_a", "goal_id": "goal_chat01",
        "updated_at": "2026-07-14 10:00:00"}
# single-goal tasks + a Jason message → NULL (his words aren't goal-scoped)
batch = {"messages": [{"id": 1, "sender": "jason",
                       "content": "btw I prefer terse reports",
                       "created_at": "2026-07-14 10:30:00"}],
         "tasks": [task]}
gids = _store_and_collect(db, [_entry(8)], batch)
check("Jason message present → entry left NULL", gids == [None])
# same batch shape but the message is a system chronicle → stamp proceeds
batch = {"messages": [{"id": 2, "sender": "system",
                       "content": "[DONE_GATE] refused ...",
                       "created_at": "2026-07-14 10:30:00"}],
         "tasks": [task]}
gids = _store_and_collect(db, [_entry(9)], batch)
check("system chronicle only → still stamped", gids == ["goal_chat01"])
os.unlink(path)


# ---------------------------------------------------------------------------
print(f"\n{'='*50}")
print(f"PASSED: {_passed}  FAILED: {_failed}")
if _failed:
    raise SystemExit(1)
print("All consolidation goal-tagging tests passed.")
