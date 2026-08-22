# Traps Store Audit Report

## 1. Schema Audit

### Current State: NO traps table exists

The `db.py` schema initialization block (around lines 202–561) creates the following tables:

- `goals`
- `goal_drift_flags`
- `goal_edges`
- `scratchpads`
- `deliberations`
- `journal_entries`
- `outbound_drafts`
- `tasks`
- `messages`
- `system_heartbeats`
- `memory_entries`
- `consolidation_state`
- `agent_context_logs`
- `cycle_summary`
- `drift_flag_flux`
- `system_state`

There is **no `traps` table**, **no `traps_fts` FTS5 virtual table**, and **no traps-related triggers**.

### Existing FTS5 indexes (for reference)

```sql
CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
    goal, context_blob, result_summary, trajectory_log, reviewer_verdict,
    content=tasks, content_rowid=rowid
);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_entries_fts USING fts5(
    content, tags,
    content=memory_entries, content_rowid=rowid
);
```

### Spec-required schema (NOT IMPLEMENTED)

Per the traps store spec, the following should exist:

```sql
CREATE TABLE IF NOT EXISTS traps (
    id INTEGER PRIMARY KEY,
    goal_id TEXT REFERENCES goals(id) ON DELETE CASCADE,  -- nullable for global traps
    content TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE VIRTUAL TABLE IF NOT EXISTS traps_fts USING fts5(
    content, goal_id,
    content=traps, content_rowid=rowid
);

-- Triggers for FTS5 sync
CREATE TRIGGER IF NOT EXISTS traps_fts_insert
AFTER INSERT ON traps
BEGIN
    INSERT INTO traps_fts(rowid, content, goal_id)
    VALUES (new.id, new.content, new.goal_id);
END;

CREATE TRIGGER IF NOT EXISTS traps_fts_update
AFTER UPDATE ON traps
BEGIN
    INSERT INTO traps_fts(traps_fts, rowid, content, goal_id)
    VALUES ('delete', old.id, old.content, old.goal_id);
    INSERT INTO traps_fts(rowid, content, goal_id)
    VALUES (new.id, new.content, new.goal_id);
END;

CREATE TRIGGER IF NOT EXISTS traps_fts_delete
AFTER DELETE ON traps
BEGIN
    INSERT INTO traps_fts(traps_fts, rowid, content, goal_id)
    VALUES ('delete', old.id, old.content, old.goal_id);
END;
```

**Verdict:** The entire traps store schema is absent. The `db.py` `_ensure_schema` path (or equivalent initialization) must be extended to create the `traps` table, `traps_fts` virtual table, and the three FTS5 sync triggers.

---

## 2. Accessor Audit

### Current State: NO trap accessors exist

A grep of `db.py` for `trap` returns zero results. There are no Python methods for reading or writing trap records.

### Reference implementation: Scratchpad accessors

The scratchpad pattern in `db.py` (lines 3205–3290) provides the canonical reference:

```python
def get_scratchpad(self, goal_id: str) -> Optional[dict]:
    """Return the scratchpad for a goal, or None if it has none yet.

    Result keys: goal_id, content, created_at, updated_at.
    Empty content is a valid pad (returns dict with content='').
    """
    with self._get_connection() as conn:
        cursor = conn.execute(
            "SELECT * FROM scratchpads WHERE goal_id = ?", (goal_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

def write_scratchpad(self, goal_id: str, content: str) -> None:
    """Full rewrite of the scratchpad for a goal. Creates it if missing."""
    ...

def append_scratchpad(self, goal_id: str, text: str, separator: str = "\n") -> None:
    """Append text to the scratchpad. Creates the pad if missing."""
    ...

def clear_scratchpad(self, goal_id: str) -> None:
    """Empty the scratchpad without deleting the row."""
    ...
```

### Required trap accessors (NOT IMPLEMENTED)

The key difference from scratchpads: `goal_id` is **nullable** for traps (global store) vs **NOT NULL** for scratchpads (per-goal). The following accessors are needed in `db.py`:

