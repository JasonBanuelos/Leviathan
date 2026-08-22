# Failure Logging Infrastructure Audit Report

## 1. Executive Summary

This audit examines the failure logging infrastructure ("traps") across the codebase. The traps table exists in the database schema, and partial trap_query tooling has been staged, but the infrastructure is incomplete and non-functional. No automated failure capture is implemented, staged changes have not been promoted to live, and critical components including trap_write, context rendering, and integration hooks are entirely absent. The system cannot currently record, query, or learn from task failures.

## 2. Scope and Methodology

**Scope:**
- Database layer (db.py)
- Tool layer (agents.py)
- Cognitive runtime (run_cognitive.py)
- Prompts (brainstormer.yaml)
- Context rendering (context.py)
- Integration / automated failure capture

**Methodology:**
- Code review of live and staged files
- Schema inspection
- Gap analysis against goal specifications (goal_46e0f96a, goal_11bdd6e5)
- Line-number-level tracing of existing and missing code paths

## 3. Detailed Findings

### 3.1 Database Layer (db.py)

**What exists:**
- `traps` table exists in schema: `(id INTEGER PRIMARY KEY, content TEXT, created_at REAL)`
- `get_traps(conn)`, `write_trap(conn, content)`, `append_trap(conn, text)` exist as module-level functions (lines ~1320-1380)
- `trap_query` method exists on `DBConnection` class (line 1344)
- `TRAPS_CHAR_CAP = 8000` constant exists

**What's missing/broken:**
- `write_trap` and `append_trap` are **NOT** methods on `DBConnection` class — they are standalone functions that take a raw `sqlite3.Connection`
- No `trap_write` method on `DBConnection` for the tool layer to call
- The `DBConnection` class does not expose a clean API for writing traps
- No automated failure capture: task failures are **NOT** being written to the traps table

### 3.2 Tool Layer (agents.py — STAGED at .staged/agents.py)

**What exists:**
- `trap_query` is in the brainstormer tools list (line 202)
- `trap_query` fields in `BrainstormerAction`: `trap_query_str`, `trap_query_limit` (lines 334-340)
- `trap_query` routing in tool execution (lines 1178-1184)

**What's missing:**
- `trap_write` is **NOT** in the brainstormer tools list
- No `trap_write` fields in `BrainstormerAction`
- No `trap_write` routing in the tool execution logic
- The staged `agents.py` is **NOT** promoted to live (still in `.staged/`)

### 3.3 Cognitive Runtime (run_cognitive.py — STAGED at .staged/run_cognitive.py)

**What exists:**
- `trap_query` is in the tools dictionary passed to agents (line 485)

**What's missing:**
- `trap_write` is **NOT** in the tools dictionary
- The staged `run_cognitive.py` is **NOT** promoted to live

### 3.4 Prompts (brainstormer.yaml — STAGED at .staged/brainstormer.yaml)

**What exists:**
- `trap_query` is listed in the tools section (line 1136)

**What's missing:**
- `trap_write` is **NOT** listed in the tools section
- No documentation of `trap_write` in the prompt
- The staged `brainstormer.yaml` is **NOT** promoted to live

### 3.5 Context Rendering (context.py)

**What exists:**
- **NO** 'Known traps' section exists in `context.py`
- No rendering of traps in the context manifest

**What's missing:**
- The 'Known traps' context section (specified in `goal_46e0f96a`) is completely absent
- No code to fetch and render traps from the database into the context
- The context manifest does not include a traps section

### 3.6 Integration / Automated Capture

**What's missing:**
- No hook to automatically write task failures to traps
- No integration between task failure detection and trap storage
- The failure-memory sense (`goal_11bdd6e5`) is not implemented — failures are not captured with full context (task goal, worker prompt, error/verdict, root cause, recovery action)
- No queryable failure patterns — the `trap_query` exists but there's nothing to query

## 4. Gap Analysis Matrix

| Component | Exists | Staged Only | Missing | Impact |
|-----------|--------|-------------|---------|--------|
| DB schema (traps table) | Yes | — | — | Low |
| DBConnection.trap_query | Yes | — | — | Low |
| DBConnection.trap_write | — | — | Yes | **Critical** |
| Tool: trap_query | Yes | Yes | — | Low |
| Tool: trap_write | — | — | Yes | **Critical** |
| Runtime tools dict (trap_query) | Yes | Yes | — | Low |
| Runtime tools dict (trap_write) | — | — | Yes | **Critical** |
| Prompt: trap_query docs | Yes | Yes | — | Low |
| Prompt: trap_write docs | — | — | Yes | **High** |
| Context: Known traps section | — | — | Yes | **High** |
| Automated failure capture | — | — | Yes | **Critical** |
| Failure-memory sense (goal_11bdd6e5) | — | — | Yes | **Critical** |

## 5. Recommendations (Prioritized)

### P0 — Critical
1. **Implement `trap_write` on DBConnection** — Convert `write_trap` / `append_trap` from standalone functions to a proper `DBConnection.trap_write` method.
2. **Add `trap_write` to the tool layer** — Include it in the brainstormer tools list, add fields to `BrainstormerAction`, and add routing logic in agents.py.
3. **Add `trap_write` to the runtime** — Include it in the tools dictionary passed to agents in run_cognitive.py.
4. **Document `trap_write` in prompts** — Add it to the tools section of brainstormer.yaml with usage instructions.
5. **Promote all staged files** — Move `.staged/agents.py`, `.staged/run_cognitive.py`, and `.staged/brainstormer.yaml` to live after validation.

### P1 — High
6. **Implement 'Known traps' context section** — Add trap fetching and rendering logic to context.py so failures are visible to the cognitive loop.
7. **Implement automated failure capture** — Add a hook that writes structured failure records (goal, prompt, error/verdict, root cause, recovery action) to the traps table on task failure.
8. **Implement failure-memory sense (goal_11bdd6e5)** — Ensure captured failures include full diagnostic context and are queryable by pattern.

### P2 — Medium
9. **Add tests** — Verify trap_write, trap_query, context rendering, and automated capture end-to-end.
10. **Monitor traps table growth** — Enforce `TRAPS_CHAR_CAP` and add pruning/aggregation logic if needed.

## 6. Appendix: File Locations and Line Numbers

| File | Path | Relevant Lines | Status |
|------|------|----------------|--------|
| Database layer | `db.py` | ~1320-1380 (standalone trap functions), 1344 (`trap_query` method) | Live |
| Tool layer (staged) | `.staged/agents.py` | 202 (tools list), 334-340 (`BrainstormerAction` fields), 1178-1184 (tool routing) | Staged |
| Cognitive runtime (staged) | `.staged/run_cognitive.py` | 485 (tools dict) | Staged |
| Prompts (staged) | `.staged/brainstormer.yaml` | 1136 (tools section) | Staged |
| Context rendering | `context.py` | N/A — no traps code exists | Live |
| Failure capture hooks | N/A | N/A — no code exists | Missing |

---

*Report generated: Failure Logging Infrastructure Audit*
