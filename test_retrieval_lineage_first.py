"""Tests for lineage-first retrieval (OPEN_ITEMS #4b).

Live evidence (diagnose_retrieval.py, 2026-07-16): retrieval was
FTS-first / lineage-second — context._auto_retrieve_memories built its
candidate set from three weighted FTS sub-queries, then only re-ranked
the *matched* set by lineage tier. A goal's own memory surfaced only if
it shared vocabulary with the query, so roots with a non-empty tier-0
pool (6 and 3 in the diagnose) still logged 100% global_fallback: the
tagged memories never matched the search terms.

The fix adds a lineage-first leg — pull the goal-lineage pool directly
(by weight/recency, no term match) and merge it into the candidate set
before ranking — so a goal's own record is always a candidate.

Under test:
  1. db.get_active_memories_for_goals — weight/recency order, status +
     goal filtering, empty input
  2. a lineage memory whose content shares NO words with the query is
     still retrieved, and the path logs 'lineage' (the bug's exact shape)
  3. global fallback still works: a goal with an empty lineage pool but a
     term-matching NULL-tagged memory returns it as global_fallback
  4. no-lineage root (no goal_id) is unchanged

Run: python3 test_retrieval_lineage_first.py
"""
import contextlib
import io
import os
import tempfile

from db import MiniDatabase
from context import ContextBuilder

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


def _goal(db, gid):
    _exec(db, "INSERT INTO goals (id, description, status) VALUES (?, ?, 'active')",
          (gid, f"desc {gid}"))


def _mem(db, content, goal_id=None, weight=1.0):
    # short content → skip create_memory_entry's dedup path (tested elsewhere)
    return db.create_memory_entry(
        content=content, category="fact", tags="",
        goal_id=goal_id, weight=weight, check_duplicates=False,
    )["id"]


def _retrieve(cb, root_task, limit=5):
    """Call _auto_retrieve_memories, returning (chosen_ids, printed_path)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        chosen = cb._auto_retrieve_memories(root_task, None, limit=limit)
    out = buf.getvalue()
    path = None
    for line in out.splitlines():
        if "[RetrievalPath]" in line:
            path = line.split("path=", 1)[1].split()[0]
    return [e["id"] for e in chosen], path


# ---------------------------------------------------------------------------
print("\n[1] get_active_memories_for_goals — order + filtering")
db, path = make_db()
_goal(db, "goal_g1")
_goal(db, "goal_g2")
m_hi = _mem(db, "high weight g1.", goal_id="goal_g1", weight=3.0)
m_lo = _mem(db, "low weight g1.", goal_id="goal_g1", weight=0.5)
m_g2 = _mem(db, "belongs to g2.", goal_id="goal_g2", weight=2.0)
m_null = _mem(db, "no goal at all.", goal_id=None, weight=9.0)
m_sup = _mem(db, "superseded g1.", goal_id="goal_g1", weight=5.0)
_exec(db, "UPDATE memory_entries SET status='superseded' WHERE id=?", (m_sup,))

got = [m["id"] for m in db.get_active_memories_for_goals(["goal_g1"])]
check("returns only active g1 memories", set(got) == {m_hi, m_lo})
check("ordered by weight DESC", got == [m_hi, m_lo])
check("excludes other-goal + NULL + superseded",
      m_g2 not in got and m_null not in got and m_sup not in got)
check("empty goal list → empty", db.get_active_memories_for_goals([]) == [])
check("None-only goal list → empty",
      db.get_active_memories_for_goals([None]) == [])
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[2] Lineage memory with non-matching content is retrieved")
db, path = make_db()
cb = ContextBuilder(db)
_goal(db, "goal_lin")
# query vocabulary vs memory vocabulary are disjoint on purpose
m_lineage = _mem(db, "zulu yankee xray whiskey.", goal_id="goal_lin", weight=4.0)
root = {"goal": "alpha bravo charlie delta", "description": "",
        "reviewer_verdict": "", "goal_id": "goal_lin"}
ids, retr_path = _retrieve(cb, root)
check("the goal's own (non-matching) memory is retrieved", m_lineage in ids)
check("path logs 'lineage', not 'global_fallback'", retr_path == "lineage")
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[3] Global fallback still works (empty lineage pool, matching global)")
db, path = make_db()
cb = ContextBuilder(db)
_goal(db, "goal_empty")           # has no tagged memories
m_global = _mem(db, "alpha bravo signal here.", goal_id=None, weight=1.0)
root = {"goal": "alpha bravo", "description": "",
        "reviewer_verdict": "", "goal_id": "goal_empty"}
ids, retr_path = _retrieve(cb, root)
check("term-matching global memory still returned", m_global in ids)
check("path is global_fallback (lineage set, pool empty)",
      retr_path == "global_fallback")
os.unlink(path)


# ---------------------------------------------------------------------------
print("\n[4] No-lineage root (no goal_id) unchanged")
db, path = make_db()
cb = ContextBuilder(db)
m_any = _mem(db, "alpha bravo note.", goal_id=None, weight=1.0)
root = {"goal": "alpha bravo", "description": "", "reviewer_verdict": ""}
ids, retr_path = _retrieve(cb, root)
check("no goal_id → path is no_lineage", retr_path == "no_lineage")
os.unlink(path)


# ---------------------------------------------------------------------------
print(f"\n{'='*50}")
print(f"PASSED: {_passed}  FAILED: {_failed}")
if _failed:
    raise SystemExit(1)
print("All lineage-first retrieval tests passed.")