```python
def get_trap(self, trap_id: int) -> Optional[dict]:
    """Return a single trap by id."""
    ...

def get_traps_for_goal(self, goal_id: Optional[str]) -> list[dict]:
    """Return traps scoped to a goal, or global traps if goal_id is None."""
    ...

def write_trap(self, content: str, goal_id: Optional[str] = None) -> int:
    """Insert a new trap. Returns the new trap id."""
    ...

def update_trap(self, trap_id: int, content: str) -> None:
    """Update an existing trap's content."""
    ...

def delete_trap(self, trap_id: int) -> None:
    """Delete a trap by id."""
    ...

def query_traps_fts(self, query: str, limit: int = 5) -> list[dict]:
    """Run FTS5 MATCH over traps_fts and return ranked matches."""
    ...
```

**Verdict:** All trap accessors are missing. They must be added to `db.py`, mirroring the scratchpad pattern but with nullable `goal_id` support.

---

## 3. Context Integration Audit

### Current State: NO "Known traps" section rendered

In `context.py` (around line 334), the scratchpad renders only when an active `goal_id` is present:

```python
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
```

There is **no equivalent block** for traps anywhere in `context.py`.

### Spec-required behavior (NOT IMPLEMENTED)

The spec calls for an **always-present** "Known traps" section, rendered on every cycle regardless of whether an active goal exists. The implementation should mirror the scratchpad block but:

1. Drop the `if goal_id:` gate entirely.
2. Query the global traps store (and optionally goal-scoped traps when `goal_id` is present).
3. Render under the heading "Known traps".

Example of the required pattern:

```python
# --- Known traps (always rendered, global + goal-scoped) ---
traps = self.db.get_traps_for_goal(goal_id)  # goal_id may be None
traps_text = self._format_traps(traps) if traps else "(no known traps)"
manifest.add_section("Known traps", traps_text, forgettable=False)
```

**Verdict:** The context manifest builder lacks any trap rendering. A new section must be added to `context.py`, placed near the scratchpad block, that queries and renders traps on every cycle.

---

## 4. Tool Integration Audit

### Current State: NO trap_write or trap_query tools exist

A grep of the entire Python codebase for `trap_write` or `trap_query` returns zero results in live source files.

### Reference implementation: Scratchpad tool registration

In `run_cognitive.py` (lines 1455–1504), scratchpad tools are registered as closures over the active `goal_id`:

```python
def _scratchpad_write(text: str) -> str:
    if not active_goal_id:
        return '{"error": "scratchpad_write requires an active goal_id"}'
    if len(text) > SCRATCHPAD_CHAR_CAP:
        return json.dumps({
            "error": "scratchpad cap exceeded",
            "chars": len(text),
            "cap": SCRATCHPAD_CHAR_CAP,
            "hint": "distill before writing; the pad is meant to hold "
                    "decisions and intent, not raw evidence",
        })
    try:
        db.write_scratchpad(active_goal_id, text)
    except Exception as e:
        return json.dumps({"error": f"{type(e).__name__}: {e}"})
    return json.dumps({"ok": True, "chars": len(text), "goal_id": active_goal_id})

def _scratchpad_append(text: str) -> str:
    if not active_goal_id:
        return '{"error": "scratchpad_append requires an active goal_id"}'
    ...

# Install only when an active goal is available
if active_goal_id:
    brainstormer.tools["scratchpad_write"] = _scratchpad_write
    brainstormer.tools["scratchpad_append"] = _scratchpad_append
```

The `agents.py` action Literal (lines 177–178) includes:

```python
"scratchpad_write",
"scratchpad_append",
```

And the dispatcher (lines 1270–1282) routes them:

```python
elif action == "scratchpad_write":
    text = parsed.scratchpad_text or ""
    print(f"      [Scratchpad write]: {len(text)} chars")
    if "scratchpad_write" in tools:
        return tools["scratchpad_write"](text)
    return '{"error": "No scratchpad_write tool available (no active goal?)"}'

elif action == "scratchpad_append":
    text = parsed.scratchpad_text or ""
    print(f"      [Scratchpad append]: {len(text)} chars")
    if "scratchpad_append" in tools:
        return tools["scratchpad_append"](text)
    return '{"error": "No scratchpad_append tool available (no active goal?)"}'
```

### Required trap tools (NOT IMPLEMENTED)

Per the spec, the following tools must be added:

1. **`trap_write(content)`** — Appends a new entry to the global traps store. Should be **always available** (not gated on `active_goal_id`).

2. **`trap_query(query, limit=5)`** — Runs FTS5 `MATCH` over `traps_fts` and returns ranked matches.

The registration pattern in `run_cognitive.py` should be:

```python
def _trap_write(content: str) -> str:
    try:
        trap_id = db.write_trap(content)
    except Exception as e:
        return json.dumps({"error": f"{type(e).__name__}: {e}"})
    return json.dumps({"ok": True, "trap_id": trap_id})

def _trap_query(query: str, limit: int = 5) -> str:
    try:
        results = db.query_traps_fts(query, limit=limit)
    except Exception as e:
        return json.dumps({"error": f"{type(e).__name__}: {e}"})
    return json.dumps({"ok": True, "results": results, "count": len(results)})

# Always install (no goal_id gate)
brainstormer.tools["trap_write"] = _trap_write
brainstormer.tools["trap_query"] = _trap_query
```

The `agents.py` action Literal must be extended:

```python
"trap_write",
"trap_query",
```

And the dispatcher must add routing branches:

```python
elif action == "trap_write":
    content = parsed.trap_content or ""
    if "trap_write" in tools:
        return tools["trap_write"](content)
    return '{"error": "No trap_write tool available"}'

elif action == "trap_query":
    query = parsed.query or ""
    limit = parsed.limit or 5
    if "trap_query" in tools:
        return tools["trap_query"](query, limit)
    return '{"error": "No trap_query tool available"}'
```

**Verdict:** Both `trap_write` and `trap_query` tools are entirely absent from `run_cognitive.py`, `agents.py`, and the tool router. They must be added following the scratchpad registration pattern.

---

## 5. Gap Summary

The following pieces are missing, listed in dependency order:

1. **Schema layer (`db.py`)**
   - `traps` table: `id INTEGER PRIMARY KEY`, `goal_id TEXT` (nullable, FK with `ON DELETE CASCADE`), `content TEXT NOT NULL`, `created_at`, `updated_at`.
   - `traps_fts` FTS5 virtual table with `contentless_rowid=1`.
   - Three FTS5 sync triggers: `traps_fts_insert`, `traps_fts_update`, `traps_fts_delete`.

2. **Accessor layer (`db.py`)**
   - `get_trap(trap_id) -> Optional[dict]`
   - `get_traps_for_goal(goal_id: Optional[str]) -> list[dict]`
   - `write_trap(content: str, goal_id: Optional[str] = None) -> int`
   - `update_trap(trap_id: int, content: str) -> None`
   - `delete_trap(trap_id: int) -> None`
   - `query_traps_fts(query: str, limit: int = 5) -> list[dict]`

3. **Context integration layer (`context.py`)**
   - Always-present "Known traps" section in the context manifest.
   - Must render regardless of active goal (no `goal_id` gate).
   - Should query global traps and optionally goal-scoped traps.

4. **Tool registration layer (`run_cognitive.py`)**
   - `_trap_write(content: str) -> str` closure, always installed.
   - `_trap_query(query: str, limit: int = 5) -> str` closure, always installed.

5. **Tool router layer (`agents.py`)**
   - Add `"trap_write"` and `"trap_query"` to the `action` Literal.
   - Add `trap_content` and `query`/`limit` fields to the action schema if needed.
   - Add dispatcher branches for `trap_write` and `trap_query`.

6. **Cleanup/teardown layer (`run_cognitive.py`)**
   - Add `brainstormer.tools.pop("trap_write", None)` and `brainstormer.tools.pop("trap_query", None)` in the cycle teardown path (mirroring scratchpad cleanup at lines 1825–1826).
