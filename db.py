"""
SQLite database for the cognitive pipeline — v2.3

The database is the shared nervous system of the multi-agent system.
All inter-agent communication flows through it.

Tables:
  tasks         — task tree (existing, extended with goal_id, retry, stuck tracking)
  messages      — conversation chronicle (existing, unchanged)
  tasks_fts     — full-text search on tasks (existing, unchanged)
  goals         — goal DAG nodes (new)
  goal_edges    — goal DAG edges with relation types (new)
  memory_entries    — semantic memory layer (new)
  memory_entries_fts — full-text search on memory entries (new)
  consolidation_state — cursor for incremental chronicle processing (new)

Removed:
  best_practices — migrated into memory_entries as category='pattern'
"""

import contextlib
import os
import sqlite3
import json
import time
import uuid
from datetime import datetime
from typing import Optional, List, Tuple
from zoneinfo import ZoneInfo


def make_id(prefix: str = "id") -> str:
    """Generate a short unique ID with a prefix."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


# Sentinel goal used by the Stage 1 migration as a temporary default for
# tasks that have not yet been assigned a real goal. Tasks with this goal_id
# are the queue for the goal-DAG construction pass. Once the migration
# completes (every real task reassigned via update_task_goal), this goal
# should be marked 'done' and the NOT NULL constraint on tasks.goal_id can
# be tightened with no default.
MIGRATION_DEFAULT_GOAL_ID = "goal_migration_default"


# Fallback timezone for Jason's location. The live value is stored in
# system_state under 'jason_timezone' (see get/set_jason_timezone); this is
# only used when nothing valid is stored. Kept in sync with
# timeutil.DEFAULT_TIMEZONE.
JASON_TIMEZONE_DEFAULT = "America/Los_Angeles"


# Hard cap on how many times a 'done' root with incomplete children may be
# auto-reactivated before get_active_root_task gives up on it for good
# (Stage 0 "infinite reactivation loop" fix; briefing §6 keeps it at 5,
# provisional). Module-level because the cap now has consumers beyond the
# give-up itself: the consolidator's reactivation-cap awareness layer
# (stalled-subtree suppression + capped-root surfacing, added after the
# 618459 idle-livelock) must agree with the scheduler about what "capped"
# means.
MAX_REACTIVATIONS = int(os.environ.get("LEVIATHAN_MAX_REACTIVATIONS", "5"))

# GROUNDING_SPEC Part 1 — the done-gate. A goal's 'done' transition is grounded
# in evidence the agent can't author (a done deliverable / a satisfied
# done_condition), never its own say-so. Modes:
#   'enforce' (default) — refuse an ungrounded close (kills phantom completion);
#   'warn'             — allow the close but log what would have been refused
#                        (watch the gate bite on a live run with no blast radius);
#   'off'              — legacy behaviour, no gate.
DONE_GATE_MODE = os.environ.get("LEVIATHAN_DONE_GATE", "enforce").strip().lower()

def goal_creation_gate_mode() -> str:
    """GROUNDING creation-side forcing-function knob (enforce|warn|off).
    Defaults to the done-gate's mode so one env var moves both gates
    through the warn→enforce deploy ramp; override independently via
    LEVIATHAN_GOAL_CREATION_GATE. Read per-call (not cached) so tests and
    a live warn→enforce flip via promote-and-confirm behave predictably."""
    return os.environ.get(
        "LEVIATHAN_GOAL_CREATION_GATE",
        os.environ.get("LEVIATHAN_DONE_GATE", "enforce"),
    ).strip().lower()


def kind_reclass_enabled() -> bool:
    """KIND_RECLASSIFICATION_SPEC §5 panic knob. ``LEVIATHAN_KIND_RECLASS=off``
    disables the DELIBERATION-CONCLUSION write path only — the system's one
    route to goals.kind. Jason's CLI and the backfill rules keep working
    (human judgment is attached to those). Read per-call, not cached, so
    tests and a live flip behave predictably (goal_creation_gate_mode
    discipline)."""
    return os.environ.get(
        "LEVIATHAN_KIND_RECLASS", "on").strip().lower() != "off"


def parse_done_condition(done_condition, field_name: str = "done_condition"):
    """Parse a done_condition into a dict; None/blank passes through as None.
    Raises ValueError with a correctable message naming ``field_name``.

    The single definition of "parseable" — the creation gate
    (run_cognitive._parse_done_condition delegates here) and the
    direction→destination reclassification gate (KIND_RECLASSIFICATION_SPEC
    §4) share it, so creation-gate parity holds by construction rather than
    by two parsers staying accidentally in sync."""
    if done_condition is None or (isinstance(done_condition, str)
                                  and not done_condition.strip()):
        return None
    if isinstance(done_condition, dict):
        dc = done_condition
    else:
        try:
            dc = json.loads(done_condition)
        except Exception:
            raise ValueError(
                f"{field_name} must be a JSON object, e.g. "
                '{"files": ["path"], "tables": ["name"], "min_done_tasks": 2}'
            )
    if not isinstance(dc, dict):
        raise ValueError(f"{field_name} must be a JSON object")
    recognized = {"files", "tables", "min_done_tasks"}
    if not (recognized & set(dc.keys())):
        raise ValueError(
            f"{field_name} names no recognized observable — use any of "
            '"files" (list of paths), "tables" (list of DB table names), '
            '"min_done_tasks" (int)'
        )
    return dc


# GROUNDING Part 3 minimal core — the refused-close exit lane. After this many
# consecutive done-gate refusals on the same goal, the gate opens a dedup-
# guarded post-mortem deliberation (the idle-slot deliberation lane advances
# it) so the goal's fate gets THOUGHT about — do the work / declare and build
# the done_condition / re-scope / pause (if Jason holds it) / escalate —
# instead of the 618459 livelock shape one layer up: a goal that can't close,
# with no work happening, flags damped but terminal nowhere.
DONE_GATE_DELIB_AFTER = int(os.environ.get("LEVIATHAN_DONE_GATE_DELIB_AFTER", "2"))

# Stale-leaf dispatch gate (§54 candidate 1). Pending leaves older than this
# many days are not dispatched mechanically by the P2 FIFO path; they route to
# a brainstormer confirmation cycle (confirm / retire / rewrite) first. The
# launch-day incident: a five-week-old "copy the old DB over the live one"
# leaf executed with zero deliberation. 0 disables the gate.
STALE_LEAF_MAX_AGE_D = float(os.environ.get("LEVIATHAN_STALE_LEAF_MAX_AGE_D", "7"))

# Throttle for the per-iteration ⏹️ capped-root console breadcrumb (§57
# cheap-fix batch). In-memory by design: it is operator console signal only,
# and a restart re-printing once is fine.
CAPPED_BREADCRUMB_INTERVAL_S = int(
    os.environ.get("LEVIATHAN_CAPPED_BREADCRUMB_INTERVAL_S", "600"))
_capped_breadcrumb_last: dict = {}


# Hard character cap for the global traps store (the traps pad is a small,
# distilled decision/intent note, not raw evidence). Shared across all
# entries; enforced by write_trap/append_trap below.
TRAPS_CHAR_CAP = 8000


def sanitize_fts_query(query: str) -> str:
    """Sanitize a query string for FTS5 MATCH.
    
    FTS5 treats certain characters as syntax: quotes, parentheses, 
    asterisks, hyphens at word boundaries, etc. Strip them to avoid
    parse errors. Also removes words that are too short to be useful.
    
    This function is idempotent — safe to call on already-sanitized input.
    """
    import re
    # Remove characters that FTS5 interprets as syntax
    cleaned = re.sub(r"['\"\(\)\*\+\-\^~{}\\/<>:;!@#$%&=]", " ", query)
    # Collapse whitespace
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # FTS5 boolean keywords to strip (case-insensitive check)
    fts5_keywords = {"OR", "AND", "NOT", "NEAR"}
    # Split into words, keep only those with 2+ chars, purely alphanumeric,
    # and not FTS5 boolean operators
    words = [w for w in cleaned.split()
             if len(w) >= 2 and w.isalnum() and w.upper() not in fts5_keywords]
    if not words:
        return ""
    return " OR ".join(words)


class MiniDatabase:
    def __init__(self, db_path: str = "mini_agent.db"):
        self.db_path = db_path
        self.initialize_schema()
        self._run_migrations()

    @contextlib.contextmanager
    def _get_connection(self):
        """Yield a fully-configured sqlite3 connection and ALWAYS close it.

        History
        -------
        The prior implementation returned a bare connection and callers did::

            with self._get_connection() as conn:
                ...

        That ``with`` block only commits/rolls-back the transaction — it does
        NOT call ``conn.close()``. Every call therefore leaked a WAL reader/
        writer, and because SQLite only performs a passive checkpoint when
        the last connection on a db is closed, the WAL file grew without
        bound. Combined with an out-of-band ``sqlite3`` CLI writer that
        appeared during the 2026-04-09 heartbeat-watchdog rollout, this
        produced a corrupted messages B-tree (page 3877 unreadable, rowid
        out-of-order on page 3876).

        The context-manager form below guarantees ``conn.close()`` runs on
        every code path, including exceptions, so WAL checkpoints happen on
        schedule and the WAL file does not grow unbounded.

        We also set a busy_timeout so concurrent writers retry instead of
        throwing ``database is locked``, and pin synchronous=FULL so a power
        loss during a commit cannot corrupt pages in the main file.

        All existing call sites use ``with self._get_connection() as conn:``
        and explicitly call ``conn.commit()`` before leaving the block, so
        they are unchanged by this switch to a generator-based contextmanager.
        """
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level="DEFERRED")
        conn.row_factory = sqlite3.Row
        try:
            # journal_mode is persistent; we still re-issue it defensively.
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA wal_autocheckpoint=1000")
            yield conn
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    # =====================================================================
    # Schema
    # =====================================================================

    def initialize_schema(self):
        schema = """
        -- =================================================================
        -- GOALS (new in v2.3)
        -- =================================================================
        CREATE TABLE IF NOT EXISTS goals (
            id TEXT PRIMARY KEY,
            description TEXT NOT NULL,
            status TEXT CHECK(status IN ('active', 'paused', 'done')) DEFAULT 'active',
            priority INT DEFAULT 0,
            -- Stage 1 §1g construction slice: recursive-decomposition flag
            -- with claim heartbeat. NULL on goals that don't need structural
            -- decomposition attention. State machine:
            --   NULL → 'needed' (set_decomposition_status, e.g. when a
            --     structural cycle creates a still-broad child)
            --   'needed' → 'in_progress' (claim_decomposition, atomic CAS)
            --   'in_progress' → 'satisfied' | 'failed' | 'needed'
            --     (release_decomposition; 'needed' is voluntary relinquish)
            --   'in_progress' → 'needed' (reset_stale_decompositions, when
            --     claim_heartbeat goes stale past the timeout)
            decomposition_status TEXT CHECK(
                decomposition_status IN ('needed', 'in_progress', 'satisfied', 'failed')
            ) DEFAULT NULL,
            claimed_by TEXT DEFAULT NULL,
            claim_heartbeat TIMESTAMP DEFAULT NULL,
            -- Stage 1 §1g item 5: drift-flag detection state.
            -- iteration_at_creation stamps the system iteration counter
            -- (system_state.main_loop_iteration) at goal-creation time;
            -- combined with the current counter, the consolidator derives
            -- cycles_since_creation for aspirational-orphan detection.
            -- last_descendant_activity_at / _iteration are denormalized
            -- by the consolidator each pass when descendant tasks have
            -- moved; together they support stalled-subtree detection.
            iteration_at_creation INT DEFAULT NULL,
            last_descendant_activity_at TIMESTAMP DEFAULT NULL,
            last_descendant_activity_iteration INT DEFAULT NULL,
            -- Pre-boot observables: stamps the cycle_id of the structural
            -- cycle whose set_goal call produced this row. NULL on goals
            -- created outside a structural cycle (manual seeding, the
            -- decide-mode set_goal handler, etc.). Lets the operator query
            -- "show me everything cycle X created" with one WHERE clause.
            created_by_cycle_id TEXT DEFAULT NULL,
            -- GROUNDING_SPEC Part 1: the destination/direction typology + the
            -- done-gate. `kind` decides how "done" is judged — destinations are
            -- gated on ground-truth evidence; directions (argmax r, "advance
            -- research") are never closable. `done_condition` is a destination's
            -- declared observables (JSON: files/tables/min_done_tasks). `verified`
            -- + `completion_evidence` record what a close was grounded on, so
            -- every "done" is falsifiable by a later cycle or by Jason (Law 4).
            -- NULL kind = untyped legacy goal, treated as a destination for the
            -- closure gate (Part 2 backfills the typing).
            kind TEXT CHECK(kind IN ('destination', 'direction')) DEFAULT NULL,
            done_condition TEXT DEFAULT NULL,
            verified INTEGER DEFAULT 0,
            completion_evidence TEXT DEFAULT NULL,
            -- GROUNDING Part 3 minimal core: consecutive done-gate refusals.
            -- Incremented on each blocked 'done' close, reset on a close that
            -- goes through. At DONE_GATE_DELIB_AFTER the gate opens a
            -- post-mortem deliberation so a goal that can't close and has no
            -- work happening has an exit lane (the §57 zombie-goal fix)
            -- instead of sitting active with flags re-firing forever.
            done_refusal_count INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        -- The partial index on decomposition_status is created in
        -- _run_migrations because legacy DBs may still be running this
        -- script before the ALTER TABLE migration has added the column.

        -- =================================================================
        -- GOAL DRIFT FLAGS (Stage 1 §1g item 5; GROUNDING Part 2)
        -- =================================================================
        -- Consolidator-emitted signals routing attention to goals where
        -- the surrounding state warrants it. Three flag types:
        -- 'aspirational_orphan' for active DESTINATION leaves that sat
        -- without descendants past the orphan threshold,
        -- 'stalled_subtree' for non-leaf destinations whose descendants
        -- haven't moved past the stalled threshold, and
        -- 'direction_unserved' (GROUNDING Part 2) for DIRECTION goals
        -- with no descendant task activity inside the unserved window —
        -- a direction is never 'stalled' (wrong question, §4); its drift
        -- lane asks "is anything advancing this?". All auto-clear on the
        -- next consolidator pass once the underlying condition no longer
        -- holds; the flag is a "look here", not a "do X". The first two
        -- types feed structural-cycle dispatch; direction_unserved is
        -- surfaced through the deliberation lane instead (a lane that
        -- terminates — see consolidation._surface_unserved_directions).
        --
        -- Composite primary key (goal_id, flag_type) means a single goal
        -- can carry multiple flag types simultaneously but at most one row
        -- of each type. first_flagged_at is preserved across condition
        -- re-checks; last_seen_at refreshes each pass the condition is
        -- still met. The structural cycle's routing uses first_flagged_at
        -- to age-prioritize between competing flagged goals.
        CREATE TABLE IF NOT EXISTS goal_drift_flags (
            goal_id TEXT NOT NULL REFERENCES goals(id),
            flag_type TEXT CHECK(
                flag_type IN ('aspirational_orphan', 'stalled_subtree',
                              'direction_unserved')
            ) NOT NULL,
            reason TEXT,
            first_flagged_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (goal_id, flag_type)
        );
        CREATE INDEX IF NOT EXISTS idx_goal_drift_flags_goal_id
            ON goal_drift_flags(goal_id);

        CREATE TABLE IF NOT EXISTS goal_edges (
            from_goal TEXT NOT NULL REFERENCES goals(id),
            to_goal TEXT NOT NULL REFERENCES goals(id),
            relation TEXT CHECK(relation IN ('contributes_to', 'requires')) NOT NULL,
            PRIMARY KEY (from_goal, to_goal),
            CHECK (from_goal != to_goal)
        );

        -- =================================================================
        -- GOAL KIND TRANSITIONS (KIND_RECLASSIFICATION_SPEC §3)
        -- =================================================================
        -- Append-only record of every goals.kind write: reclassification is
        -- a transition, not an overwrite — who changed it, why, on what
        -- evidence, from what to what (DELIBERATION_SPEC's append-only
        -- principle applied to typing). Written ONLY by
        -- reclassify_goal_kind, the single sanctioned writer of goals.kind.
        -- from_kind NULL = first typing. source is 'jason_cli',
        -- 'backfill_rule', or 'deliberation:<delib_id>' (the system's one
        -- route — a conclusion, never a mid-cycle hunch). Additive only;
        -- IF NOT EXISTS doubles as the legacy-DB migration (CREATE TABLE
        -- only, spec §3).
        CREATE TABLE IF NOT EXISTS goal_kind_transitions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            goal_id TEXT NOT NULL REFERENCES goals(id),
            from_kind TEXT,
            to_kind TEXT NOT NULL CHECK(to_kind IN ('destination', 'direction')),
            reason TEXT NOT NULL,
            evidence TEXT,
            source TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_goal_kind_transitions_goal_id
            ON goal_kind_transitions(goal_id);

        -- =================================================================
        -- SCRATCHPADS (new in v2.3 - sub-stage 1b)
        -- One persistent scratchpad per goal. The brainstormer reads/writes
        -- it across invocations to carry deliberation state. Char/token cap
        -- is enforced at the tool layer, not in schema.
        -- =================================================================
        CREATE TABLE IF NOT EXISTS scratchpads (
            goal_id TEXT PRIMARY KEY REFERENCES goals(id),
            content TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- =================================================================
        -- DELIBERATIONS + JOURNAL (DELIBERATION_SPEC Part 1)
        -- A deliberation is a named multi-cycle question; its journal is the
        -- append-only, unbounded record of the thinking (the scratchpad
        -- keeps holding only the current synthesis — its cap is untouched).
        -- Entries are never edited or deleted: revision happens by writing
        -- a new entry, so the record of changing one's mind is preserved.
        -- delta_kind is the mechanical progress sense — consecutive
        -- 'no_delta' entries trigger a pivot-or-converge warning at the
        -- tool layer.
        -- =================================================================
        CREATE TABLE IF NOT EXISTS deliberations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            question TEXT NOT NULL,
            status TEXT CHECK(status IN ('active', 'concluded'))
                NOT NULL DEFAULT 'active',
            phase TEXT CHECK(phase IN
                ('diverge', 'research', 'adversarial', 'converge'))
                NOT NULL DEFAULT 'diverge',
            goal_id TEXT REFERENCES goals(id),
            report TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            concluded_at TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS journal_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deliberation_id TEXT NOT NULL REFERENCES deliberations(id),
            cycle_id TEXT,
            phase TEXT,
            delta_kind TEXT CHECK(delta_kind IN
                ('new_evidence', 'new_option', 'killed_option',
                 'confidence_shift', 'synthesis', 'no_delta')) NOT NULL,
            delta TEXT,
            content TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_journal_entries_deliberation
            ON journal_entries(deliberation_id);

        -- Locutus outbound drafts (LOCUTUS_SPEC §4.8). The single living draft
        -- that accumulates Jason-facing content while the send door is shut
        -- (quiet hours / DND), flushed when the door next opens. Keyed by slot
        -- so a future 'fire' lane can coexist; Phase 1 uses only 'routine'.
        CREATE TABLE IF NOT EXISTS outbound_drafts (
            slot TEXT PRIMARY KEY,
            content TEXT NOT NULL DEFAULT '',
            urgency TEXT DEFAULT 'routine',
            refs TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- =================================================================
        -- TASKS (existing, extended)
        -- =================================================================
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            parent_id TEXT REFERENCES tasks(id),
            goal_id TEXT REFERENCES goals(id),
            status TEXT CHECK(status IN (
                'pending', 'active', 'done', 'failed', 'stuck',
                'awaiting_human', 'failed_resolved', 'paused'
            )),
            domain TEXT CHECK(domain IN ('code', 'prose', 'general')),
            goal TEXT NOT NULL,
            context_blob TEXT,
            success_criteria TEXT,
            dependencies TEXT,
            worker_prompt TEXT,
            result_summary TEXT,
            trajectory_log TEXT,
            reviewer_verdict TEXT,
            retry_of TEXT REFERENCES tasks(id),
            attempt INT DEFAULT 1,
            stuck_iterations INT DEFAULT 0,
            reactivated_at TIMESTAMP,
            -- Stale-leaf dispatch gate (§54 candidate 1). A pending leaf older
            -- than STALE_LEAF_MAX_AGE_D is not dispatched mechanically by the
            -- P2 FIFO path; a brainstormer confirmation cycle must look at it
            -- first (confirm / retire / rewrite). This stamp records the
            -- confirmation. NULL = never confirmed. The launch-day incident:
            -- a five-week-old "copy the old DB over the live one and restart"
            -- leaf sailed through P2 with zero deliberation.
            dispatch_confirmed_at TIMESTAMP DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- =================================================================
        -- FAILURES (durable failure-capture store)
        -- =================================================================
        -- Append-only record of task/goal failures for later analysis.
        -- CREATE TABLE IF NOT EXISTS doubles as the migration path for
        -- existing DBs. Written only by record_failure, which never raises.
        CREATE TABLE IF NOT EXISTS failures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT REFERENCES tasks(id),
            goal_id TEXT,
            failure_kind TEXT,
            task_goal TEXT,
            worker_prompt_excerpt TEXT,
            verdict_excerpt TEXT,
            root_cause TEXT,
            recovery_action TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_failures_kind ON failures(failure_kind);
        CREATE INDEX IF NOT EXISTS idx_failures_task ON failures(task_id);

        -- =================================================================
        -- WORKER NOTES (worker_notes.py)
        -- =================================================================
        -- The lateral channel between workers: short typed notes scoped to
        -- a goal (or, for goal-less tasks, a parent task), read raw by the
        -- next worker on that scope and by the brainstormer. Append-only.
        -- evidence_status is computed mechanically at post time against
        -- the commands the author actually ran — never the model's word.
        -- CREATE TABLE IF NOT EXISTS doubles as the migration path.
        CREATE TABLE IF NOT EXISTS worker_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL REFERENCES tasks(id),
            goal_id TEXT,
            parent_task_id TEXT,
            note_kind TEXT CHECK(note_kind IN
                ('finding', 'warning', 'need')) NOT NULL,
            content TEXT NOT NULL,
            evidence_kind TEXT CHECK(evidence_kind IN
                ('read_file', 'ran_command', 'queried_db', 'inferred'))
                NOT NULL,
            evidence_ref TEXT,
            evidence_status TEXT CHECK(evidence_status IN
                ('verified', 'unverified', 'inferred')) NOT NULL,
            evidence_detail TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_worker_notes_goal
            ON worker_notes(goal_id, id);
        CREATE INDEX IF NOT EXISTS idx_worker_notes_parent
            ON worker_notes(parent_task_id, id);

        -- =================================================================
        -- MESSAGES (existing, unchanged)
        -- =================================================================
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender TEXT CHECK(sender IN ('system', 'jason')),
            content TEXT NOT NULL,
            task_id TEXT REFERENCES tasks(id),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            read BOOLEAN DEFAULT 0
        );

        -- =================================================================
        -- SYSTEM HEARTBEATS (new in v2.3 - watchdog heartbeat tracking)
        -- =================================================================
        CREATE TABLE IF NOT EXISTS system_heartbeats (
            id TEXT PRIMARY KEY,
            component TEXT NOT NULL,
            last_beat TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            metadata TEXT
        );

        -- =================================================================
        -- MEMORY ENTRIES (new in v2.3)
        -- =================================================================
        CREATE TABLE IF NOT EXISTS memory_entries (
            id TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            category TEXT CHECK(category IN ('fact', 'pattern', 'episode', 'preference')),
            tags TEXT,
            source_refs TEXT,
            source_timestamp TIMESTAMP,
            weight REAL DEFAULT 1.0,
            status TEXT CHECK(status IN ('active', 'superseded', 'decayed')) DEFAULT 'active',
            pinned BOOLEAN DEFAULT 0,
            access_count INT DEFAULT 0,
            last_accessed TIMESTAMP,
            superseded_by TEXT REFERENCES memory_entries(id),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- =================================================================
        -- CONSOLIDATION STATE (new in v2.3)
        -- =================================================================
        CREATE TABLE IF NOT EXISTS consolidation_state (
            id INT PRIMARY KEY DEFAULT 1,
            last_message_id INT DEFAULT 0,
            last_task_updated_at TIMESTAMP DEFAULT '1970-01-01 00:00:00'
        );

        -- =================================================================
        -- AGENT CONTEXT LOGS (new in v2.4)
        -- =================================================================
        CREATE TABLE IF NOT EXISTS agent_context_logs (
            id TEXT PRIMARY KEY,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            agent_type TEXT CHECK(agent_type IN ('brainstormer', 'worker', 'reviewer')),
            task_id TEXT REFERENCES tasks(id),
            invocation_type TEXT,
            context_sections JSON,
            total_tokens INTEGER,
            full_context_text TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_agent_context_logs_agent_type ON agent_context_logs(agent_type);
        CREATE INDEX IF NOT EXISTS idx_agent_context_logs_task_id ON agent_context_logs(task_id);
        CREATE INDEX IF NOT EXISTS idx_agent_context_logs_timestamp ON agent_context_logs(timestamp);

        -- =================================================================
        -- PRE-BOOT OBSERVABLES (Stage 1, ahead of smoke-test boot)
        -- =================================================================
        -- One row per dispatched brainstormer cycle. Captures the
        -- "is the substrate producing useful work" signal that §35.G's
        -- substrate-correctness watch list doesn't cover. Append-only;
        -- grep-able by iteration / cycle_type / goal_id.
        --
        --   cycle_type ∈ {'structural', 'decomposition', 'message_fallback',
        --                 'assessment'} — derived from _run_brainstormer_cycle's
        --                 invocation shape (claim_goal_id / focus_override /
        --                 unread_messages / root_task).
        --   goal_id / cycle_id are non-null for structural cycles only.
        --   max_pct_80k is the highest prompt-size % the brainstormer hit
        --     during the cycle, against the soft cap in force. The name is
        --     legacy: the cap was a fixed 80K (§16.2) until 2026-09-24 and
        --     is now derived from the served model's window
        --     (ENGINEERING_PRACTICE §11 F4). soft_cap_tokens records the
        --     cap each row was measured against (NULL on older rows = 80K),
        --     and model records who served the cycle, so a model swap
        --     splits cleanly in the swap checks (OPEN_ITEMS #55).
        --   spawn_scouts_count / scout_avg_confidence track the §1e
        --     primitive's actual use vs. inline bash.
        --   scratchpad_delta_chars is signed (post - pre); positive means
        --     the pad grew, negative means the brainstormer rewrote it
        --     shorter (distillation succeeding), 0 means no edit.
        --   terminal_status is the structural-cycle release status
        --     (§19 item 2 piece 3: satisfied / failed / needed).
        --   mode is bs_output.mode for non-structural cycles.
        CREATE TABLE IF NOT EXISTS cycle_summary (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            iteration INT NOT NULL,
            cycle_type TEXT NOT NULL,
            goal_id TEXT,
            cycle_id TEXT,
            root_task_id TEXT,
            wall_seconds REAL,
            steps_used INT,
            max_pct_80k REAL,
            spawn_scouts_count INT NOT NULL DEFAULT 0,
            scout_avg_confidence REAL,
            terminal_status TEXT,
            scratchpad_delta_chars INT,
            mode TEXT,
            error TEXT,
            started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            soft_cap_tokens INT,
            model TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_cycle_summary_iteration
            ON cycle_summary(iteration);
        CREATE INDEX IF NOT EXISTS idx_cycle_summary_started_at
            ON cycle_summary(started_at);
        CREATE INDEX IF NOT EXISTS idx_cycle_summary_goal_id
            ON cycle_summary(goal_id) WHERE goal_id IS NOT NULL;

        -- Per-consolidation-pass drift-flag flux. The construction-quality
        -- slice can detect more failure modes than it can repair (merge,
        -- delete, repriotize all live in deferred 1g maintenance); the
        -- recognized-but-not-repaired pattern shows up here as re_emitted
        -- counts climbing without state change. emitted / cleared mirror
        -- the existing _emit_drift_flags log line; re_emitted is new.
        CREATE TABLE IF NOT EXISTS drift_flag_flux (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            iteration INT NOT NULL,
            emitted INT NOT NULL DEFAULT 0,
            cleared INT NOT NULL DEFAULT 0,
            re_emitted INT NOT NULL DEFAULT 0,
            at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_drift_flag_flux_iteration
            ON drift_flag_flux(iteration);

        -- Seed consolidation state if empty
        INSERT OR IGNORE INTO consolidation_state (id) VALUES (1);

        -- =================================================================
        -- SYSTEM STATE (heartbeat tracking)
        -- =================================================================
        CREATE TABLE IF NOT EXISTS system_state (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- =================================================================
        -- FTS5 INDEXES
        -- =================================================================

        -- Tasks FTS (existing)
        CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
            goal, context_blob, result_summary, trajectory_log, reviewer_verdict,
            content=tasks, content_rowid=rowid
        );

        CREATE TRIGGER IF NOT EXISTS tasks_ai AFTER INSERT ON tasks BEGIN
            INSERT INTO tasks_fts(rowid, goal, context_blob, result_summary, trajectory_log, reviewer_verdict)
            VALUES (new.rowid, new.goal, new.context_blob, new.result_summary, new.trajectory_log, new.reviewer_verdict);
        END;

        CREATE TRIGGER IF NOT EXISTS tasks_au AFTER UPDATE ON tasks BEGIN
            INSERT INTO tasks_fts(tasks_fts, rowid, goal, context_blob, result_summary, trajectory_log, reviewer_verdict)
            VALUES ('delete', old.rowid, old.goal, old.context_blob, old.result_summary, old.trajectory_log, old.reviewer_verdict);
            INSERT INTO tasks_fts(rowid, goal, context_blob, result_summary, trajectory_log, reviewer_verdict)
            VALUES (new.rowid, new.goal, new.context_blob, new.result_summary, new.trajectory_log, new.reviewer_verdict);
        END;

        -- Memory entries FTS (new in v2.3)
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_entries_fts USING fts5(
            content, tags,
            content=memory_entries, content_rowid=rowid
        );

        CREATE TRIGGER IF NOT EXISTS memory_ai AFTER INSERT ON memory_entries BEGIN
            INSERT INTO memory_entries_fts(rowid, content, tags)
            VALUES (new.rowid, new.content, new.tags);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_au AFTER UPDATE ON memory_entries BEGIN
            INSERT INTO memory_entries_fts(memory_entries_fts, rowid, content, tags)
            VALUES ('delete', old.rowid, old.content, old.tags);
            INSERT INTO memory_entries_fts(rowid, content, tags)
            VALUES (new.rowid, new.content, new.tags);
        END;

        -- Messages FTS (Stage 1, sub-stage 1: forensic search/read fallback
        -- for when the consolidator/retrieval pipeline misses something
        -- Jason told the system. See briefing §5.5 #8.)
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            content,
            content=messages, content_rowid=rowid
        );

        CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content)
            VALUES ('delete', old.rowid, old.content);
            INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content)
            VALUES ('delete', old.rowid, old.content);
        END;

        -- Journal FTS (DELIBERATION_SPEC Part 1). Append-only table, so no
        -- update trigger by design; the delete trigger exists only for
        -- hygiene if an operator ever prunes rows by hand.
        CREATE VIRTUAL TABLE IF NOT EXISTS journal_fts USING fts5(
            content, delta,
            content=journal_entries, content_rowid=id
        );

        CREATE TRIGGER IF NOT EXISTS journal_ai AFTER INSERT ON journal_entries BEGIN
            INSERT INTO journal_fts(rowid, content, delta)
            VALUES (new.id, new.content, new.delta);
        END;

        CREATE TRIGGER IF NOT EXISTS journal_ad AFTER DELETE ON journal_entries BEGIN
            INSERT INTO journal_fts(journal_fts, rowid, content, delta)
            VALUES ('delete', old.id, old.content, old.delta);
        END;

        -- Traps store + FTS. Global distilled-traps pad (module-level
        -- accessors get_traps/write_trap/append_trap/trap_query). The
        -- update/delete triggers use the fts5 'delete' command form so the
        -- external-content index stays exact under INSERT OR REPLACE.
        CREATE TABLE IF NOT EXISTS traps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            created_at REAL NOT NULL
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS traps_fts USING fts5(
            content,
            content='traps', content_rowid='id'
        );

        CREATE TRIGGER IF NOT EXISTS traps_ai AFTER INSERT ON traps BEGIN
            INSERT INTO traps_fts(rowid, content)
            VALUES (new.id, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS traps_au AFTER UPDATE ON traps BEGIN
            INSERT INTO traps_fts(traps_fts, rowid, content)
            VALUES ('delete', old.id, old.content);
            INSERT INTO traps_fts(rowid, content)
            VALUES (new.id, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS traps_ad AFTER DELETE ON traps BEGIN
            INSERT INTO traps_fts(traps_fts, rowid, content)
            VALUES ('delete', old.id, old.content);
        END;
        """
        with self._get_connection() as conn:
            conn.executescript(schema)
            conn.commit()

    def _run_migrations(self):
        """Handle schema migrations for existing databases."""
        with self._get_connection() as conn:
            cursor = conn.execute("PRAGMA table_info(tasks)")
            task_columns = {row["name"] for row in cursor.fetchall()}

            task_migrations = {
                "worker_prompt": "ALTER TABLE tasks ADD COLUMN worker_prompt TEXT",
                "goal_id": "ALTER TABLE tasks ADD COLUMN goal_id TEXT REFERENCES goals(id)",
                "retry_of": "ALTER TABLE tasks ADD COLUMN retry_of TEXT REFERENCES tasks(id)",
                "attempt": "ALTER TABLE tasks ADD COLUMN attempt INT DEFAULT 1",
                "stuck_iterations": "ALTER TABLE tasks ADD COLUMN stuck_iterations INT DEFAULT 0",
                "reactivated_at": "ALTER TABLE tasks ADD COLUMN reactivated_at TIMESTAMP",
                # Count of times this task has been reactivated after being
                # marked done-but-with-incomplete-children. The caller of
                # get_active_root_task refuses to reactivate past
                # ``MAX_REACTIVATIONS`` (see below) to prevent the loop
                # observed in cognitive-434716-runtime.log:1248/1273/1297
                # where the brainstormer immediately re-decided
                # ``project_complete`` and we reactivated again as soon as
                # the 300s cooldown expired.
                "reactivation_count": "ALTER TABLE tasks ADD COLUMN reactivation_count INT DEFAULT 0",
                # Stale-leaf dispatch gate (§54 candidate 1). See the CREATE
                # TABLE block for the design.
                "dispatch_confirmed_at": "ALTER TABLE tasks ADD COLUMN dispatch_confirmed_at TIMESTAMP DEFAULT NULL",
            }

            for col, sql in task_migrations.items():
                if col not in task_columns:
                    conn.execute(sql)
                    print(f"📦 Migration: added {col} column to tasks")

            # Stage 1: goal_id on memory_entries for goal-scoped retrieval.
            # Nullable — existing memories have no goal provenance, and
            # memories consolidated from cross-project context genuinely
            # apply globally. The context builder treats NULL as "global"
            # and pads goal-matched results with globals up to the limit.
            cursor = conn.execute("PRAGMA table_info(memory_entries)")
            mem_columns = {row["name"] for row in cursor.fetchall()}
            mem_migrations = {
                "goal_id": "ALTER TABLE memory_entries ADD COLUMN goal_id TEXT REFERENCES goals(id)",
            }
            for col, sql in mem_migrations.items():
                if col not in mem_columns:
                    conn.execute(sql)
                    print(f"📦 Migration: added {col} column to memory_entries")

            # Stage 1 §1g construction slice: decomposition_status + claim
            # heartbeat columns on goals. CHECK constraints on ADD COLUMN
            # require SQLite 3.25+ which is comfortably old; the production
            # build is well past that.
            cursor = conn.execute("PRAGMA table_info(goals)")
            goal_columns = {row["name"] for row in cursor.fetchall()}
            goal_migrations = {
                "decomposition_status": (
                    "ALTER TABLE goals ADD COLUMN decomposition_status TEXT "
                    "CHECK(decomposition_status IN ('needed', 'in_progress', "
                    "'satisfied', 'failed')) DEFAULT NULL"
                ),
                "claimed_by": "ALTER TABLE goals ADD COLUMN claimed_by TEXT DEFAULT NULL",
                "claim_heartbeat": "ALTER TABLE goals ADD COLUMN claim_heartbeat TIMESTAMP DEFAULT NULL",
                # Stage 1 §1g item 5 (drift-flag detection state). See the
                # CREATE TABLE block in initialize_schema for the design.
                "iteration_at_creation": "ALTER TABLE goals ADD COLUMN iteration_at_creation INT DEFAULT NULL",
                "last_descendant_activity_at": "ALTER TABLE goals ADD COLUMN last_descendant_activity_at TIMESTAMP DEFAULT NULL",
                "last_descendant_activity_iteration": "ALTER TABLE goals ADD COLUMN last_descendant_activity_iteration INT DEFAULT NULL",
                # Pre-boot observable: cycle_id provenance on goals created
                # inside a structural cycle. NULL for everything else.
                "created_by_cycle_id": "ALTER TABLE goals ADD COLUMN created_by_cycle_id TEXT DEFAULT NULL",
                # GROUNDING_SPEC Part 1: done-gate + destination/direction typology.
                "kind": (
                    "ALTER TABLE goals ADD COLUMN kind TEXT "
                    "CHECK(kind IN ('destination', 'direction')) DEFAULT NULL"
                ),
                "done_condition": "ALTER TABLE goals ADD COLUMN done_condition TEXT DEFAULT NULL",
                "verified": "ALTER TABLE goals ADD COLUMN verified INTEGER DEFAULT 0",
                "completion_evidence": "ALTER TABLE goals ADD COLUMN completion_evidence TEXT DEFAULT NULL",
                # GROUNDING Part 3 minimal core: consecutive done-gate refusal
                # counter. See the CREATE TABLE block for the design.
                "done_refusal_count": "ALTER TABLE goals ADD COLUMN done_refusal_count INTEGER DEFAULT 0",
                # Failure-memory sense (goal_11bdd6e5) / failure recovery (goal_73e8f6e0):
                # per-goal failure state and recovery history. failure_state is left
                # unconstrained (no CHECK) because the value vocabulary will be defined
                # by the recovery code that writes it — a wrong CHECK now would force a
                # table rebuild later (SQLite cannot drop constraints).
                "failure_state": "ALTER TABLE goals ADD COLUMN failure_state TEXT DEFAULT NULL",
                "last_failure_reason": "ALTER TABLE goals ADD COLUMN last_failure_reason TEXT DEFAULT NULL",
                "recovery_attempt_count": "ALTER TABLE goals ADD COLUMN recovery_attempt_count INTEGER DEFAULT 0",
                "last_recovery_at": "ALTER TABLE goals ADD COLUMN last_recovery_at TIMESTAMP DEFAULT NULL",
            }
            for col, sql in goal_migrations.items():
                if col not in goal_columns:
                    conn.execute(sql)
                    print(f"📦 Migration: added {col} column to goals")

            # ENGINEERING_PRACTICE §11 / OPEN_ITEMS #55: the prompt soft cap
            # is now derived per model, so each cycle_summary row records
            # the cap its max_pct_80k was measured against and the model
            # that served it. NULL on older rows (cap 80K, model unrecorded).
            cursor = conn.execute("PRAGMA table_info(cycle_summary)")
            cs_columns = {row["name"] for row in cursor.fetchall()}
            cs_migrations = {
                "soft_cap_tokens": "ALTER TABLE cycle_summary ADD COLUMN soft_cap_tokens INT DEFAULT NULL",
                "model": "ALTER TABLE cycle_summary ADD COLUMN model TEXT DEFAULT NULL",
            }
            for col, sql in cs_migrations.items():
                if cs_columns and col not in cs_columns:
                    conn.execute(sql)
                    print(f"📦 Migration: added {col} column to cycle_summary")
            # Partial index is created via initialize_schema's IF NOT EXISTS;
            # safe to re-run here for older DBs that ran initialize_schema
            # before this index existed.
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_goals_decomposition_status "
                "ON goals(decomposition_status) "
                "WHERE decomposition_status IS NOT NULL"
            )

            # Stage 1 §1g item 5: seed the main-loop iteration counter if
            # absent. INSERT OR IGNORE so an existing counter is preserved
            # across restarts. Backfill iteration_at_creation for any goal
            # row that pre-dated the column so the drift detector doesn't
            # immediately false-flag historical goals — stamping them with
            # the current counter value gives the same N-cycle grace
            # window as a freshly-created goal.
            conn.execute(
                "INSERT OR IGNORE INTO system_state (key, value) VALUES "
                "('main_loop_iteration', '0')"
            )
            cur = conn.execute(
                "SELECT CAST(value AS INTEGER) AS v FROM system_state "
                "WHERE key = 'main_loop_iteration'"
            )
            row = cur.fetchone()
            current_iter = row["v"] if row else 0
            backfill = conn.execute(
                "UPDATE goals SET iteration_at_creation = ? "
                "WHERE iteration_at_creation IS NULL",
                (current_iter,)
            )
            if backfill.rowcount:
                print(f"📦 Migration: stamped iteration_at_creation="
                      f"{current_iter} on {backfill.rowcount} pre-existing goal(s)")

            # GROUNDING Part 2: admit 'direction_unserved' into the
            # goal_drift_flags CHECK constraint. SQLite cannot alter a
            # CHECK in place, so legacy tables are rebuilt once (same
            # pattern as seed_meta_goals' goal_edges migration): detect
            # via the stored CREATE TABLE text, copy rows across, swap.
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' "
                "AND name='goal_drift_flags'"
            ).fetchone()
            if row and row["sql"] and "direction_unserved" not in row["sql"]:
                conn.execute("""
                    CREATE TABLE goal_drift_flags_new (
                        goal_id TEXT NOT NULL REFERENCES goals(id),
                        flag_type TEXT CHECK(
                            flag_type IN ('aspirational_orphan',
                                          'stalled_subtree',
                                          'direction_unserved')
                        ) NOT NULL,
                        reason TEXT,
                        first_flagged_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (goal_id, flag_type)
                    )
                """)
                conn.execute(
                    "INSERT INTO goal_drift_flags_new "
                    "(goal_id, flag_type, reason, first_flagged_at, last_seen_at) "
                    "SELECT goal_id, flag_type, reason, first_flagged_at, "
                    "last_seen_at FROM goal_drift_flags"
                )
                conn.execute("DROP TABLE goal_drift_flags")
                conn.execute(
                    "ALTER TABLE goal_drift_flags_new RENAME TO goal_drift_flags"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_goal_drift_flags_goal_id "
                    "ON goal_drift_flags(goal_id)"
                )
                print("📦 Migration: rebuilt goal_drift_flags to admit "
                      "'direction_unserved' (GROUNDING Part 2)")

            # Stage 1: one-time backfill of messages_fts for DBs that
            # accumulated message history before the FTS index existed.
            # The triggers handle new inserts; this only runs once, gated
            # by a flag in system_state. We can't probe COUNT(*) on the
            # FTS table to detect an empty index — with external content
            # (content=messages) SQLite proxies that count to the content
            # table, so it always returns the message count regardless of
            # whether the index has been built. FTS5's 'rebuild' command
            # is the canonical way to (re)build the index from content.
            cursor = conn.execute(
                "SELECT value FROM system_state WHERE key = 'messages_fts_built'"
            )
            if not cursor.fetchone():
                conn.execute(
                    "INSERT INTO messages_fts(messages_fts) VALUES('rebuild')"
                )
                conn.execute(
                    "INSERT OR REPLACE INTO system_state (key, value) "
                    "VALUES ('messages_fts_built', 'v1')"
                )
                print("📦 Migration: built messages_fts index")

            conn.commit()

            # Stage 1: seed the migration sentinel goal and backfill any
            # task whose goal_id is NULL. This is the application-level
            # NOT-NULL enforcement. Schema-level NOT NULL is deferred to
            # sub-stage 1a step 9 (after the construction pass has run).
            conn.execute(
                """INSERT OR IGNORE INTO goals (id, description, status, priority)
                   VALUES (?, ?, 'active', -999)""",
                (MIGRATION_DEFAULT_GOAL_ID,
                 "Sentinel goal used during the Stage 1 goal-DAG migration. "
                 "Tasks assigned to this goal are the queue for the construction "
                 "pass. Remove once migration completes.")
            )
            backfill = conn.execute(
                "UPDATE tasks SET goal_id = ? WHERE goal_id IS NULL",
                (MIGRATION_DEFAULT_GOAL_ID,)
            )
            if backfill.rowcount:
                print(f"📦 Migration: backfilled {backfill.rowcount} tasks to {MIGRATION_DEFAULT_GOAL_ID}")
            conn.commit()

            # Check if best_practices still exists (needs migration to memory_entries)
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='best_practices'"
            )
            if cursor.fetchone():
                self._migrate_best_practices(conn)

    def _migrate_best_practices(self, conn):
        """Migrate best_practices content into memory_entries, then drop the table."""
        cursor = conn.execute("SELECT domain, prompt_content FROM best_practices")
        rows = cursor.fetchall()

        if rows:
            for row in rows:
                domain = row["domain"]
                content = row["prompt_content"]
                mem_id = make_id("mem")
                conn.execute(
                    """INSERT OR IGNORE INTO memory_entries
                       (id, content, category, tags, source_refs, weight, status, pinned)
                       VALUES (?, ?, 'pattern', ?, 'migrated_from_best_practices', 2.0, 'active', 0)""",
                    (mem_id, content, f"{domain}, best-practice, guideline")
                )
            print(f"📦 Migration: migrated {len(rows)} best_practices entries to memory_entries")

        conn.execute("DROP TABLE IF EXISTS best_practices")
        print("📦 Migration: dropped best_practices table")
        conn.commit()

    # =====================================================================
    # TASK METHODS (existing, mostly unchanged)
    # =====================================================================

    def create_task(
        self,
        task_id: str,
        goal: str,
        domain: str = "general",
        parent_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        context_blob: str = "",
        success_criteria: str = "",
        worker_prompt: Optional[str] = None,
        dependencies: Optional[list[str]] = None,
        retry_of: Optional[str] = None,
    ):
        print(f"[DB] Creating task {task_id} in {os.path.abspath(self.db_path)}")
        deps_json = json.dumps(dependencies or [])

        # Stage 1: no task should exist without a goal. If the caller does
        # not supply one, inherit from the parent; failing that, route to
        # the migration sentinel so the construction pass picks it up.
        # Schema-level NOT NULL ships in sub-stage 1a step 9.
        if goal_id is None:
            if parent_id:
                parent = self.get_task(parent_id)
                if parent and parent.get("goal_id"):
                    goal_id = parent["goal_id"]
            if goal_id is None:
                print(f"⚠️  create_task({task_id}): no goal_id supplied and no parent goal; routing to {MIGRATION_DEFAULT_GOAL_ID}")
                goal_id = MIGRATION_DEFAULT_GOAL_ID

        # If this is a retry, compute the attempt number
        attempt = 1
        if retry_of:
            original = self.get_task(retry_of)
            if original:
                attempt = (original.get("attempt") or 1) + 1

        query = """
            INSERT INTO tasks (id, parent_id, goal_id, status, domain, goal,
                               context_blob, success_criteria, worker_prompt,
                               dependencies, retry_of, attempt)
            VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)
        """
        try:
            with self._get_connection() as conn:
                conn.execute(query, (
                    task_id, parent_id, goal_id, domain, goal, context_blob,
                    success_criteria, worker_prompt, deps_json, retry_of, attempt
                ))
                conn.commit()
            print(f"[DB] Task {task_id} committed (attempt {attempt})")
        except Exception as e:
            print(f"[DB ERROR] Failed to create task {task_id}: {e}")
            raise

    def update_task_status(self, task_id: str, status: str):
        query = "UPDATE tasks SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?"
        with self._get_connection() as conn:
            conn.execute(query, (status, task_id))
            conn.commit()

    def update_task_goal(self, task_id: str, goal_id: Optional[str]):
        """Reassign a task to a different goal (or clear the link with None).

        Used by the Stage 1 goal-DAG migration pass to assign existing tasks
        to inferred goals, and by the ``link_current_project`` flag on
        ``set_goal`` to attach the active root task to a newly-created goal.
        Validates that the target goal exists (when not None) so we fail
        loudly instead of leaving a dangling reference.
        """
        if goal_id is not None:
            if self.get_goal(goal_id) is None:
                raise ValueError(f"Cannot assign task {task_id} to nonexistent goal {goal_id}")
        query = "UPDATE tasks SET goal_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?"
        with self._get_connection() as conn:
            cursor = conn.execute(query, (goal_id, task_id))
            conn.commit()
        if cursor.rowcount == 0:
            print(f"⚠️  update_task_goal: no task with id={task_id}")
        else:
            print(f"[DB] Task {task_id} goal_id -> {goal_id}")

    def update_task_result(
        self,
        task_id: str,
        result_summary: Optional[str] = None,
        trajectory_log: Optional[str] = None,
        reviewer_verdict: Optional[str] = None,
    ):
        """Store worker output and reviewer verdict on a task."""
        fields = []
        values = []
        if result_summary is not None:
            fields.append("result_summary = ?")
            values.append(result_summary)
        if trajectory_log is not None:
            fields.append("trajectory_log = ?")
            values.append(trajectory_log)
        if reviewer_verdict is not None:
            fields.append("reviewer_verdict = ?")
            values.append(reviewer_verdict)
        if not fields:
            return
        fields.append("updated_at = CURRENT_TIMESTAMP")
        query = f"UPDATE tasks SET {', '.join(fields)} WHERE id = ?"
        values.append(task_id)
        with self._get_connection() as conn:
            conn.execute(query, values)
            conn.commit()


    def get_task(self, task_id: str) -> Optional[dict]:
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def record_failure(
        self,
        task_id=None,
        goal_id=None,
        failure_kind=None,
        task_goal=None,
        worker_prompt_excerpt=None,
        verdict_excerpt=None,
        root_cause=None,
        recovery_action=None,
    ) -> None:
        """Insert one row into the failures table.

        Failure capture must never crash the pipeline: any error is
        swallowed with a printed warning. Both excerpts are truncated to
        2000 chars before insert.
        """
        try:
            if worker_prompt_excerpt is not None:
                worker_prompt_excerpt = str(worker_prompt_excerpt)[:2000]
            if verdict_excerpt is not None:
                verdict_excerpt = str(verdict_excerpt)[:2000]
            query = (
                "INSERT INTO failures (task_id, goal_id, failure_kind, "
                "task_goal, worker_prompt_excerpt, verdict_excerpt, "
                "root_cause, recovery_action) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            )
            with self._get_connection() as conn:
                conn.execute(query, (
                    task_id, goal_id, failure_kind, task_goal,
                    worker_prompt_excerpt, verdict_excerpt,
                    root_cause, recovery_action,
                ))
                conn.commit()
        except Exception as e:
            print(f"⚠️ record_failure failed: {e}")

    # ------------------------------------------------------------------
    # Worker notes (worker_notes.py)
    # ------------------------------------------------------------------

    def add_worker_note(
        self,
        task_id: str,
        goal_id: Optional[str],
        parent_task_id: Optional[str],
        note_kind: str,
        content: str,
        evidence_kind: str,
        evidence_ref: Optional[str],
        evidence_status: str,
        evidence_detail: Optional[str] = None,
    ) -> int:
        """Insert one worker note; returns its id. Raises on a bad row —
        the caller (worker_notes.make_note_poster) turns that into an
        observation for the worker rather than letting it propagate."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO worker_notes
                    (task_id, goal_id, parent_task_id, note_kind, content,
                     evidence_kind, evidence_ref, evidence_status,
                     evidence_detail)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, goal_id, parent_task_id, note_kind, content,
                 evidence_kind, evidence_ref, evidence_status,
                 evidence_detail),
            )
            conn.commit()
            return cursor.lastrowid

    def get_worker_notes(
        self,
        goal_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        exclude_task_id: Optional[str] = None,
        limit: int = 10,
    ) -> list[dict]:
        """The most recent notes on one scope, oldest first, each with its
        author task's current status as ``author_status``.

        Scope is the goal when there is one; otherwise goal-less notes
        under the same parent task. Neither given → []. The author status
        is read at render time on purpose: a note from a task that later
        failed review is still shown, but the reader can see that.
        """
        limit = max(1, min(int(limit), 50))
        if goal_id:
            where, arg = "n.goal_id = ?", goal_id
        elif parent_task_id:
            where, arg = "n.goal_id IS NULL AND n.parent_task_id = ?", \
                parent_task_id
        else:
            return []
        params: list = [arg]
        if exclude_task_id:
            where += " AND n.task_id != ?"
            params.append(exclude_task_id)
        params.append(limit)
        with self._get_connection() as conn:
            cursor = conn.execute(
                f"""
                SELECT * FROM (
                    SELECT n.*, t.status AS author_status
                    FROM worker_notes n
                    LEFT JOIN tasks t ON t.id = n.task_id
                    WHERE {where}
                    ORDER BY n.id DESC LIMIT ?
                ) ORDER BY id ASC
                """,
                params,
            )
            return [dict(row) for row in cursor.fetchall()]

    def query_failures(self, failure_kind=None, task_id=None, limit=10) -> list[dict]:
        """Return recent failures, newest first, optionally filtered.

        Never raises: on any error returns an empty list.
        """
        try:
            query = "SELECT * FROM failures"
            params = []
            clauses = []
            if failure_kind is not None:
                clauses.append("failure_kind = ?")
                params.append(failure_kind)
            if task_id is not None:
                clauses.append("task_id = ?")
                params.append(task_id)
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            query += " ORDER BY created_at DESC LIMIT ?"
            params.append(limit)
            with self._get_connection() as conn:
                cursor = conn.execute(query, params)
                return [dict(row) for row in cursor.fetchall()]
        except Exception as e:
            print(f"⚠️ query_failures failed: {e}")
            return []

    def get_root_tasks(self, status: Optional[str] = None) -> list[dict]:
        query = "SELECT * FROM tasks WHERE parent_id IS NULL"
        params = []
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        with self._get_connection() as conn:
            cursor = conn.execute(query, params)
            return [dict(row) for row in cursor.fetchall()]

    def get_active_root_task(self) -> Optional[dict]:
        """Get the highest-priority active root task.

        Priority: active > pending > awaiting_human.
        Also checks for 'done' roots with incomplete children (premature completion).
        Now considers goal priority when multiple roots are active.
        """
        roots = self.get_root_tasks()

        # First pass: find explicitly active/pending/awaiting roots
        candidates = [r for r in roots if r["status"] in ("active", "pending", "awaiting_human")]
        if candidates:
            # Sort by goal priority (higher = more important), then by status
            status_order = {"active": 0, "pending": 1, "awaiting_human": 2}
            candidates.sort(key=lambda r: (
                status_order.get(r["status"], 9),
                -(self._get_goal_priority(r.get("goal_id")) if r.get("goal_id") else 0),
            ))
            return candidates[0]

        # Second pass: find 'done' roots with incomplete descendants
        # (MAX_REACTIVATIONS is module-level — the cap has other consumers)
        for root in roots:
            if root["status"] == "done":
                state = self.get_scoped_project_state(root["id"])
                children = [t for t in state if t["id"] != root["id"]]
                has_incomplete = any(
                    t["status"] in ("pending", "active", "failed", "stuck")
                    for t in children
                )
                if has_incomplete:
                    # Hard cap on reactivations. Without this, a root whose
                    # children keep failing forever will be re-picked on
                    # every cooldown expiry, burning API budget on a
                    # project the brainstormer has already concluded is
                    # done. Five feels right: three "last chances" plus a
                    # generous buffer.
                    existing_reactivations = root.get("reactivation_count") or 0
                    if existing_reactivations >= MAX_REACTIVATIONS:
                        # Throttled operator breadcrumb (§57 cheap-fix): this
                        # path runs every iteration for every capped root —
                        # 618486 logged 3 ⏹️ lines per iteration for hours.
                        # The one-time [REACTIVATION_CAP] message + post-mortem
                        # deliberation carry the signal; the console line just
                        # needs to exist occasionally, not every 90 seconds.
                        now_s = time.time()
                        last = _capped_breadcrumb_last.get(root["id"], 0.0)
                        if now_s - last >= CAPPED_BREADCRUMB_INTERVAL_S:
                            _capped_breadcrumb_last[root["id"]] = now_s
                            print(
                                f"⏹️  Root {root['id']} has hit MAX_REACTIVATIONS "
                                f"({MAX_REACTIVATIONS}); leaving it 'done' despite "
                                f"incomplete children. Use `database_query` to inspect. "
                                f"(This line is throttled to one per "
                                f"{CAPPED_BREADCRUMB_INTERVAL_S // 60}m per root.)"
                            )
                        continue
                    # Check 5-minute cooldown to prevent reactivation loops
                    reactivated_at = root.get("reactivated_at")
                    reactivated_time = None
                    if reactivated_at:
                        from datetime import datetime
                        if isinstance(reactivated_at, str):
                            try:
                                reactivated_time = datetime.strptime(reactivated_at, "%Y-%m-%d %H:%M:%S")
                            except ValueError:
                                try:
                                    reactivated_time = datetime.strptime(reactivated_at, "%Y-%m-%d %H:%M:%S.%f")
                                except ValueError:
                                    reactivated_time = None
                        elif isinstance(reactivated_at, datetime):
                            reactivated_time = reactivated_at
                        # (previous code had a duplicate ``elif isinstance(..., datetime)``
                        # branch here — dead code, removed)

                        if reactivated_time:
                            seconds_since = (datetime.utcnow() - reactivated_time).total_seconds()
                            if seconds_since < 300:  # 5 minutes
                                print(f"🔄 Skipping reactivation of {root['id']} — cooldown active ({int(seconds_since)}s < 300s)")
                                continue  # Skip this root, check next
                    
                    self.update_task_status(root["id"], "active")
                    # Update reactivated_at timestamp AND bump the
                    # reactivation counter in one statement so the cap
                    # above actually has something to trip on.
                    with self._get_connection() as conn:
                        conn.execute(
                            "UPDATE tasks "
                            "SET reactivated_at = CURRENT_TIMESTAMP, "
                            "    reactivation_count = COALESCE(reactivation_count, 0) + 1 "
                            "WHERE id = ?",
                            (root["id"],),
                        )
                        conn.commit()
                    self.save_message("system", f"Project reactivated: Root task {root['id']} was marked as done but has incomplete children. Status changed back to active.", root["id"])
                    print(f"⚠️  Reactivated root task {root['id']} — has incomplete children")
                    return self.get_task(root["id"])

        return None

    def _get_goal_priority(self, goal_id: str) -> int:
        """Get a goal's priority. Returns 0 if goal not found."""
        if not goal_id:
            return 0
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT priority FROM goals WHERE id = ?", (goal_id,))
            row = cursor.fetchone()
            return row["priority"] if row else 0

    def get_children(self, parent_id: str) -> list[dict]:
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM tasks WHERE parent_id = ? ORDER BY created_at ASC",
                (parent_id,)
            )
            return [dict(row) for row in cursor.fetchall()]

    def get_scoped_project_state(self, root_id: str) -> list[dict]:
        query = """
            WITH RECURSIVE tree AS (
                SELECT * FROM tasks WHERE id = ?
                UNION ALL
                SELECT t.* FROM tasks t
                JOIN tree ON t.parent_id = tree.id
            )
            SELECT id, parent_id, goal_id, status, domain, goal, success_criteria,
                   reviewer_verdict, result_summary, retry_of, attempt, stuck_iterations, reactivated_at
            FROM tree
            ORDER BY created_at ASC
        """
        with self._get_connection() as conn:
            cursor = conn.execute(query, (root_id,))
            return [dict(row) for row in cursor.fetchall()]

    def get_pending_tasks_with_met_deps(self, root_id: Optional[str] = None) -> list[dict]:
        if root_id:
            tasks = self.get_scoped_project_state(root_id)
            pending = [t for t in tasks if t["status"] == "pending"]
        else:
            with self._get_connection() as conn:
                cursor = conn.execute(
                    "SELECT * FROM tasks WHERE status = 'pending' ORDER BY created_at ASC"
                )
                pending = [dict(row) for row in cursor.fetchall()]

        ready = []
        for task in pending:
            full_task = self.get_task(task["id"])
            deps = json.loads(full_task.get("dependencies") or "[]")
            if not deps:
                ready.append(full_task)
                continue
            all_met = all(
                (dep := self.get_task(dep_id)) and dep["status"] == "done"
                for dep_id in deps
            )
            if all_met:
                ready.append(full_task)

        return ready

    def get_executable_leaf_tasks(self, root_id: str) -> list[dict]:
        all_ready = self.get_pending_tasks_with_met_deps(root_id)
        return [t for t in all_ready if t.get("worker_prompt") and t["worker_prompt"].strip()]

    def partition_leaves_by_staleness(self, leaves: list[dict]) -> tuple[list[dict], list[dict]]:
        """Stale-leaf dispatch gate (§54 candidate 1): split executable leaves
        into (dispatchable, stale_unconfirmed).

        A leaf is dispatchable when it is younger than STALE_LEAF_MAX_AGE_D
        days OR carries a dispatch_confirmed_at stamp (a brainstormer
        confirmation cycle looked at it and said go). Everything else is
        stale-unconfirmed and must not be executed mechanically. Gate
        disabled (STALE_LEAF_MAX_AGE_D <= 0) → everything is dispatchable.
        Unparseable created_at is treated as stale — age unknown is exactly
        the case the gate exists for.
        """
        if STALE_LEAF_MAX_AGE_D <= 0:
            return list(leaves), []
        max_age_s = STALE_LEAF_MAX_AGE_D * 86400
        fresh, stale = [], []
        for t in leaves:
            if t.get("dispatch_confirmed_at"):
                fresh.append(t)
                continue
            try:
                from timeutil import age
                age_s = age(t["created_at"]).total_seconds()
            except Exception:
                age_s = None
            if age_s is not None and age_s <= max_age_s:
                fresh.append(t)
            else:
                stale.append(t)
        return fresh, stale

    def confirm_task_dispatch(self, task_id: str) -> bool:
        """Stamp a stale leaf as dispatch-confirmed (stale-leaf gate).

        Called by the brainstormer's confirm_task_dispatch tool during a
        stale-leaf confirmation cycle. Returns False when the task doesn't
        exist or isn't pending (only pending leaves are gate-relevant).
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                "UPDATE tasks SET dispatch_confirmed_at = CURRENT_TIMESTAMP, "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND status = 'pending'",
                (task_id,),
            )
            conn.commit()
            ok = cur.rowcount > 0
        if ok:
            print(f"[DB] Task {task_id} dispatch confirmed (stale-leaf gate)")
        return ok

    def get_decomposition_tasks(self, root_id: str) -> list[dict]:
        all_ready = self.get_pending_tasks_with_met_deps(root_id)
        return [t for t in all_ready if not t.get("worker_prompt") or not t["worker_prompt"].strip()]

    def has_incomplete_tasks(self, root_id: str) -> bool:
        state = self.get_scoped_project_state(root_id)
        children = [t for t in state if t["id"] != root_id]
        if not children:
            return False
        return any(t["status"] not in ("done", "failed_resolved") for t in children)

    def reset_stale_active_tasks(self):
        """Crash recovery: reset active tasks to pending."""
        query = "UPDATE tasks SET status = 'pending', updated_at = CURRENT_TIMESTAMP WHERE status = 'active'"
        with self._get_connection() as conn:
            cursor = conn.execute(query)
            count = cursor.rowcount
            conn.commit()
        if count > 0:
            print(f"⚠️  Crash recovery: reset {count} stale 'active' task(s) to 'pending'.")
        return count

    def search_tasks(self, search_query: str, limit: int = 10) -> list[dict]:
        clean_query = sanitize_fts_query(search_query)
        if not clean_query:
            return []
        query = """
            SELECT tasks.* FROM tasks
            JOIN tasks_fts ON tasks.rowid = tasks_fts.rowid
            WHERE tasks_fts MATCH ?
            ORDER BY rank
            LIMIT ?
        """
        try:
            with self._get_connection() as conn:
                cursor = conn.execute(query, (clean_query, limit))
                return [dict(row) for row in cursor.fetchall()]
        except Exception as e:
            print(f"⚠️  Task search failed for '{clean_query}': {e}")
            return []

    def increment_stuck_iterations(self, root_id: str):
        """Increment stuck_iterations on a root task. Called when P4 assessment
        produces no new work."""
        print(f"[DEBUG DB] increment_stuck_iterations called for {root_id}")
        with self._get_connection() as conn:
            cursor = conn.execute(
                "UPDATE tasks SET stuck_iterations = stuck_iterations + 1, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (root_id,)
            )
            conn.commit()
            print(f"[DEBUG DB] Rows affected: {cursor.rowcount}")
        # Verify the update
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT stuck_iterations FROM tasks WHERE id = ?",
                (root_id,)
            )
            row = cursor.fetchone()
            if row:
                print(f"[DEBUG DB] stuck_iterations after increment: {row[0]}")
            else:
                print(f"[DEBUG DB] WARNING: Task {root_id} not found!")

    def reset_stuck_iterations(self, root_id: str):
        """Reset stuck_iterations to 0. Called when progress is made."""
        print(f"[DEBUG DB] reset_stuck_iterations called for {root_id}")
        with self._get_connection() as conn:
            cursor = conn.execute(
                "UPDATE tasks SET stuck_iterations = 0, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (root_id,)
            )
            conn.commit()
            print(f"[DEBUG DB] Reset rows affected: {cursor.rowcount}")

    def get_stuck_iterations(self, root_id: str) -> int:
        """Get the current stuck_iterations count for a root task."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT stuck_iterations FROM tasks WHERE id = ?",
                (root_id,)
            )
            row = cursor.fetchone()
            return row[0] if row else 0

    def get_retry_chain(self, task_id: str) -> list[dict]:
        """Get the chain of retry attempts for a task, ordered by attempt."""
        # Find the original task (the one with no retry_of pointing to it)
        task = self.get_task(task_id)
        if not task:
            return []

        # Walk back to the original
        original_id = task_id
        while task and task.get("retry_of"):
            original_id = task["retry_of"]
            task = self.get_task(original_id)

        # Now find all tasks in the chain
        chain = [self.get_task(original_id)]
        with self._get_connection() as conn:
            # Find all retries of the original, and retries of retries
            cursor = conn.execute("""
                WITH RECURSIVE retry_chain AS (
                    SELECT * FROM tasks WHERE id = ?
                    UNION ALL
                    SELECT t.* FROM tasks t
                    JOIN retry_chain rc ON t.retry_of = rc.id
                )
                SELECT * FROM retry_chain ORDER BY attempt ASC
            """, (original_id,))
            return [dict(row) for row in cursor.fetchall()]

    def get_task_trajectory(self, task_id: str) -> Optional[str]:
        """Retrieve just the trajectory_log field for a specific task.
        
        Returns None if task not found or has no trajectory.
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT trajectory_log FROM tasks WHERE id = ?",
                (task_id,)
            )
            row = cursor.fetchone()
            if row is None or row["trajectory_log"] is None:
                return None
            return row["trajectory_log"]

    def get_failed_tasks_with_trajectories(self, limit: int = 10) -> list[dict]:
        """Get failed tasks (status='failed' or 'stuck') that have trajectory logs.
        
        Returns list of dicts with: id, goal, status, created_at, trajectory_preview
        (trajectory_preview is truncated to first 500 chars).
        Ordered by created_at DESC.
        """
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT id, goal, status, created_at, trajectory_log
                FROM tasks
                WHERE status IN ('failed', 'stuck')
                  AND trajectory_log IS NOT NULL
                ORDER BY created_at DESC
                LIMIT ?
            """, (limit,))
            results = []
            for row in cursor.fetchall():
                trajectory = row["trajectory_log"] or ""
                preview = trajectory[:500] + "..." if len(trajectory) > 500 else trajectory
                results.append({
                    "id": row["id"],
                    "goal": row["goal"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "trajectory_preview": preview
                })
            return results

    def get_recent_trajectories(self, limit: int = 10) -> list[dict]:
        """Get recent tasks (any status) that have trajectory logs.
        
        Returns list of dicts with: id, goal, status, created_at, trajectory_preview
        (trajectory_preview is first 500 chars).
        Ordered by created_at DESC.
        """
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT id, goal, status, created_at, trajectory_log
                FROM tasks
                WHERE trajectory_log IS NOT NULL
                ORDER BY created_at DESC
                LIMIT ?
            """, (limit,))
            results = []
            for row in cursor.fetchall():
                trajectory = row["trajectory_log"] or ""
                preview = trajectory[:500] + "..." if len(trajectory) > 500 else trajectory
                results.append({
                    "id": row["id"],
                    "goal": row["goal"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "trajectory_preview": preview
                })
            return results


    def get_other_projects_summary(self, exclude_root_id: Optional[str] = None) -> list[dict]:
        """Get one-line summaries of all non-current root tasks for the brainstormer."""
        query = """
            SELECT id, goal, status, goal_id, stuck_iterations, reactivated_at
            FROM tasks
            WHERE parent_id IS NULL
              AND status IN ('active', 'pending', 'paused', 'awaiting_human')
        """
        params = []
        if exclude_root_id:
            query += " AND id != ?"
            params.append(exclude_root_id)
        query += " ORDER BY created_at DESC"
        with self._get_connection() as conn:
            cursor = conn.execute(query, params)
            return [dict(row) for row in cursor.fetchall()]

    # =====================================================================
    # MESSAGE METHODS (existing, unchanged)
    # =====================================================================

    def save_message(self, sender: str, content: str, task_id: Optional[str] = None):
        if sender == "system":
            if self._is_recent_duplicate(content):
                return
        query = "INSERT INTO messages (sender, content, task_id) VALUES (?, ?, ?)"
        with self._get_connection() as conn:
            conn.execute(query, (sender, content, task_id))
            conn.commit()

    def _is_recent_duplicate(self, content: str, lookback: int = 5) -> bool:
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT content FROM messages WHERE sender = 'system' ORDER BY created_at DESC LIMIT ?",
                (lookback,)
            )
            recent = [row["content"] for row in cursor.fetchall()]
            return content in recent

    def get_unread_messages(self) -> list[dict]:
        # Only real incoming messages from Jason count as "unread". The
        # system saves all of its OWN outgoing notices/replies as
        # sender='system' with read=0 (handler.py replies, the startup
        # banner, "Project reactivated…" notices, etc.). Including 'system'
        # here fed those back as phantom input: every cycle the pipeline
        # emitted a system message, which the next cycle picked up as
        # "unread", re-triggered a brainstormer cycle, and rendered under
        # the "New messages from Jason" heading — a self-sustaining loop
        # that made the brainstormer burn whole invocations hunting for a
        # Jason request that didn't exist.
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM messages WHERE read = 0 AND sender = 'jason' ORDER BY created_at ASC"
            )
            messages = [dict(row) for row in cursor.fetchall()]

            if messages:
                ids = [str(m['id']) for m in messages]
                placeholders = ','.join('?' * len(ids))
                conn.execute(
                    f"UPDATE messages SET read = 1 WHERE id IN ({placeholders})", ids
                )
                conn.commit()

            return messages

    def get_recent_messages(self, limit: int = 5) -> list[dict]:
        """Get recent messages for conversation context.
        Default reduced from 50 to 5 — older context comes from memory_entries now."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM messages ORDER BY created_at DESC LIMIT ?",
                (limit,)
            )
            messages = [dict(row) for row in cursor.fetchall()]
            return messages[::-1]

    def get_last_message_time(self, sender: Optional[str] = None) -> Optional[str]:
        """Return the created_at of the most recent message, or None if none.

        Work-timing foundation (message/work-timing spec §4 Layer 3): the
        "time since Jason was last messaged" signal is the max created_at where
        sender='system' (the system's outgoing replies). Pass sender=None for
        the latest message regardless of sender.
        """
        with self._get_connection() as conn:
            if sender:
                cursor = conn.execute(
                    "SELECT MAX(created_at) AS ts FROM messages WHERE sender = ?",
                    (sender,),
                )
            else:
                cursor = conn.execute("SELECT MAX(created_at) AS ts FROM messages")
            row = cursor.fetchone()
        return row["ts"] if row and row["ts"] else None

    # -- Forensic matrix-history search/read (briefing §5.5 #8) --
    # Last-resort fallback for when the consolidator/retrieval pipeline
    # missed something Jason told the system. Scoped to sender='jason' so
    # results are what Jason said, not what the system said back.

    def search_jason_messages(self, query: str, limit: int = 20) -> list[dict]:
        """FTS5 search over Jason's incoming messages. Returns id +
        created_at + a snippet (no full content — caller follows up with
        read_jason_message for the full text in conversational context).
        """
        clean_query = sanitize_fts_query(query)
        if not clean_query:
            return []
        sql = """
            SELECT m.id, m.created_at, m.read,
                   snippet(messages_fts, 0, '[', ']', ' … ', 12) AS snippet,
                   rank
            FROM messages m
            JOIN messages_fts ON m.rowid = messages_fts.rowid
            WHERE messages_fts MATCH ? AND m.sender = 'jason'
            ORDER BY rank
            LIMIT ?
        """
        try:
            with self._get_connection() as conn:
                cursor = conn.execute(sql, (clean_query, limit))
                return [dict(row) for row in cursor.fetchall()]
        except Exception as e:
            print(f"⚠️  Jason-message search failed for '{clean_query}': {e}")
            return []

    def read_jason_message(self, message_id: int, context_window: int = 2) -> Optional[dict]:
        """Return one message by id plus the ±N surrounding messages
        (any sender) so the caller can read it in conversational context,
        not in isolation. Returns None if message_id doesn't exist.
        """
        # Cap context_window so a runaway argument can't pull the whole
        # log into a brainstormer observation.
        context_window = max(0, min(context_window, 5))
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,))
            row = cursor.fetchone()
            if not row:
                return None
            target = dict(row)
            before: list[dict] = []
            after: list[dict] = []
            if context_window > 0:
                cursor = conn.execute(
                    "SELECT * FROM messages WHERE id < ? ORDER BY id DESC LIMIT ?",
                    (message_id, context_window),
                )
                before = [dict(r) for r in cursor.fetchall()][::-1]
                cursor = conn.execute(
                    "SELECT * FROM messages WHERE id > ? ORDER BY id ASC LIMIT ?",
                    (message_id, context_window),
                )
                after = [dict(r) for r in cursor.fetchall()]
            return {"target": target, "before": before, "after": after}

    # =====================================================================
    # GOAL METHODS (new in v2.3)
    # =====================================================================

    def create_goal(
        self,
        goal_id: str,
        description: str,
        priority: int = 0,
        edges: Optional[list[dict]] = None,
        created_by_cycle_id: Optional[str] = None,
        kind: Optional[str] = None,
        done_condition=None,
    ) -> dict:
        """Create a goal node and optionally add edges.

        Args:
            goal_id: Unique goal identifier
            description: What this goal represents
            priority: Higher = more important (default 0)
            edges: List of {"to_goal": "id", "relation": "contributes_to|requires|related"}
            created_by_cycle_id: Optional cycle_id provenance stamp; set by
                the structural-cycle set_goal tool so post-boot inspection
                can query "show me everything cycle X created" with one
                WHERE clause. NULL for everything else.
            kind: GROUNDING typology — 'destination' (closable, gated on
                evidence) or 'direction' (standing, never closable). None =
                untyped; the done-gate treats untyped as destination. The
                creation-side forcing function lives at the tool/handler
                layer, not here — seed scripts and tests may create untyped.
            done_condition: a destination's declared observables — dict or
                JSON string with any of files/tables/min_done_tasks. Stored
                verbatim (dicts serialized); verify_goal_completion reads it.
        """
        if kind not in (None, "destination", "direction"):
            raise ValueError(
                f"create_goal: invalid kind {kind!r} — use 'destination', "
                f"'direction', or None (untyped)."
            )
        if isinstance(done_condition, dict):
            done_condition = json.dumps(done_condition)
        elif done_condition is not None and not isinstance(done_condition, str):
            raise ValueError(
                "create_goal: done_condition must be a dict, JSON string, or None"
            )
        # iteration_at_creation is stamped from system_state.main_loop_iteration
        # so the consolidator's drift detector (§1g item 5) can compute
        # cycles_since_creation later. NULL is tolerated downstream.
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO goals (id, description, priority,
                                       iteration_at_creation, created_by_cycle_id,
                                       kind, done_condition)
                   VALUES (?, ?, ?,
                       (SELECT CAST(value AS INTEGER) FROM system_state
                        WHERE key = 'main_loop_iteration'),
                       ?, ?, ?)""",
                (goal_id, description, priority, created_by_cycle_id,
                 kind, done_condition)
            )
            conn.commit()
        if created_by_cycle_id:
            print(f"[DB] Created goal {goal_id} (cycle {created_by_cycle_id}): {description[:60]}")
        else:
            print(f"[DB] Created goal {goal_id}: {description[:60]}")

        if edges:
            for edge in edges:
                self.add_goal_edge(goal_id, edge["to_goal"], edge["relation"])

        return self.get_goal(goal_id)

    def get_goal(self, goal_id: str) -> Optional[dict]:
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT * FROM goals WHERE id = ?", (goal_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def _table_exists(self, name: str) -> bool:
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                (name,),
            ).fetchone()
            return row is not None

    def _goal_deliverable_signal(self, goal_id: str) -> dict:
        """Ground-truth ladder rung 2 (GROUNDING_SPEC §3): does this goal have a
        deliverable the agent didn't just assert? Counts done descendant tasks
        (by goal_id) and done child goals (contributes_to edges). Cheap,
        mechanical, and false for exactly the run-618486 phantom-completion
        shape (goals marked done over an empty / all-failed task tree)."""
        with self._get_connection() as conn:
            done_tasks = conn.execute(
                "SELECT COUNT(*) AS c FROM tasks WHERE goal_id = ? AND status = 'done'",
                (goal_id,),
            ).fetchone()["c"]
            total_tasks = conn.execute(
                "SELECT COUNT(*) AS c FROM tasks WHERE goal_id = ?",
                (goal_id,),
            ).fetchone()["c"]
            done_child_goals = conn.execute(
                """SELECT COUNT(*) AS c FROM goal_edges e
                   JOIN goals g ON g.id = e.from_goal
                   WHERE e.to_goal = ? AND e.relation = 'contributes_to'
                     AND g.status = 'done'""",
                (goal_id,),
            ).fetchone()["c"]
            total_child_goals = conn.execute(
                """SELECT COUNT(*) AS c FROM goal_edges e
                   WHERE e.to_goal = ? AND e.relation = 'contributes_to'""",
                (goal_id,),
            ).fetchone()["c"]
        return {
            "done_tasks": done_tasks,
            "total_tasks": total_tasks,
            "done_child_goals": done_child_goals,
            "total_child_goals": total_child_goals,
        }

    def verify_goal_completion(self, goal_id: str) -> dict:
        """Non-mutating verdict on whether a goal may be marked 'done'
        (GROUNDING_SPEC Part 1). Anchors on observables the agent can't author
        (Law 1); the caller gates the write on it (Law 2). Returns
        ``{"ok", "kind", "verified", "reason", "evidence"}``.

        - A **direction** is tracked, never completed → never ok.
        - A **destination** with a declared ``done_condition`` verifies against it
          (declared files exist / tables exist / min_done_tasks met).
        - A **destination** with no usable done_condition falls back to the
          baseline deliverable signal (≥1 done descendant task or done child
          goal). No deliverable → the phantom-completion signature → not ok.
        """
        goal = self.get_goal(goal_id)
        if goal is None:
            return {"ok": False, "kind": None, "verified": 0,
                    "reason": f"no goal with id {goal_id}", "evidence": {}}
        kind = (goal.get("kind") or "destination")
        if kind == "direction":
            return {"ok": False, "kind": "direction", "verified": 0,
                    "reason": ("directions are tracked, never completed — this "
                               "goal is not closable (GROUNDING_SPEC §4)"),
                    "evidence": {}}

        ev: dict = {}
        dc_raw = goal.get("done_condition")
        if dc_raw:
            try:
                dc = json.loads(dc_raw)
            except Exception:
                dc = {}
            passed, failed = [], []
            for path in (dc.get("files") or []):
                (passed if os.path.exists(path) else failed).append(f"file:{path}")
            for tbl in (dc.get("tables") or []):
                (passed if self._table_exists(tbl) else failed).append(f"table:{tbl}")
            min_done = dc.get("min_done_tasks")
            if isinstance(min_done, int):
                n = self._goal_deliverable_signal(goal_id)["done_tasks"]
                (passed if n >= min_done else failed).append(
                    f"done_tasks {n}/{min_done}")
            if passed or failed:
                ev = {"done_condition": dc, "passed": passed, "failed": failed}
                if failed:
                    return {"ok": False, "kind": "destination", "verified": 0,
                            "reason": ("declared done_condition not satisfied: "
                                       + "; ".join(failed)),
                            "evidence": ev}
                return {"ok": True, "kind": "destination", "verified": 1,
                        "reason": "done_condition satisfied", "evidence": ev}
            # done_condition present but empty/unrecognized → fall to baseline.

        sig = self._goal_deliverable_signal(goal_id)
        ev.update(sig)
        if sig["done_tasks"] > 0 or sig["done_child_goals"] > 0:
            return {"ok": True, "kind": "destination", "verified": 0,
                    "reason": (f"baseline deliverable present "
                               f"({sig['done_tasks']} done task(s), "
                               f"{sig['done_child_goals']} done child goal(s)); "
                               f"no declared done_condition to verify against"),
                    "evidence": ev}
        return {"ok": False, "kind": "destination", "verified": 0,
                "reason": ("no deliverable — this destination has no done "
                           "descendant task and no done child goal, and declared "
                           "no done_condition: the phantom-completion signature "
                           "(GROUNDING_SPEC §1)"),
                "evidence": ev}

    def update_goal_status(self, goal_id: str, status: str, evidence=None,
                           force: bool = False):
        """Update a goal's status.

        Every transition except ``'done'`` behaves exactly as before and returns
        None. The ``'done'`` transition is gated (GROUNDING_SPEC Part 1): the
        close is refused unless it verifies (or ``force=True``, or the gate is
        off). On the ``'done'`` path this returns the verdict dict — with
        ``blocked=True`` when refused — so the two mark_goal_done call sites can
        surface *why* to the brainstormer instead of silently reporting success.
        The env knob ``LEVIATHAN_DONE_GATE`` (enforce|warn|off) tunes it.
        """
        if status != "done":
            with self._get_connection() as conn:
                conn.execute(
                    "UPDATE goals SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (status, goal_id)
                )
                conn.commit()
            return None

        verdict = self.verify_goal_completion(goal_id)
        mode = DONE_GATE_MODE
        allow = verdict["ok"] or force or mode == "off"
        if not allow and mode == "warn":
            allow = True
            verdict = {**verdict, "warned": True}
            print(f"⚠️  [DONE_GATE:warn] would refuse {goal_id} done: {verdict['reason']}")
        if not allow:
            print(f"⛔ [DONE_GATE] refused to mark {goal_id} done: {verdict['reason']}")
            refusals, delib_id = self._note_done_refusal(goal_id, verdict["reason"])
            return {**verdict, "ok": False, "blocked": True,
                    "refusal_count": refusals,
                    "post_mortem_deliberation_id": delib_id}

        verified = 1 if verdict.get("verified") else 0
        ev = dict(verdict.get("evidence") or {})
        if evidence:
            # Caller-attached proof (Law 4: every claim carries its evidence).
            ev["provided"] = evidence
        if not verdict["ok"]:
            # An ungrounded close let through by force / warn / off: record why,
            # and never claim it was verified.
            verified = 0
            ev["ungrounded"] = {"forced": bool(force), "gate_mode": mode,
                                "reason": verdict.get("reason")}
        completion_evidence = json.dumps(ev)[:4000]
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE goals SET status = 'done', verified = ?, "
                "completion_evidence = ?, done_refusal_count = 0, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (verified, completion_evidence, goal_id),
            )
            conn.commit()
        return {**verdict, "ok": True, "blocked": False, "verified": verified}

    def _note_done_refusal(self, goal_id: str, reason: str):
        """GROUNDING Part 3 minimal core: count a done-gate refusal and, at
        DONE_GATE_DELIB_AFTER consecutive refusals, open the exit lane — a
        dedup-guarded post-mortem deliberation (same pattern and dedup anchor
        discipline as the consolidator's ``_surface_capped_roots``) plus a
        ``[DONE_GATE]`` chronicle message. Returns
        ``(refusal_count, deliberation_id_or_None)``. Never raises — the
        refusal verdict must reach the caller even if the bookkeeping fails.
        """
        try:
            with self._get_connection() as conn:
                conn.execute(
                    "UPDATE goals SET done_refusal_count = "
                    "COALESCE(done_refusal_count, 0) + 1, "
                    "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (goal_id,),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT done_refusal_count FROM goals WHERE id = ?",
                    (goal_id,),
                ).fetchone()
            refusals = row["done_refusal_count"] if row else 1
        except Exception as e:
            print(f"⚠️  done-refusal bookkeeping failed (non-fatal): {e}")
            return 1, None

        if refusals < DONE_GATE_DELIB_AFTER:
            return refusals, None

        title = f"Refused-close post-mortem: {goal_id}"
        try:
            if self.deliberation_exists_with_title(title):
                return refusals, None
            goal = self.get_goal(goal_id)
            desc = (goal.get("description") or "")[:200] if goal else ""
            question = (
                f"Goal {goal_id} ('{desc}') has now had {refusals} 'done' "
                f"closes refused by the done-gate. Latest refusal reason: "
                f"{reason}. A goal that cannot close and has no work moving "
                f"under it must not sit active forever. Decide its fate: "
                f"(a) do the missing work so a real deliverable exists, "
                f"(b) declare an honest done_condition (files/tables/"
                f"min_done_tasks) and build to it, (c) re-scope or merge the "
                f"goal so it matches where the work actually lives, "
                f"(d) if Jason put this work on hold, PAUSE the goal — that "
                f"is the honest flag-silencer, or (e) surface it to Jason "
                f"with a recommendation. Conclude with a report."
            )
            delib_id = self.create_deliberation(
                title=title, question=question, goal_id=goal_id,
            )
            self.save_message(
                "system",
                f"[DONE_GATE] Goal {goal_id} has had {refusals} ungrounded "
                f"'done' closes refused ({reason}). Post-mortem deliberation "
                f"{delib_id} opened to decide its fate — work / re-scope / "
                f"pause / escalate.",
            )
            print(f"🧭 Done-gate opened refused-close post-mortem for "
                  f"{goal_id} → {delib_id}")
            return refusals, delib_id
        except Exception as e:
            print(f"⚠️  refused-close deliberation open failed (non-fatal): {e}")
            return refusals, None

    def increment_goal_failure_count(self, goal_id: str, reason: str):
        """Gen-2 failure tracking: mark a goal as failed and record the
        reason. Never raises — failure bookkeeping must not crash the path
        it is recording.
        """
        try:
            with self._get_connection() as conn:
                conn.execute(
                    "UPDATE goals SET failure_state = 'failed', "
                    "last_failure_reason = ?, "
                    "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (reason, goal_id),
                )
                conn.commit()
        except Exception as e:
            print(f"⚠️  failure-tracking write failed (non-fatal): {e}")
            return None

    def get_goal_failure_stats(self, goal_id: str) -> dict:
        """Gen-2 failure tracking: read a goal's failure state. Returns a
        dict with keys failure_state, last_failure_reason,
        recovery_attempt_count, last_recovery_at ({} if the goal is unknown
        or the read fails). Never raises.
        """
        try:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT failure_state, last_failure_reason, "
                    "recovery_attempt_count, last_recovery_at "
                    "FROM goals WHERE id = ?",
                    (goal_id,),
                ).fetchone()
            if not row:
                return {}
            return {
                "failure_state": row["failure_state"],
                "last_failure_reason": row["last_failure_reason"],
                "recovery_attempt_count": row["recovery_attempt_count"],
                "last_recovery_at": row["last_recovery_at"],
            }
        except Exception as e:
            print(f"⚠️  failure-tracking read failed (non-fatal): {e}")
            return {}

    def reset_goal_failure(self, goal_id: str):
        """Gen-2 failure tracking: clear a goal's failure state and zero its
        recovery bookkeeping (called when recovery succeeds). Never raises.
        """
        try:
            with self._get_connection() as conn:
                conn.execute(
                    "UPDATE goals SET failure_state = NULL, "
                    "last_failure_reason = NULL, "
                    "recovery_attempt_count = 0, last_recovery_at = NULL, "
                    "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (goal_id,),
                )
                conn.commit()
        except Exception as e:
            print(f"⚠️  failure-tracking write failed (non-fatal): {e}")
            return None

    def reclassify_goal_kind(self, goal_id: str, to_kind: str, reason: str,
                             evidence: Optional[str] = None,
                             source: str = "jason_cli",
                             done_condition=None,
                             dry_run: bool = False) -> dict:
        """The ONLY sanctioned writer of goals.kind (KIND_RECLASSIFICATION_SPEC
        §4). Every write — first typing included — records a transition row:
        who, why, on what evidence, from what to what.

        Invariants (checked here, at the actuator — Law 2):
        - no-op (to_kind == current kind) and unknown goals are refused;
        - direction→destination requires a parseable ``done_condition``
          argument (creation-gate parity: a destination minted by
          reclassification must not dodge the §7 forcing function);
        - reclassifying a 'done' goal to direction is refused (a closed
          destination is history; directions are never done — reopening is
          a different, existing path);
        - the deliberation-conclusion source is disabled by
          ``LEVIATHAN_KIND_RECLASS=off`` (panic knob; CLI/backfill unaffected).

        The transition row, the kind update, and the wrong-lane drift-flag
        sweep happen in ONE transaction — no window where a fresh direction
        still carries dispatchable stalled/orphan flags (§4 point 5).

        Returns a verdict dict: ``{"ok", "error", "goal_id", "from_kind",
        "to_kind", "source", "swept_flags", "transition_id", "dry_run"}``.
        Judgment refusals come back as ok=False dicts (callers surface them);
        caller contract violations (invalid kind/source, empty reason) raise
        ValueError. ``dry_run=True`` runs every check and reports the verdict
        without writing, printing, or chronicling.
        """
        if to_kind not in ("destination", "direction"):
            raise ValueError(
                f"reclassify_goal_kind: invalid to_kind {to_kind!r} — use "
                f"'destination' or 'direction'."
            )
        if not (reason or "").strip():
            raise ValueError(
                "reclassify_goal_kind: reason is required — the WHY is the "
                "point of the transition record (spec §3)."
            )
        source = (source or "").strip()
        if not (source in ("jason_cli", "backfill_rule")
                or (source.startswith("deliberation:")
                    and len(source) > len("deliberation:"))):
            raise ValueError(
                f"reclassify_goal_kind: invalid source {source!r} — use "
                f"'jason_cli', 'backfill_rule', or 'deliberation:<delib_id>'."
            )
        reason = reason.strip()

        def _refuse(err: str) -> dict:
            if not dry_run:
                print(f"⛔ [KIND_RECLASS] refused {goal_id} → {to_kind} "
                      f"(source={source}): {err}")
            return {"ok": False, "error": err, "goal_id": goal_id,
                    "from_kind": None, "to_kind": to_kind, "source": source,
                    "swept_flags": [], "transition_id": None,
                    "dry_run": dry_run}

        if source.startswith("deliberation:") and not kind_reclass_enabled():
            return _refuse(
                "LEVIATHAN_KIND_RECLASS=off — the deliberation-conclusion "
                "write path is disabled (panic knob, spec §5). The report "
                "stands; Jason can apply it via backfill_goal_kind.py "
                "--reclassify."
            )

        goal = self.get_goal(goal_id)
        if goal is None:
            return _refuse(f"no goal with id {goal_id}")
        from_kind = goal.get("kind")
        if from_kind == to_kind:
            return _refuse(
                f"no-op: kind is already {to_kind!r}. A reclassification is "
                f"a change of judgment; re-recording the same judgment adds "
                f"nothing."
            )

        dc = None
        if done_condition is not None:
            if to_kind != "destination":
                return _refuse(
                    "done_condition only applies when reclassifying TO "
                    "destination — a direction declares no closing "
                    "observable."
                )
            try:
                dc = parse_done_condition(done_condition)
            except ValueError as e:
                return _refuse(str(e))
        if from_kind == "direction" and to_kind == "destination" and dc is None:
            return _refuse(
                "direction→destination requires a parseable done_condition "
                "(creation-gate parity, spec §4: a destination minted by "
                "reclassification must declare its observable — any of "
                '"files"/"tables"/"min_done_tasks" — not dodge the forcing '
                "function)."
            )
        if to_kind == "direction" and goal.get("status") == "done":
            return _refuse(
                "goal is 'done' — a closed goal is history and a direction "
                "is never closable; retyping it to direction would falsify "
                "the close. Reopening is a different, existing path (spec §4)."
            )

        # Which standing flags are now the wrong lane (the same clearing the
        # Part 2 consolidator pass does, but synchronous)?
        wrong_lane = (("aspirational_orphan", "stalled_subtree")
                      if to_kind == "direction"
                      else ("direction_unserved",))
        swept = [f["flag_type"] for f in self.get_drift_flags(goal_id)
                 if f["flag_type"] in wrong_lane]

        if dry_run:
            return {"ok": True, "error": None, "goal_id": goal_id,
                    "from_kind": from_kind, "to_kind": to_kind,
                    "source": source, "swept_flags": swept,
                    "transition_id": None, "dry_run": True}

        with self._get_connection() as conn:
            cur = conn.execute(
                """INSERT INTO goal_kind_transitions
                       (goal_id, from_kind, to_kind, reason, evidence, source)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (goal_id, from_kind, to_kind, reason,
                 (evidence[:4000] if evidence else None), source),
            )
            transition_id = cur.lastrowid
            if dc is not None:
                conn.execute(
                    "UPDATE goals SET kind = ?, done_condition = ?, "
                    "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (to_kind, json.dumps(dc), goal_id),
                )
            else:
                # destination→direction keeps done_condition — inert, for
                # the record (spec §4 point 3).
                conn.execute(
                    "UPDATE goals SET kind = ?, "
                    "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (to_kind, goal_id),
                )
            if swept:
                conn.execute(
                    "DELETE FROM goal_drift_flags WHERE goal_id = ? "
                    "AND flag_type IN (%s)"
                    % ",".join("?" * len(wrong_lane)),
                    (goal_id, *wrong_lane),
                )
            conn.commit()

        line = (f"[KIND_RECLASS] {goal_id}: {from_kind or 'NULL'} → {to_kind} "
                f"(source={source}) — {reason[:160]}"
                + (f" | swept wrong-lane flags: {', '.join(swept)}"
                   if swept else ""))
        print(f"🔀 {line}")
        self.save_message("system", line)
        return {"ok": True, "error": None, "goal_id": goal_id,
                "from_kind": from_kind, "to_kind": to_kind, "source": source,
                "swept_flags": swept, "transition_id": transition_id,
                "dry_run": False}

    def get_goal_kind_transitions(self, goal_id: str) -> list[dict]:
        """A goal's kind history, oldest first (the record of changing one's
        mind — the valuable part, spec §2)."""
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT * FROM goal_kind_transitions WHERE goal_id = ? "
                "ORDER BY id ASC",
                (goal_id,),
            )
            return [dict(row) for row in cur.fetchall()]

    def update_goal_description(self, goal_id: str, description: str):
        # No sentinel guard here: editing the description is cosmetic
        # (routing is by id, not description), so it's safe even on the
        # sentinel. delete_goal and bulk_reassign_tasks still refuse
        # the sentinel where it actually matters.
        with self._get_connection() as conn:
            cur = conn.execute(
                "UPDATE goals SET description = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (description, goal_id)
            )
            if cur.rowcount == 0:
                raise ValueError(f"No goal found with id {goal_id}")
            conn.commit()
        print(f"[DB] Updated goal {goal_id} description: {description[:60]}")

    def update_goal_priority(self, goal_id: str, priority: int):
        # Live re-prioritization of an existing goal. Priority feeds
        # get_active_root_task()'s project-selection sort (higher wins) and
        # the structural-cycle ordering in get_goals_needing_decomposition /
        # get_drift_flagged_goals. No sentinel guard: re-prioritizing is
        # non-destructive and routing is by id, not priority.
        with self._get_connection() as conn:
            cur = conn.execute(
                "UPDATE goals SET priority = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (int(priority), goal_id)
            )
            if cur.rowcount == 0:
                raise ValueError(f"No goal found with id {goal_id}")
            conn.commit()
        print(f"[DB] Updated goal {goal_id} priority -> {priority}")

    def bulk_reassign_tasks(self, from_goal: str, to_goal: str) -> int:
        """Move every task on from_goal to to_goal. Returns rows affected."""
        if from_goal == to_goal:
            return 0
        if to_goal == MIGRATION_DEFAULT_GOAL_ID:
            raise ValueError("Refusing to reassign tasks to the sentinel goal")
        with self._get_connection() as conn:
            cur = conn.execute("SELECT 1 FROM goals WHERE id = ?", (to_goal,))
            if cur.fetchone() is None:
                raise ValueError(f"Target goal {to_goal} does not exist")
            cur = conn.execute(
                "UPDATE tasks SET goal_id = ? WHERE goal_id = ?",
                (to_goal, from_goal),
            )
            conn.commit()
            count = cur.rowcount
        if count:
            print(f"[DB] Reassigned {count} tasks from {from_goal} -> {to_goal}")
        return count

    def delete_goal(self, goal_id: str, force: bool = False) -> None:
        """Delete a goal. Refuses if any task still references it (unless force).
        Removes all incident edges either way."""
        if goal_id == MIGRATION_DEFAULT_GOAL_ID:
            raise ValueError("Refusing to delete the sentinel goal")
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT COUNT(*) AS n FROM tasks WHERE goal_id = ?", (goal_id,)
            )
            n_tasks = cur.fetchone()["n"]
            if n_tasks and not force:
                raise ValueError(
                    f"Cannot delete goal {goal_id}: {n_tasks} tasks still reference it"
                )
            conn.execute(
                "DELETE FROM goal_edges WHERE from_goal = ? OR to_goal = ?",
                (goal_id, goal_id),
            )
            conn.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
            conn.commit()
        print(f"[DB] Deleted goal {goal_id} (tasks reassigned: {n_tasks if force else 0})")

    def count_tasks_per_goal(self) -> dict[str, int]:
        """Return {goal_id: task_count} for every goal that has tasks."""
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT goal_id, COUNT(*) AS n FROM tasks "
                "WHERE goal_id IS NOT NULL GROUP BY goal_id"
            )
            return {r["goal_id"]: r["n"] for r in cur.fetchall()}

    def add_goal_edge(self, from_goal: str, to_goal: str, relation: str):
        """Add a directed edge between goals. Checks for cycles before inserting."""
        if from_goal == to_goal:
            raise ValueError("Cannot create self-edge on a goal")

        # Cycle check: can to_goal already reach from_goal?
        if self._goal_can_reach(to_goal, from_goal):
            raise ValueError(
                f"Adding edge {from_goal} → {to_goal} would create a cycle"
            )

        with self._get_connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO goal_edges (from_goal, to_goal, relation) VALUES (?, ?, ?)",
                (from_goal, to_goal, relation)
            )
            conn.commit()
        print(f"[DB] Goal edge: {from_goal} --{relation}--> {to_goal}")

    def _goal_can_reach(self, start_id: str, target_id: str) -> bool:
        """Check if start_id can reach target_id via existing edges. Used for cycle detection."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                WITH RECURSIVE reachable AS (
                    SELECT to_goal FROM goal_edges WHERE from_goal = ?
                    UNION
                    SELECT e.to_goal FROM goal_edges e
                    JOIN reachable r ON e.from_goal = r.to_goal
                )
                SELECT 1 FROM reachable WHERE to_goal = ? LIMIT 1
            """, (start_id, target_id))
            return cursor.fetchone() is not None

    def get_goal_neighborhood(self, goal_id: str, max_hops: int = 3) -> dict:
        """Get the goal DAG neighborhood around a goal.

        Returns {"goals": [...], "edges": [...]} containing all goals and edges
        within max_hops of the given goal (expanding in both directions).
        """
        with self._get_connection() as conn:
            # Expand outward from goal_id via all edges, both directions
            cursor = conn.execute("""
                WITH RECURSIVE neighborhood(id, depth) AS (
                    SELECT ?, 0
                    UNION
                    SELECT e.to_goal, n.depth + 1
                    FROM goal_edges e JOIN neighborhood n ON e.from_goal = n.id
                    WHERE n.depth < ?
                    UNION
                    SELECT e.from_goal, n.depth + 1
                    FROM goal_edges e JOIN neighborhood n ON e.to_goal = n.id
                    WHERE n.depth < ?
                )
                SELECT DISTINCT g.* FROM goals g
                JOIN neighborhood n ON g.id = n.id
            """, (goal_id, max_hops, max_hops))
            goals = [dict(row) for row in cursor.fetchall()]

            goal_ids = [g["id"] for g in goals]
            if not goal_ids:
                return {"goals": [], "edges": []}

            placeholders = ','.join('?' * len(goal_ids))
            cursor = conn.execute(f"""
                SELECT * FROM goal_edges
                WHERE from_goal IN ({placeholders}) AND to_goal IN ({placeholders})
            """, goal_ids + goal_ids)
            edges = [dict(row) for row in cursor.fetchall()]

        return {"goals": goals, "edges": edges}

    def get_full_dag(self) -> dict:
        """Return the entire goal DAG.

        Result shape matches `get_goal_neighborhood`:
        {"goals": [...], "edges": [...]}. Excludes the `related` edge type
        (retiring per §19; already excluded from lineage walks and
        actionable-goals queries). Used by structural-mode context
        rendering, which needs the full forest rather than a hop-bounded
        neighborhood.
        """
        with self._get_connection() as conn:
            goals = [dict(row) for row in conn.execute("SELECT * FROM goals").fetchall()]
            edges = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM goal_edges WHERE relation IN ('contributes_to', 'requires')"
                ).fetchall()
            ]
        return {"goals": goals, "edges": edges}

    def get_goal_lineage(self, goal_id: str, max_hops: int = 4) -> set:
        """Return {goal_id} ∪ goals reachable outward via contributes_to/requires.

        Used for goal-scoped memory retrieval: a memory tagged with any goal
        in the lineage of the current task's goal is considered in-scope.
        Excludes 'related' edges because 'related' is thematic, not a
        structural ancestor relation. ``max_hops`` prevents runaway walks
        on dense graphs; 4 is enough for any sane project tree.
        """
        if not goal_id:
            return set()
        lineage = {goal_id}
        with self._get_connection() as conn:
            cursor = conn.execute("""
                WITH RECURSIVE lineage(id, depth) AS (
                    SELECT ?, 0
                    UNION
                    SELECT e.to_goal, l.depth + 1
                    FROM goal_edges e JOIN lineage l ON e.from_goal = l.id
                    WHERE e.relation IN ('contributes_to', 'requires')
                      AND l.depth < ?
                )
                SELECT DISTINCT id FROM lineage
            """, (goal_id, max_hops))
            for row in cursor.fetchall():
                lineage.add(row["id"])
        return lineage

    def get_actionable_goals(self) -> list[dict]:
        """Get goals that are active and have all 'requires' dependencies met."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT g.* FROM goals g
                WHERE g.status = 'active'
                AND NOT EXISTS (
                    SELECT 1 FROM goal_edges e
                    JOIN goals dep ON dep.id = e.to_goal
                    WHERE e.from_goal = g.id
                      AND e.relation = 'requires'
                      AND dep.status != 'done'
                )
                ORDER BY g.priority DESC
            """)
            return [dict(row) for row in cursor.fetchall()]

    def get_projects_for_goal(self, goal_id: str) -> list[dict]:
        """Get all root tasks (projects) linked to a goal."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM tasks WHERE parent_id IS NULL AND goal_id = ? ORDER BY created_at DESC",
                (goal_id,)
            )
            return [dict(row) for row in cursor.fetchall()]

    # =====================================================================
    # DECOMPOSITION STATUS + CLAIM HEARTBEAT (Stage 1 §1g construction slice)
    #
    # The recursive-decomposition flag. A goal with decomposition_status
    # 'needed' is the highest-priority semantic trigger for the next
    # structural-mode brainstormer cycle (see briefing §1g item 3-4). The
    # claim heartbeat exists so a structural cycle that dies mid-decompose
    # has its claim time out and the goal reverts to 'needed', and the next
    # cycle picks it up cleanly.
    #
    # Stage 1 runs at most one structural cycle at a time (§16.7), so the
    # claim primitive's load-bearing job here is crash-recovery and
    # re-entrancy safety, not concurrency. Same primitive supports parallel
    # structural cycles when 1f-style parallelism lands, with no schema
    # change.
    # =====================================================================

    # 2h: longer than the 60-90 min K2.6 structural cycle that §1g calls
    # out, short enough that a crashed claim recovers within a couple of
    # main-loop iterations. Callers can override.
    DECOMPOSITION_CLAIM_TIMEOUT_SECONDS = 7200

    def set_decomposition_status(
        self, goal_id: str, status: Optional[str]
    ) -> None:
        """Set a goal's decomposition_status outside the claim machinery.

        Used for the brainstormer marking a freshly-created child goal as
        'needed', or for explicit termination back to 'satisfied' / 'failed'
        / NULL on goals that aren't currently claimed. Refuses to set
        'in_progress' here (that transition is claim_decomposition's job),
        and refuses to overwrite an in-progress claim (release_decomposition
        is the right path).

        Pass status=None to clear the flag.
        """
        if status not in (None, "needed", "satisfied", "failed"):
            raise ValueError(
                f"set_decomposition_status: invalid status {status!r}. "
                f"Use claim_decomposition for 'in_progress'; allowed values "
                f"here are None, 'needed', 'satisfied', 'failed'."
            )
        # GROUNDING Part 1 sibling gate (spec §8 Part 1 named this actuator;
        # the first ship covered only update_goal_status — closing the gap
        # here finishes §55 item 2's 'satisfied'-vs-'built' split at the
        # decomposition layer). 'satisfied' claims "this goal has been
        # decomposed"; with zero child goals and zero child tasks, nothing
        # was decomposed — the claim is the 618486 phantom shape one field
        # over. Refuse under enforce; log under warn; off = legacy.
        if status == "satisfied" and DONE_GATE_MODE != "off":
            sig = self._goal_deliverable_signal(goal_id)
            if sig["total_child_goals"] == 0 and sig["total_tasks"] == 0:
                msg = (
                    f"decomposition_status='satisfied' on {goal_id} refused: "
                    f"the goal has no child goals and no tasks — nothing was "
                    f"decomposed. Create the children first (set_goal + "
                    f"add_goal_edge, or tasks), or use 'failed' if the goal "
                    f"isn't decomposable as stated, or leave the flag NULL."
                )
                if DONE_GATE_MODE == "warn":
                    print(f"⚠️  [DONE_GATE:warn] would refuse: {msg}")
                else:
                    raise ValueError(msg)
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT decomposition_status FROM goals WHERE id = ?",
                (goal_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise ValueError(f"No goal found with id {goal_id}")
            current = row["decomposition_status"]
            if current == "in_progress":
                raise RuntimeError(
                    f"Cannot set_decomposition_status on {goal_id}: claim is "
                    f"in_progress. Use release_decomposition to terminate the "
                    f"claim, or reset_stale_decompositions if the claim is dead."
                )
            conn.execute(
                "UPDATE goals SET decomposition_status = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (status, goal_id),
            )
            conn.commit()
        print(f"[DB] Goal {goal_id} decomposition_status: {current!r} -> {status!r}")

    def claim_decomposition(self, goal_id: str, cycle_id: str) -> bool:
        """Atomically claim a goal for structural-mode decomposition.

        Transitions decomposition_status from 'needed' to 'in_progress' and
        records claimed_by + claim_heartbeat. Single-statement CAS — safe
        against concurrent claimants. Returns True if claimed, False if
        someone else got it or the goal wasn't 'needed' / didn't exist.
        """
        if not cycle_id:
            raise ValueError("claim_decomposition: cycle_id is required")
        with self._get_connection() as conn:
            cur = conn.execute(
                """UPDATE goals
                   SET decomposition_status = 'in_progress',
                       claimed_by = ?,
                       claim_heartbeat = CURRENT_TIMESTAMP,
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?
                     AND decomposition_status = 'needed'
                     AND claimed_by IS NULL""",
                (cycle_id, goal_id),
            )
            conn.commit()
            claimed = cur.rowcount > 0
        if claimed:
            print(f"[DB] Goal {goal_id} decomposition claimed by {cycle_id}")
        return claimed

    def heartbeat_decomposition(self, goal_id: str, cycle_id: str) -> None:
        """Refresh claim_heartbeat for a claim this cycle holds.

        Raises RuntimeError if the goal is not in_progress under this
        cycle_id — defensive against a stolen / lost claim.
        """
        if not cycle_id:
            raise ValueError("heartbeat_decomposition: cycle_id is required")
        with self._get_connection() as conn:
            cur = conn.execute(
                """UPDATE goals
                   SET claim_heartbeat = CURRENT_TIMESTAMP,
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?
                     AND decomposition_status = 'in_progress'
                     AND claimed_by = ?""",
                (goal_id, cycle_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                raise RuntimeError(
                    f"heartbeat_decomposition: goal {goal_id} is not "
                    f"in_progress under cycle {cycle_id} (claim lost or stale)"
                )

    def release_decomposition(
        self, goal_id: str, cycle_id: str, final_status: str
    ) -> None:
        """Release a held claim with a terminal status.

        final_status ∈ {'satisfied', 'failed', 'needed'}. 'satisfied' and
        'failed' are the normal terminals. 'needed' is the voluntary
        relinquish — the cycle decided not to finish the decomposition and
        is handing it back for the next cycle without waiting for the
        timeout sweep.

        Raises RuntimeError if the goal is not in_progress under this
        cycle_id.
        """
        if not cycle_id:
            raise ValueError("release_decomposition: cycle_id is required")
        if final_status not in ("satisfied", "failed", "needed"):
            raise ValueError(
                f"release_decomposition: invalid final_status {final_status!r}. "
                f"Allowed: 'satisfied', 'failed', 'needed'."
            )
        # GROUNDING: 'satisfied' is a claim of decomposition evidence. The
        # runner's release ladder defaults to 'satisfied' on clean exit
        # (§55 item 2's suspected root cause for the phantom 'satisfied'
        # marks), so an evidence-free 'satisfied' here is downgraded to NULL
        # — cleared, not satisfied, and deliberately not 'needed' (which
        # would re-trigger a structural cycle and rebuild the flywheel the
        # §56 damper bounds). A release must never fail, so this downgrades
        # instead of raising.
        if final_status == "satisfied" and DONE_GATE_MODE == "enforce":
            sig = self._goal_deliverable_signal(goal_id)
            if sig["total_child_goals"] == 0 and sig["total_tasks"] == 0:
                print(
                    f"⚠️  [DONE_GATE] release_decomposition({goal_id}): "
                    f"'satisfied' claimed with no child goals and no tasks — "
                    f"storing NULL (cleared) instead. A decomposition that "
                    f"produced nothing is not satisfied."
                )
                final_status = None
        with self._get_connection() as conn:
            cur = conn.execute(
                """UPDATE goals
                   SET decomposition_status = ?,
                       claimed_by = NULL,
                       claim_heartbeat = NULL,
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?
                     AND decomposition_status = 'in_progress'
                     AND claimed_by = ?""",
                (final_status, goal_id, cycle_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                raise RuntimeError(
                    f"release_decomposition: goal {goal_id} is not "
                    f"in_progress under cycle {cycle_id}"
                )
        print(f"[DB] Goal {goal_id} decomposition released by {cycle_id} -> {final_status!r}")

    def reset_stale_decompositions(
        self, timeout_seconds: int = DECOMPOSITION_CLAIM_TIMEOUT_SECONDS
    ) -> int:
        """Revert in_progress claims whose heartbeat is older than the timeout.

        Atomic sweep; returns count of claims reverted. Clears claimed_by
        and claim_heartbeat. The goal goes back to 'needed' so the next
        structural cycle picks it up. Safe to call on every main-loop
        iteration — cheap when there's nothing stale.
        """
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        with self._get_connection() as conn:
            cur = conn.execute(
                f"""UPDATE goals
                    SET decomposition_status = 'needed',
                        claimed_by = NULL,
                        claim_heartbeat = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE decomposition_status = 'in_progress'
                      AND claim_heartbeat IS NOT NULL
                      AND (strftime('%s','now') - strftime('%s', claim_heartbeat))
                          > ?""",
                (timeout_seconds,),
            )
            conn.commit()
            n = cur.rowcount
        if n:
            print(f"[DB] Reset {n} stale decomposition claim(s) "
                  f"(timeout={timeout_seconds}s)")
        return n

    def get_decomposition_claim(self, goal_id: str) -> Optional[dict]:
        """Return the claim fields for a goal, or None if no claim.

        Returns {decomposition_status, claimed_by, claim_heartbeat} as a
        dict when decomposition_status is not NULL, else None. Convenience
        for callers that want claim state without reading the full row.
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT decomposition_status, claimed_by, claim_heartbeat "
                "FROM goals WHERE id = ?",
                (goal_id,),
            )
            row = cur.fetchone()
        if row is None or row["decomposition_status"] is None:
            return None
        return dict(row)

    def get_goals_needing_decomposition(self) -> list[dict]:
        """Return goals with decomposition_status='needed' and no active claim.

        Ordered by priority DESC, then created_at ASC (older first within
        the same priority). The structural-mode runner uses this to find
        the next goal to claim. Excludes 'in_progress' so claimed-but-not-
        yet-stale work isn't re-picked.
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                """SELECT * FROM goals
                   WHERE decomposition_status = 'needed'
                     AND claimed_by IS NULL
                   ORDER BY priority DESC, created_at ASC"""
            )
            return [dict(row) for row in cur.fetchall()]

    # =====================================================================
    # MAIN-LOOP ITERATION COUNTER (Stage 1 §1g item 5)
    # =====================================================================
    # Cumulative across pipeline restarts; persisted in system_state.
    # Incremented at the top of each main-loop iteration. The consolidator
    # reads it for drift-flag detection (cycles_since_creation,
    # cycles_since_descendant_activity); create_goal stamps it as
    # iteration_at_creation on new goals.

    def get_main_loop_iteration(self) -> int:
        """Return the cumulative main-loop iteration counter, default 0."""
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT CAST(value AS INTEGER) AS v FROM system_state "
                "WHERE key = 'main_loop_iteration'"
            )
            row = cur.fetchone()
            return row["v"] if row else 0

    def increment_main_loop_iteration(self) -> int:
        """Atomically increment and return the new iteration value.

        Idempotent in the sense that re-running re-increments — call once
        per main-loop iteration. UPSERT shape because a brand-new DB may
        not yet have the row (migrations seed it, but tests sometimes
        bypass migrations).
        """
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO system_state (key, value, updated_at)
                   VALUES ('main_loop_iteration', '1', CURRENT_TIMESTAMP)
                   ON CONFLICT(key) DO UPDATE SET
                     value = CAST((CAST(value AS INTEGER) + 1) AS TEXT),
                     updated_at = CURRENT_TIMESTAMP""",
            )
            cur = conn.execute(
                "SELECT CAST(value AS INTEGER) AS v FROM system_state "
                "WHERE key = 'main_loop_iteration'"
            )
            row = cur.fetchone()
            conn.commit()
            return row["v"] if row else 1

    # =====================================================================
    # JASON'S TIMEZONE (message/work-timing foundation — spec §4 Layer 0)
    # =====================================================================
    # Live, system-changeable state: Jason moves sporadically, and the system
    # updates this when he mentions travel/location (it is never inferred
    # silently). Stored as a plain row in system_state — no new table. All
    # render paths that turn UTC timestamps into local labels read this.

    def get_jason_timezone(self) -> str:
        """Return Jason's stored IANA timezone, or the default if unset/invalid.

        Validates the stored value against zoneinfo so a stale or corrupted
        row can never break a render path; an invalid value reads as the
        default rather than raising.
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT value FROM system_state WHERE key = 'jason_timezone'"
            )
            row = cur.fetchone()
        tz = row["value"] if row else None
        if not tz:
            return JASON_TIMEZONE_DEFAULT
        try:
            ZoneInfo(tz)
        except Exception:
            return JASON_TIMEZONE_DEFAULT
        return tz

    def set_jason_timezone(self, tz: str) -> bool:
        """Validate and store Jason's timezone. Return True on success.

        Only real IANA names (``'America/Los_Angeles'``, ``'Asia/Tokyo'``) are
        accepted; abbreviations or place names (``'PST'``, ``'California'``)
        fail validation and are rejected, leaving the stored value unchanged.
        """
        if not tz or not isinstance(tz, str):
            return False
        try:
            ZoneInfo(tz)
        except Exception:
            return False
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO system_state (key, value, updated_at)
                   VALUES ('jason_timezone', ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(key) DO UPDATE SET
                     value = excluded.value,
                     updated_at = CURRENT_TIMESTAMP""",
                (tz,),
            )
            conn.commit()
        return True

    # =====================================================================
    # LOCUTUS — outbound voice state (LOCUTUS_SPEC Phase 1)
    # =====================================================================
    # The send door (quiet hours / DND) and the single living draft. Availability
    # overrides live in system_state and auto-expire (stored as UTC timestamp
    # strings); the draft lives in outbound_drafts (slot='routine' in Phase 1).

    def _set_system_state(self, key: str, value) -> None:
        """UPSERT a system_state row (None value clears the key)."""
        with self._get_connection() as conn:
            if value is None:
                conn.execute("DELETE FROM system_state WHERE key = ?", (key,))
            else:
                conn.execute(
                    """INSERT INTO system_state (key, value, updated_at)
                       VALUES (?, ?, CURRENT_TIMESTAMP)
                       ON CONFLICT(key) DO UPDATE SET
                         value = excluded.value,
                         updated_at = CURRENT_TIMESTAMP""",
                    (key, str(value)),
                )
            conn.commit()

    def _get_system_state(self, key: str):
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT value FROM system_state WHERE key = ?", (key,)
            )
            row = cur.fetchone()
        return row["value"] if row else None

    def note_restrategize(self, signature: str, epoch: int = None) -> None:
        """Record that a full re-strategize cycle ran for this failed-task
        signature (sorted task ids). Feeds the P4 damper: run 617798 spent
        most of its iterations re-litigating the same 2-3 stale failures
        in full 40-step cycles every ~6 minutes."""
        ts = int(epoch if epoch is not None else time.time())
        self._set_system_state("restrategize_last", f"{ts}:{signature}")

    def last_restrategize(self):
        """(epoch_seconds, signature) of the last recorded re-strategize,
        or None if none recorded."""
        raw = self._get_system_state("restrategize_last")
        if not raw or ":" not in raw:
            return None
        ts, sig = raw.split(":", 1)
        try:
            return int(ts), sig
        except ValueError:
            return None

    def note_stale_leaf_review(self, signature: str, epoch: int = None) -> None:
        """Record that a stale-leaf confirmation cycle ran for this set of
        stale leaves (sorted task ids). Feeds the stale-leaf gate's damper:
        one confirmation cycle per unchanged stale set per cooldown, so
        unresolved stale leaves don't spawn a review flywheel — between
        reviews the gate simply doesn't dispatch them."""
        ts = int(epoch if epoch is not None else time.time())
        self._set_system_state("stale_leaf_review_last", f"{ts}:{signature}")

    def last_stale_leaf_review(self):
        """(epoch_seconds, signature) of the last recorded stale-leaf
        confirmation cycle, or None."""
        raw = self._get_system_state("stale_leaf_review_last")
        if not raw or ":" not in raw:
            return None
        ts, sig = raw.split(":", 1)
        try:
            return int(ts), sig
        except ValueError:
            return None

    def note_flag_structural(self, goal_id: str, signature: str,
                             epoch: int = None) -> None:
        """Record that a flag-driven structural cycle was dispatched for
        this goal with this flag-type signature. Feeds the §55 drift-flag
        flywheel damper: runs 617798/618459 dispatched a structural cycle
        for the same chronically-flagged goal every idle iteration, each
        ending structural_done/idle_ack with nothing to do."""
        ts = int(epoch if epoch is not None else time.time())
        self._set_system_state(
            f"flag_structural_last:{goal_id}", f"{ts}:{signature}")

    def last_flag_structural(self, goal_id: str):
        """(epoch_seconds, flag_types_signature) of the last recorded
        flag-driven structural dispatch for this goal, or None."""
        raw = self._get_system_state(f"flag_structural_last:{goal_id}")
        if not raw or ":" not in raw:
            return None
        ts, sig = raw.split(":", 1)
        try:
            return int(ts), sig
        except ValueError:
            return None

    def set_dnd_until(self, ts) -> None:
        """Suppress routine sends until ``ts`` (UTC timestamp string). Clears
        any opposing 'available' override so the two never both apply."""
        self._set_system_state("locutus_dnd_until", ts)
        self._set_system_state("locutus_available_until", None)

    def get_dnd_until(self):
        return self._get_system_state("locutus_dnd_until")

    def get_dnd_set_at(self):
        """UTC timestamp when the current DND override was written, or None.

        Locutus needs it to tell "Jason wrote BEFORE going dark" (the "going
        to bed" message that set the DND — must not reopen the door) from
        "Jason wrote AFTER going dark" (he is back, and a reply to him must
        not sit behind the override he set earlier). system_state already
        stamps updated_at on every write; this reads it for the DND key.
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT updated_at FROM system_state WHERE key = ?",
                ("locutus_dnd_until",),
            )
            row = cur.fetchone()
        return row["updated_at"] if row else None

    def set_available_until(self, ts) -> None:
        """Force the door open (override quiet hours) until ``ts``. Clears any
        opposing DND so the two never both apply."""
        self._set_system_state("locutus_available_until", ts)
        self._set_system_state("locutus_dnd_until", None)

    def get_available_until(self):
        return self._get_system_state("locutus_available_until")

    def clear_availability(self) -> None:
        self._set_system_state("locutus_dnd_until", None)
        self._set_system_state("locutus_available_until", None)

    def get_pending_draft(self, slot: str = "routine"):
        """Return the held draft content for ``slot``, or None if empty."""
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT content FROM outbound_drafts WHERE slot = ?", (slot,)
            )
            row = cur.fetchone()
        if not row:
            return None
        content = row["content"]
        return content if content and content.strip() else None

    def get_pending_draft_meta(self, slot: str = "routine"):
        """Metadata about the held draft for the context surface: char count,
        held-since / last-append timestamps, and a short head excerpt. Returns
        None when no draft is held. Run 617798 showed why this must be
        visible: with the draft invisible, later cycles found no evidence
        their reports were ever produced and redid the work."""
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT content, created_at, updated_at FROM outbound_drafts "
                "WHERE slot = ?", (slot,)
            )
            row = cur.fetchone()
        if not row or not row["content"] or not row["content"].strip():
            return None
        content = row["content"]
        return {
            "chars": len(content),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "head": content[:200],
        }

    def append_pending_draft(self, text: str, slot: str = "routine",
                             separator: str = "\n\n") -> None:
        """Append ``text`` to the held draft (creating it if absent). This is
        the living-draft accumulation: things said while the door is shut merge
        into one message rather than queuing separately."""
        if not text or not text.strip():
            return
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT content FROM outbound_drafts WHERE slot = ?", (slot,)
            )
            row = cur.fetchone()
            if row and row["content"] and row["content"].strip():
                new_content = row["content"] + separator + text
                conn.execute(
                    "UPDATE outbound_drafts SET content = ?, "
                    "updated_at = CURRENT_TIMESTAMP WHERE slot = ?",
                    (new_content, slot),
                )
            else:
                conn.execute(
                    """INSERT INTO outbound_drafts (slot, content)
                       VALUES (?, ?)
                       ON CONFLICT(slot) DO UPDATE SET
                         content = excluded.content,
                         updated_at = CURRENT_TIMESTAMP""",
                    (slot, text),
                )
            conn.commit()

    def rewrite_pending_draft(self, text: str, slot: str = "routine") -> None:
        """Replace the held draft's content wholesale (Locutus draft
        read/rewrite tools + the salience dedup collapse). Preserves
        created_at — a rewrite refines the same held thing, so "accumulating
        for N hours" stays honest — and bumps updated_at. An empty/blank
        ``text`` clears the draft entirely (the living draft can be revised
        *or* obviated, LOCUTUS_SPEC §3)."""
        if not text or not text.strip():
            self.clear_pending_draft(slot)
            return
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO outbound_drafts (slot, content)
                   VALUES (?, ?)
                   ON CONFLICT(slot) DO UPDATE SET
                     content = excluded.content,
                     updated_at = CURRENT_TIMESTAMP""",
                (slot, text),
            )
            conn.commit()

    def clear_pending_draft(self, slot: str = "routine") -> None:
        with self._get_connection() as conn:
            conn.execute("DELETE FROM outbound_drafts WHERE slot = ?", (slot,))
            conn.commit()
        # A hold on a draft that no longer exists is meaningless state —
        # clearing it here (storage layer, one place) means no policy path
        # can forget it and strand the next draft behind a stale hold.
        self._set_system_state("locutus_draft_hold_until", None)

    def get_draft_hold_until(self):
        """UTC timestamp until which the held draft must not auto-flush
        (Locutus salience dedup: a send similar to a recent one collapses
        into the draft and waits out this hold instead of re-pinging Jason).
        None when no hold is set."""
        return self._get_system_state("locutus_draft_hold_until")

    def set_draft_hold_until(self, ts) -> None:
        self._set_system_state("locutus_draft_hold_until", ts)

    # -- Git-log boot ingest watermark (OPEN_ITEMS #24.3) --
    def get_last_ingested_sha(self):
        """The HEAD sha as of the last git-log boot ingest, or None on a
        fresh DB. The watermark that makes 'ingest commits since last seen'
        idempotent across reboots."""
        return self._get_system_state("git_ingest_last_sha")

    def set_last_ingested_sha(self, sha) -> None:
        self._set_system_state("git_ingest_last_sha", sha)

    # -- 3-day report digest getters (OPEN_ITEMS #7, Locutus Phase 3) --
    def get_tasks_finished_since(self, since_iso: str) -> list[dict]:
        """Tasks that reached a terminal status with updated_at >= since_iso,
        newest first. Carries reviewer_verdict so the report can be honest
        about which 'done' work actually passed review (the grounding
        contract — say-so is not done)."""
        with self._get_connection() as conn:
            cur = conn.execute(
                """SELECT id, goal, goal_id, status, result_summary,
                          reviewer_verdict, updated_at
                   FROM tasks
                   WHERE status IN ('done','failed','failed_resolved','stuck')
                     AND updated_at >= ?
                   ORDER BY updated_at DESC""",
                (since_iso,),
            )
            return [dict(r) for r in cur.fetchall()]

    def get_goals_touched_since(self, since_iso: str) -> list[dict]:
        """Goals created or updated within the window, newest first — the
        direction/plan surface of the report."""
        with self._get_connection() as conn:
            cur = conn.execute(
                """SELECT id, description, status, priority, kind,
                          created_at, updated_at,
                          (created_at >= ?) AS is_new
                   FROM goals
                   WHERE created_at >= ? OR updated_at >= ?
                   ORDER BY updated_at DESC""",
                (since_iso, since_iso, since_iso),
            )
            return [dict(r) for r in cur.fetchall()]

    def get_git_ingest_memories_since(self, since_iso: str) -> list[dict]:
        """Git-ingest design-decision memories (source_refs 'git:%') whose
        commit timestamp falls in the window — the implementation-progress
        channel (#24.3 feeds this)."""
        with self._get_connection() as conn:
            cur = conn.execute(
                """SELECT content, source_refs, source_timestamp
                   FROM memory_entries
                   WHERE source_refs LIKE 'git:%'
                     AND status = 'active'
                     AND source_timestamp >= ?
                   ORDER BY source_timestamp DESC""",
                (since_iso,),
            )
            return [dict(r) for r in cur.fetchall()]

    def count_messages_since(self, since_iso: str) -> dict:
        """{'jason': n, 'system': m} message counts in the window — a cheap
        engagement signal for the report header."""
        out = {"jason": 0, "system": 0}
        with self._get_connection() as conn:
            for row in conn.execute(
                """SELECT sender, COUNT(*) AS c FROM messages
                   WHERE created_at >= ? GROUP BY sender""",
                (since_iso,),
            ):
                if row["sender"] in out:
                    out[row["sender"]] = row["c"]
        return out

    def memory_source_ref_exists(self, source_ref: str) -> bool:
        """True if any memory entry already carries ``source_ref`` in its
        source_refs — per-sha dedup for the git ingest, so a crash between
        ingest and watermark-advance can't create duplicate commit memories."""
        if not source_ref:
            return False
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT 1 FROM memory_entries WHERE source_refs = ? LIMIT 1",
                (source_ref,),
            )
            return cur.fetchone() is not None

    # =====================================================================
    # DRIFT-FLAG STATE (Stage 1 §1g item 5)
    # =====================================================================
    # The consolidator computes per-goal drift state each pass via
    # get_all_active_goals_with_drift_state, decides which flags belong on
    # which goals, and emits/clears via upsert_drift_flag / clear_drift_flag.
    # The structural cycle reads get_drift_flagged_goals as a secondary
    # trigger source (after get_goals_needing_decomposition) when picking
    # the next goal to attend to.

    def get_all_active_goals_with_drift_state(self) -> list[dict]:
        """Return active goals annotated with descendant counts and
        last-activity tracking, suitable for drift-flag detection.

        Per row: all goals.* columns plus child_task_count (count of tasks
        whose goal_id is this goal) and child_goal_count (count of goals
        contributing_to this one via goal_edges). The denormalized
        last_descendant_activity_at / _iteration are part of goals.* and
        come back unchanged for the consolidator to refresh.
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                SELECT g.*,
                       (SELECT COUNT(*) FROM tasks t WHERE t.goal_id = g.id)
                           AS child_task_count,
                       (SELECT COUNT(*) FROM goal_edges e
                          WHERE e.to_goal = g.id
                            AND e.relation = 'contributes_to')
                           AS child_goal_count
                FROM goals g
                WHERE g.status = 'active'
                """
            )
            return [dict(row) for row in cur.fetchall()]

    def get_max_descendant_task_activity(self, goal_id: str) -> Optional[str]:
        """Return the MAX(updated_at) over all tasks in the goal's subtree,
        or None if no tasks live under it.

        Walks the contributes_to subtree to collect descendant goal ids,
        then joins tasks. Used by the consolidator to update
        last_descendant_activity_* fields each pass. Cycles in the DAG
        are insert-time prevented; the recursive CTE includes a depth
        cap as cheap defense in depth.
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                WITH RECURSIVE subtree(id, depth) AS (
                    SELECT ?, 0
                    UNION
                    SELECT e.from_goal, s.depth + 1
                    FROM goal_edges e JOIN subtree s ON e.to_goal = s.id
                    WHERE e.relation = 'contributes_to' AND s.depth < 10
                )
                SELECT MAX(t.updated_at) AS max_at
                FROM tasks t
                WHERE t.goal_id IN (SELECT id FROM subtree)
                """,
                (goal_id,),
            )
            row = cur.fetchone()
            return row["max_at"] if row and row["max_at"] else None

    def update_goal_descendant_activity(
        self, goal_id: str, activity_at: str, activity_iteration: int
    ) -> None:
        """Update last_descendant_activity_{at, iteration} on a goal.

        No-op if the supplied activity_at is not newer than the stored
        value — keeps the iteration anchor pinned to the most recent
        observation rather than the most recent check.
        """
        with self._get_connection() as conn:
            conn.execute(
                """UPDATE goals
                   SET last_descendant_activity_at = ?,
                       last_descendant_activity_iteration = ?,
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?
                     AND (last_descendant_activity_at IS NULL
                          OR last_descendant_activity_at < ?)""",
                (activity_at, activity_iteration, goal_id, activity_at),
            )
            conn.commit()

    def upsert_drift_flag(
        self, goal_id: str, flag_type: str, reason: Optional[str]
    ) -> bool:
        """Emit or refresh a drift flag. Returns True iff the row is new.

        Refreshes last_seen_at on existing rows so the flag remains
        "current" while the condition holds. first_flagged_at is
        preserved across refreshes for age-based prioritization.
        """
        if flag_type not in ("aspirational_orphan", "stalled_subtree",
                             "direction_unserved"):
            raise ValueError(
                f"upsert_drift_flag: invalid flag_type {flag_type!r}. "
                "Allowed: 'aspirational_orphan', 'stalled_subtree', "
                "'direction_unserved'."
            )
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT 1 FROM goal_drift_flags "
                "WHERE goal_id = ? AND flag_type = ?",
                (goal_id, flag_type),
            )
            existed = cur.fetchone() is not None
            conn.execute(
                """
                INSERT INTO goal_drift_flags
                  (goal_id, flag_type, reason, first_flagged_at, last_seen_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT(goal_id, flag_type) DO UPDATE SET
                  reason = excluded.reason,
                  last_seen_at = CURRENT_TIMESTAMP
                """,
                (goal_id, flag_type, reason),
            )
            conn.commit()
        return not existed

    def clear_drift_flag(self, goal_id: str, flag_type: str) -> bool:
        """Remove a drift flag. Returns True iff a row was deleted."""
        with self._get_connection() as conn:
            cur = conn.execute(
                "DELETE FROM goal_drift_flags "
                "WHERE goal_id = ? AND flag_type = ?",
                (goal_id, flag_type),
            )
            conn.commit()
            return cur.rowcount > 0

    def get_drift_flags(self, goal_id: Optional[str] = None) -> list[dict]:
        """Return drift-flag rows, optionally filtered to one goal."""
        with self._get_connection() as conn:
            if goal_id is None:
                cur = conn.execute(
                    "SELECT * FROM goal_drift_flags "
                    "ORDER BY first_flagged_at ASC"
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM goal_drift_flags WHERE goal_id = ? "
                    "ORDER BY first_flagged_at ASC",
                    (goal_id,),
                )
            return [dict(row) for row in cur.fetchall()]

    def get_drift_flagged_goals(self) -> list[dict]:
        """Return active, unclaimed goals carrying at least one
        STRUCTURAL-LANE drift flag (aspirational_orphan / stalled_subtree).

        'direction_unserved' flags are deliberately excluded (GROUNDING
        Part 2): an unserved direction is surfaced through a post-mortem
        deliberation — a lane that terminates — rather than dispatching
        structural cycles that correctly conclude "nothing structural to
        do" every hour forever (the job-627421 shape). The flag row still
        exists for context rendering and inspection.

        Each row carries goal fields plus aggregated flag_types (a
        comma-joined list) and the earliest first_flagged_at across the
        goal's flags. Ordered by goal priority DESC, then by earliest
        first_flagged_at ASC (older flags get attention first within a
        priority band).

        Excludes goals with active claims (so a parallel structural cycle
        in Stage-2+ doesn't double-claim) and goals whose status isn't
        active (a flag on a done/paused goal is stale; the consolidator
        will clear it on its next pass).
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                SELECT g.*,
                       GROUP_CONCAT(f.flag_type, ',') AS flag_types,
                       MIN(f.first_flagged_at) AS earliest_flagged_at,
                       GROUP_CONCAT(f.reason, ' || ') AS flag_reasons
                FROM goals g
                JOIN goal_drift_flags f ON f.goal_id = g.id
                WHERE g.status = 'active'
                  AND g.claimed_by IS NULL
                  AND f.flag_type IN ('aspirational_orphan', 'stalled_subtree')
                GROUP BY g.id
                ORDER BY g.priority DESC, MIN(f.first_flagged_at) ASC
                """
            )
            return [dict(row) for row in cur.fetchall()]

    def get_goal_subtree_incomplete_breakdown(self, goal_id: str) -> dict:
        """Count incomplete tasks in a goal's contributes_to subtree, split
        by whether they sit under a reactivation-capped root.

        Returns {'incomplete_total': n, 'incomplete_capped': m} where
        'incomplete' matches get_active_root_task's has_incomplete statuses
        and 'capped' means the task's parent_id chain reaches a root that is
        'done' with reactivation_count >= MAX_REACTIVATIONS — i.e. work the
        scheduler has permanently given up on. When m == n (and n > 0), the
        subtree's inactivity is frozen-by-design, not stalled: no amount of
        structural attention will move it, so the consolidator suppresses
        the stalled_subtree flag (618459 idle-livelock fix) and the capped
        roots are surfaced through the post-mortem deliberation lane
        instead (see get_capped_roots_with_incomplete).
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                WITH RECURSIVE goal_subtree(id, depth) AS (
                    SELECT ?, 0
                    UNION
                    SELECT e.from_goal, s.depth + 1
                    FROM goal_edges e JOIN goal_subtree s ON e.to_goal = s.id
                    WHERE e.relation = 'contributes_to' AND s.depth < 10
                ),
                capped_tree(id) AS (
                    SELECT id FROM tasks
                    WHERE parent_id IS NULL
                      AND status = 'done'
                      AND COALESCE(reactivation_count, 0) >= ?
                    UNION
                    SELECT t.id FROM tasks t
                    JOIN capped_tree c ON t.parent_id = c.id
                )
                SELECT
                    COUNT(*) AS incomplete_total,
                    SUM(CASE WHEN t.id IN (SELECT id FROM capped_tree)
                             THEN 1 ELSE 0 END) AS incomplete_capped
                FROM tasks t
                WHERE t.goal_id IN (SELECT id FROM goal_subtree)
                  AND t.status IN ('pending', 'active', 'failed', 'stuck')
                """,
                (goal_id, MAX_REACTIVATIONS),
            )
            row = cur.fetchone()
            return {
                "incomplete_total": (row["incomplete_total"] or 0) if row else 0,
                "incomplete_capped": (row["incomplete_capped"] or 0) if row else 0,
            }

    def get_capped_roots_with_incomplete(self) -> list[dict]:
        """Root tasks the scheduler has permanently given up on: status
        'done', reactivation_count >= MAX_REACTIVATIONS, and at least one
        incomplete descendant. These are invisible to normal dispatch (the
        second pass of get_active_root_task skips them forever), so the
        consolidator surfaces each one once — a [REACTIVATION_CAP] system
        message plus a post-mortem deliberation (STAGE_1_FAILURE_AUDIT D2).
        Per row: id, goal, goal_id, reactivation_count, incomplete_count.
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                WITH RECURSIVE capped_roots AS (
                    SELECT id, goal, goal_id, reactivation_count
                    FROM tasks
                    WHERE parent_id IS NULL
                      AND status = 'done'
                      AND COALESCE(reactivation_count, 0) >= ?
                ),
                tree(root_id, id) AS (
                    SELECT id, id FROM capped_roots
                    UNION
                    SELECT tr.root_id, t.id
                    FROM tasks t JOIN tree tr ON t.parent_id = tr.id
                )
                SELECT r.id, r.goal, r.goal_id, r.reactivation_count,
                       (SELECT COUNT(*) FROM tree tr
                          JOIN tasks t ON t.id = tr.id
                         WHERE tr.root_id = r.id
                           AND t.id != r.id
                           AND t.status IN ('pending', 'active',
                                            'failed', 'stuck')
                       ) AS incomplete_count
                FROM capped_roots r
                ORDER BY r.id
                """,
                (MAX_REACTIVATIONS,),
            )
            rows = [dict(row) for row in cur.fetchall()]
        return [r for r in rows if (r["incomplete_count"] or 0) > 0]

    # =====================================================================
    # PRE-BOOT OBSERVABLES (Stage 1, ahead of smoke-test boot)
    # =====================================================================
    # Per-cycle and per-consolidation-pass summary rows. The construction-
    # quality slice ships substrate that we need observables on to read
    # whether it's actually producing useful work vs. just running. Cheap
    # inserts; designed to be safe under any cycle outcome (failure paths
    # still record a row with error / partial fields).

    def insert_cycle_summary(
        self,
        iteration: int,
        cycle_type: str,
        goal_id: Optional[str] = None,
        cycle_id: Optional[str] = None,
        root_task_id: Optional[str] = None,
        wall_seconds: Optional[float] = None,
        steps_used: Optional[int] = None,
        max_pct_80k: Optional[float] = None,
        spawn_scouts_count: int = 0,
        scout_avg_confidence: Optional[float] = None,
        terminal_status: Optional[str] = None,
        scratchpad_delta_chars: Optional[int] = None,
        mode: Optional[str] = None,
        error: Optional[str] = None,
        soft_cap_tokens: Optional[int] = None,
        model: Optional[str] = None,
    ) -> None:
        """Append one row to cycle_summary. Safe on any cycle outcome.
        ``max_pct_80k`` is the peak % of ``soft_cap_tokens`` (legacy name;
        see the CREATE TABLE comment)."""
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO cycle_summary
                   (iteration, cycle_type, goal_id, cycle_id, root_task_id,
                    wall_seconds, steps_used, max_pct_80k,
                    spawn_scouts_count, scout_avg_confidence,
                    terminal_status, scratchpad_delta_chars, mode, error,
                    soft_cap_tokens, model)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    iteration, cycle_type, goal_id, cycle_id, root_task_id,
                    wall_seconds, steps_used, max_pct_80k,
                    spawn_scouts_count, scout_avg_confidence,
                    terminal_status, scratchpad_delta_chars, mode, error,
                    soft_cap_tokens, model,
                ),
            )
            conn.commit()

    def recent_cycle_wall_seconds(self, limit: int = 200) -> list[float]:
        """Wall-clock seconds of the most recent brainstormer cycles, newest
        first, for run_cognitive._cycle_walltime_buffer. Rows without a
        wall time (a cycle that failed before the stamp) are skipped."""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT wall_seconds FROM cycle_summary "
                "WHERE wall_seconds IS NOT NULL "
                "ORDER BY started_at DESC, id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [float(r["wall_seconds"]) for r in rows]

    def insert_drift_flag_flux(
        self,
        iteration: int,
        emitted: int,
        cleared: int,
        re_emitted: int,
    ) -> None:
        """Append one row to drift_flag_flux. Called per consolidation pass."""
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO drift_flag_flux
                   (iteration, emitted, cleared, re_emitted)
                   VALUES (?, ?, ?, ?)""",
                (iteration, emitted, cleared, re_emitted),
            )
            conn.commit()

    # =====================================================================
    # DAG-SHAPE STATS (Stage 1 §1g item 5 — Option 2 add)
    # =====================================================================

    def compute_dag_shape_stats(self) -> dict:
        """Return summary stats about the goal DAG's shape for structural mode.

        Captures the "task counts unbalanced" example from §7
        construction-quality slice item 5: the brainstormer reads these as
        priors alongside the full-DAG render rather than counting from
        the indented output. Stats:
          - goals_by_status: {status -> count}
          - goals_by_decomposition_status: {None|status -> count}
          - branching_factor_histogram: {n_children -> count of parents}
          - depth_histogram: {depth_from_root -> count of goals} via
            contributes_to walk from no-inbound roots.
          - tasks_per_goal_top: top 10 active goals by direct task count
            (covers the "unbalanced task counts" case directly).
        Cheap recomputation; no caching; the consolidator stamps the live
        values into the structural-mode context block each cycle.
        """
        stats = {
            "goals_by_status": {},
            "goals_by_decomposition_status": {},
            "branching_factor_histogram": {},
            "depth_histogram": {},
            "tasks_per_goal_top": [],
        }
        with self._get_connection() as conn:
            for row in conn.execute(
                "SELECT status, COUNT(*) AS n FROM goals GROUP BY status"
            ):
                stats["goals_by_status"][row["status"] or "?"] = row["n"]
            for row in conn.execute(
                "SELECT decomposition_status, COUNT(*) AS n FROM goals "
                "GROUP BY decomposition_status"
            ):
                key = row["decomposition_status"] or "NULL"
                stats["goals_by_decomposition_status"][key] = row["n"]
            # Branching factor: count contributes_to children per goal.
            # Goals with zero children (leaves) are excluded from the
            # histogram because the leaf count is already captured by
            # goals_by_status × decomposition_status; the histogram is
            # about parent-shape.
            child_counts: dict[int, int] = {}
            for row in conn.execute(
                """SELECT e.to_goal AS parent, COUNT(*) AS n
                   FROM goal_edges e
                   WHERE e.relation = 'contributes_to'
                   GROUP BY e.to_goal"""
            ):
                child_counts[row["n"]] = child_counts.get(row["n"], 0) + 1
            stats["branching_factor_histogram"] = child_counts
            # Depth: BFS from no-inbound roots over contributes_to.
            # Multi-parent goals get their shortest depth.
            goal_rows = conn.execute("SELECT id FROM goals").fetchall()
            all_ids = {r["id"] for r in goal_rows}
            parents_of: dict[str, set] = {}
            children_of: dict[str, list] = {}
            for row in conn.execute(
                "SELECT from_goal, to_goal FROM goal_edges "
                "WHERE relation = 'contributes_to'"
            ):
                child, parent = row["from_goal"], row["to_goal"]
                if child in all_ids and parent in all_ids:
                    parents_of.setdefault(child, set()).add(parent)
                    children_of.setdefault(parent, []).append(child)
            roots = [g for g in all_ids if g not in parents_of]
            depth: dict[str, int] = {g: 0 for g in roots}
            frontier = list(roots)
            while frontier:
                next_frontier = []
                for g in frontier:
                    d = depth[g]
                    for c in children_of.get(g, []):
                        if c not in depth or depth[c] > d + 1:
                            depth[c] = d + 1
                            next_frontier.append(c)
                frontier = next_frontier
            depth_hist: dict[int, int] = {}
            for d in depth.values():
                depth_hist[d] = depth_hist.get(d, 0) + 1
            # Goals unreachable from any root render as a separate bucket;
            # they otherwise vanish from the depth picture.
            unreachable = len(all_ids) - len(depth)
            if unreachable:
                depth_hist[-1] = unreachable  # -1 sentinel: unreachable
            stats["depth_histogram"] = depth_hist
            # Top-10 active goals by direct task count.
            for row in conn.execute(
                """SELECT g.id, g.description,
                          COUNT(t.id) AS task_count
                   FROM goals g
                   LEFT JOIN tasks t ON t.goal_id = g.id
                   WHERE g.status = 'active'
                   GROUP BY g.id
                   ORDER BY task_count DESC, g.id ASC
                   LIMIT 10"""
            ):
                stats["tasks_per_goal_top"].append(dict(row))
        return stats

    # =====================================================================
    # SCRATCHPAD METHODS (new in v2.3 - sub-stage 1b)
    # =====================================================================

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
        """Full rewrite of the scratchpad for a goal. Creates it if missing.

        Raises ValueError if goal_id does not exist (FK would fail anyway,
        but the explicit check produces a clearer error). Char/token caps
        are the tool layer's job, not this method's.
        """
        with self._get_connection() as conn:
            cur = conn.execute("SELECT 1 FROM goals WHERE id = ?", (goal_id,))
            if cur.fetchone() is None:
                raise ValueError(f"No goal found with id {goal_id}")
            conn.execute(
                """
                INSERT INTO scratchpads (goal_id, content, created_at, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT(goal_id) DO UPDATE SET
                    content = excluded.content,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (goal_id, content),
            )
            conn.commit()
        print(f"[DB] Wrote scratchpad for {goal_id} ({len(content)} chars)")

    def append_scratchpad(self, goal_id: str, text: str, separator: str = "\n") -> None:
        """Append text to the scratchpad. Creates the pad if missing.

        Joins with ``separator`` between existing content and the new text;
        omits the separator when the pad is empty so the result does not
        start with a blank line.
        """
        with self._get_connection() as conn:
            cur = conn.execute("SELECT 1 FROM goals WHERE id = ?", (goal_id,))
            if cur.fetchone() is None:
                raise ValueError(f"No goal found with id {goal_id}")
            cur = conn.execute(
                "SELECT content FROM scratchpads WHERE goal_id = ?", (goal_id,)
            )
            row = cur.fetchone()
            if row is None or not row["content"]:
                new_content = text
            else:
                new_content = row["content"] + separator + text
            conn.execute(
                """
                INSERT INTO scratchpads (goal_id, content, created_at, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT(goal_id) DO UPDATE SET
                    content = excluded.content,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (goal_id, new_content),
            )
            conn.commit()
        print(f"[DB] Appended {len(text)} chars to scratchpad for {goal_id} (total {len(new_content)})")

    def append_failure_to_scratchpad(self, goal_id: str, line: str) -> None:
        """Append one failure line to the goal's scratchpad. Best-effort: NEVER raises.
        Enforces the 8000-char pad cap by truncating the incoming line."""
        try:
            if not goal_id:
                return
            pad = self.get_scratchpad(goal_id) or {}
            existing = pad.get('content', '') or ''
            projected = len(existing) + 1 + len(line)
            if projected > 8000:
                line = line[:max(0, 8000 - len(existing) - 1)]
                if not line:
                    return
            self.append_scratchpad(goal_id, line)
        except Exception as e:
            print(f'[failure-capture] skipped: {e}')

    def append_trap(self, text: str) -> str:
        """Append to the global traps store, goal-independent.

        Thin wrapper over the module-level append_trap(conn, text): opens a
        configured connection and delegates. Returns the JSON string from
        the module-level function ({ok, appended_chars, total_chars} or an
        error JSON when the cap would be exceeded).
        """
        with self._get_connection() as conn:
            return append_trap(conn, text)

    def trap_query(self, query: str, limit: int = 5) -> dict:
        """FTS5 search over the global traps store, goal-independent.

        Thin wrapper over the module-level trap_query(conn, query, limit):
        opens a configured connection and delegates. Returns the dict
        ({count, results, query} or {error, query}).
        """
        with self._get_connection() as conn:
            return trap_query(conn, query, limit)

    def clear_scratchpad(self, goal_id: str) -> None:
        """Empty the scratchpad without deleting the row. Used by the
        consolidator after distilling pad content into memory entries."""
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                UPDATE scratchpads
                SET content = '', updated_at = CURRENT_TIMESTAMP
                WHERE goal_id = ?
                """,
                (goal_id,),
            )
            conn.commit()
            if cur.rowcount:
                print(f"[DB] Cleared scratchpad for {goal_id}")

    def get_scratchpads_to_distill(self) -> list[dict]:
        """Return scratchpads belonging to done goals that still have content.

        Used by the consolidator's distillation pass on each iteration.
        ``clear_scratchpad`` is what removes a pad from this list once
        its content has been successfully distilled, so the rule is
        idempotent: a partial distillation re-runs next iteration, and
        the memory layer's own duplicate detection absorbs the overlap.
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT s.goal_id, s.content, g.description
                FROM scratchpads s
                JOIN goals g ON g.id = s.goal_id
                WHERE g.status = 'done'
                  AND s.content IS NOT NULL
                  AND TRIM(s.content) != ''
                """,
            )
            return [dict(row) for row in cursor.fetchall()]

    # =====================================================================
    # DELIBERATION + JOURNAL METHODS (DELIBERATION_SPEC Part 1)
    # =====================================================================

    def create_deliberation(
        self,
        title: str,
        question: str,
        goal_id: Optional[str] = None,
    ) -> str:
        """Create a new active deliberation and return its id.

        Caller (the tool layer) enforces the active-count cap; this method
        is a plain insert so seed/repair scripts aren't gated by it.
        """
        delib_id = make_id("delib")
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO deliberations (id, title, question, goal_id)
                VALUES (?, ?, ?, ?)
                """,
                (delib_id, title, question, goal_id),
            )
            conn.commit()
        print(f"[DB] Created deliberation {delib_id}: {title[:60]}")
        return delib_id

    def deliberation_exists_with_title(self, title: str) -> bool:
        """True when ANY deliberation — active or concluded — carries this
        exact title. Dedup anchor for infrastructure-opened deliberations
        (the reactivation-cap post-mortems use deterministic titles): a
        capped root gets surfaced once ever, even after its post-mortem
        concludes, so the surfacing pass can never churn out duplicates
        (the failure shape §55 observed ~9x on one summer-goals question).
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT 1 FROM deliberations WHERE title = ? LIMIT 1",
                (title,),
            )
            return cur.fetchone() is not None

    def latest_deliberation_with_title(self, title: str) -> Optional[dict]:
        """Return the newest deliberation row carrying this exact title, or
        None. Dedup anchor for RECURRING infrastructure-opened deliberations
        (GROUNDING Part 2's unserved-direction surfacing): unlike the
        once-ever ``deliberation_exists_with_title``, the caller needs the
        latest row's status and concluded_at to decide whether a concluded
        post-mortem is old enough to reopen (the condition is standing, so
        "surfaced once ever" would be silently-parked-forever).
        """
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT * FROM deliberations WHERE title = ? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (title,),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def get_deliberation(self, deliberation_id: str) -> Optional[dict]:
        """Return one deliberation row, or None."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM deliberations WHERE id = ?", (deliberation_id,)
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_active_deliberations(self) -> list[dict]:
        """Return active deliberations with journal stats for the context
        surface: entry_count, last_entry_at, last_delta_kind, last_delta,
        and consecutive_no_delta.
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT d.*,
                       (SELECT COUNT(*) FROM journal_entries j
                        WHERE j.deliberation_id = d.id) AS entry_count,
                       (SELECT j.created_at FROM journal_entries j
                        WHERE j.deliberation_id = d.id
                        ORDER BY j.id DESC LIMIT 1) AS last_entry_at,
                       (SELECT j.delta_kind FROM journal_entries j
                        WHERE j.deliberation_id = d.id
                        ORDER BY j.id DESC LIMIT 1) AS last_delta_kind,
                       (SELECT j.delta FROM journal_entries j
                        WHERE j.deliberation_id = d.id
                        ORDER BY j.id DESC LIMIT 1) AS last_delta
                FROM deliberations d
                WHERE d.status = 'active'
                ORDER BY d.created_at
                """
            )
            rows = [dict(row) for row in cursor.fetchall()]
        for row in rows:
            row["consecutive_no_delta"] = self.count_consecutive_no_delta(
                row["id"]
            )
        return rows

    def get_recently_concluded_deliberations(
        self, within_hours: int = 72
    ) -> list[dict]:
        """Concluded deliberations whose concluded_at falls within the last
        ``within_hours``. Feeds the start_deliberation dedup gate: a question
        that was answered days ago should surface its existing report, not
        get re-deliberated from scratch (observed 7x on the same question in
        run 617798)."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT id, title, question, goal_id, report,
                       created_at, concluded_at
                FROM deliberations
                WHERE status = 'concluded'
                  AND concluded_at >= datetime('now', ?)
                ORDER BY concluded_at DESC
                """,
                (f"-{int(within_hours)} hours",),
            )
            return [dict(row) for row in cursor.fetchall()]

    def set_deliberation_phase(self, deliberation_id: str, phase: str) -> bool:
        """Set the phase on an active deliberation. Returns False when the
        deliberation doesn't exist or is concluded (rowcount guard, same
        discipline as update_goal_description)."""
        if phase not in ("diverge", "research", "adversarial", "converge"):
            raise ValueError(f"invalid phase: {phase!r}")
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                UPDATE deliberations
                SET phase = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'active'
                """,
                (phase, deliberation_id),
            )
            conn.commit()
            return cursor.rowcount > 0

    def conclude_deliberation(self, deliberation_id: str, report: str) -> bool:
        """Store the final report and mark the deliberation concluded.
        Returns False when the deliberation doesn't exist or was already
        concluded. Abandonment is a concluded deliberation whose report
        says so — one terminal state by design (spec §3)."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                UPDATE deliberations
                SET status = 'concluded', report = ?,
                    updated_at = CURRENT_TIMESTAMP,
                    concluded_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'active'
                """,
                (report, deliberation_id),
            )
            conn.commit()
            changed = cursor.rowcount > 0
        if changed:
            print(f"[DB] Concluded deliberation {deliberation_id} "
                  f"(report {len(report)} chars)")
        return changed

    def count_recently_concluded_deliberations(
        self, window_minutes: int = 30, exclude_id: Optional[str] = None
    ) -> int:
        """How many deliberations concluded within the window (§57 cheap-fix:
        the conclude tool's send-a-summary hint goes conditional on this —
        618486 sent three near-identical post-mortem summaries in ~20 minutes
        because the hint fired unconditionally on every conclude)."""
        with self._get_connection() as conn:
            row = conn.execute(
                """SELECT COUNT(*) AS c FROM deliberations
                   WHERE status = 'concluded'
                     AND concluded_at >= datetime('now', ?)
                     AND (? IS NULL OR id != ?)""",
                (f"-{int(window_minutes)} minutes", exclude_id, exclude_id),
            ).fetchone()
        return row["c"]

    def append_journal_entry(
        self,
        deliberation_id: str,
        content: str,
        delta_kind: str,
        delta: Optional[str] = None,
        cycle_id: Optional[str] = None,
    ) -> int:
        """Append one journal entry (append-only; never edited or deleted).
        Stamps the deliberation's current phase at write time. Returns the
        new entry id. Raises ValueError on unknown/concluded deliberation
        or invalid delta_kind — the tool layer turns these into error JSON.
        """
        if delta_kind not in ("new_evidence", "new_option", "killed_option",
                              "confidence_shift", "synthesis", "no_delta"):
            raise ValueError(f"invalid delta_kind: {delta_kind!r}")
        delib = self.get_deliberation(deliberation_id)
        if delib is None:
            raise ValueError(f"no such deliberation: {deliberation_id}")
        if delib["status"] != "active":
            raise ValueError(
                f"deliberation {deliberation_id} is {delib['status']}"
            )
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO journal_entries
                    (deliberation_id, cycle_id, phase, delta_kind, delta, content)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (deliberation_id, cycle_id, delib["phase"], delta_kind,
                 delta, content),
            )
            conn.execute(
                "UPDATE deliberations SET updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                (deliberation_id,),
            )
            conn.commit()
            entry_id = cursor.lastrowid
        print(f"[DB] Journal entry {entry_id} on {deliberation_id} "
              f"({delta_kind}, {len(content)} chars)")
        return entry_id

    def get_journal_entries(
        self, deliberation_id: str, last_n: int = 5
    ) -> list[dict]:
        """Return the most recent N entries for a deliberation, oldest
        first (so the caller reads them in written order)."""
        last_n = max(1, min(int(last_n), 20))
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM journal_entries
                    WHERE deliberation_id = ?
                    ORDER BY id DESC LIMIT ?
                ) ORDER BY id ASC
                """,
                (deliberation_id, last_n),
            )
            return [dict(row) for row in cursor.fetchall()]

    def count_journal_entries(self, deliberation_id: str) -> int:
        """Total entry count for a deliberation."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT COUNT(*) AS n FROM journal_entries "
                "WHERE deliberation_id = ?",
                (deliberation_id,),
            )
            return cursor.fetchone()["n"]

    def count_consecutive_no_delta(self, deliberation_id: str) -> int:
        """Number of trailing journal entries whose delta_kind is
        'no_delta' — the mechanical progress sense (spec §2). Resets to 0
        the moment any entry declares a real delta."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT delta_kind FROM journal_entries
                WHERE deliberation_id = ?
                ORDER BY id DESC
                """,
                (deliberation_id,),
            )
            n = 0
            for row in cursor.fetchall():
                if row["delta_kind"] == "no_delta":
                    n += 1
                else:
                    break
            return n

    def search_journal(
        self,
        query: str,
        deliberation_id: Optional[str] = None,
        limit: int = 10,
    ) -> list[dict]:
        """FTS5 search across journal entries ("did I already consider
        X?"), optionally scoped to one deliberation. Returns id +
        deliberation_id + phase + delta_kind + created_at + snippet."""
        clean_query = sanitize_fts_query(query)
        if not clean_query:
            return []
        sql = """
            SELECT j.id, j.deliberation_id, j.phase, j.delta_kind,
                   j.created_at,
                   snippet(journal_fts, 0, '[', ']', ' … ', 12) AS snippet,
                   rank
            FROM journal_entries j
            JOIN journal_fts ON j.id = journal_fts.rowid
            WHERE journal_fts MATCH ?
        """
        params: list = [clean_query]
        if deliberation_id:
            sql += " AND j.deliberation_id = ?"
            params.append(deliberation_id)
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        try:
            with self._get_connection() as conn:
                cursor = conn.execute(sql, params)
                return [dict(row) for row in cursor.fetchall()]
        except Exception as e:
            print(f"⚠️  Journal search failed for '{clean_query}': {e}")
            return []

    # =====================================================================
    # MEMORY ENTRY METHODS (new in v2.3)
    # =====================================================================


    def _compute_jaccard_similarity(self, text1: str, text2: str) -> float:
        """Compute Jaccard similarity between two texts.
        
        Jaccard similarity = |A ∩ B| / |A ∪ B|
        where A and B are sets of words from each text.
        """
        import re
        # Extract words (alphanumeric, 3+ chars)
        words1 = set(w.lower() for w in re.findall(r'\b[a-zA-Z0-9]{3,}\b', text1))
        words2 = set(w.lower() for w in re.findall(r'\b[a-zA-Z0-9]{3,}\b', text2))
        
        if not words1 or not words2:
            return 0.0
        
        intersection = len(words1 & words2)
        union = len(words1 | words2)
        
        if union == 0:
            return 0.0
        
        return intersection / union

    def _find_similar_memories(self, content: str, threshold: float = 0.8) -> List[Tuple[str, float]]:
        """Find existing memories similar to the given content.
        
        Uses FTS5 for efficient candidate retrieval, then computes
        Jaccard similarity on candidates.
        
        Returns list of (memory_id, similarity) tuples above threshold,
        sorted by similarity descending.
        """
        import re
        # Build FTS5 query from content words (3+ chars only). Drop the
        # FTS5 boolean keywords (OR/AND/NOT/NEAR) — a content word like
        # "NOT" left in the OR-joined query parses as an operator and
        # raises "fts5: syntax error near NOT", which silently dropped
        # memory entries during the 2026-05-28 bring-up. Same keyword set
        # as sanitize_fts_query().
        fts5_keywords = {"OR", "AND", "NOT", "NEAR"}
        words = [w for w in re.findall(r'\b[a-zA-Z0-9]{3,}\b', content)
                 if w.upper() not in fts5_keywords]
        if len(words) < 3:
            return []

        fts_query = " OR ".join(words[:20])  # Limit to first 20 words for performance
        
        candidates = []
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT id, content FROM memory_entries WHERE id IN (SELECT id FROM memory_entries_fts WHERE memory_entries_fts MATCH ?)",
                (fts_query,)
            )
            for row in cursor.fetchall():
                similarity = self._compute_jaccard_similarity(content, row["content"])
                if similarity >= threshold:
                    candidates.append((row["id"], similarity))
        
        # Sort by similarity descending
        candidates.sort(key=lambda x: x[1], reverse=True)
        return candidates

    def create_memory_entry(
        self,
        content: str,
        category: str,
        tags: str,
        source_refs: str = "",
        source_timestamp: Optional[str] = None,
        weight: float = 1.0,
        supersedes: Optional[str] = None,
        check_duplicates: bool = True,
        goal_id: Optional[str] = None,
    ) -> dict:
        """Create a memory entry. Returns dict with id, is_duplicate, existing_id.

        Args:
            source_timestamp: When the original event happened (not when this
                entry was created). Populated from the chronicle batch timestamps.
            supersedes: If set, marks the old entry as superseded.
            check_duplicates: If True, check for similar existing entries before inserting.
            goal_id: Tag this memory to a specific goal so context.py's
                tiered retrieval can prefer goal-lineage matches.

        Returns:
            dict with keys: "id" (str), "is_duplicate" (bool), "existing_id" (Optional[str])
        """
        import re

        # Check for duplicates if enabled and content is long enough
        if check_duplicates:
            word_count = len(re.findall(r'\b[a-zA-Z0-9]{3,}\b', content))
            if word_count >= 10:
                similar = self._find_similar_memories(content, threshold=0.8)
                if similar:
                    existing_id, similarity = similar[0]
                    # Bump weight of existing entry
                    self.bump_memory_weight(existing_id, amount=0.5)
                    print(f"[DB] Duplicate detected, skipping (similarity: {similarity:.2f}) -> {existing_id}")
                    return {"id": existing_id, "is_duplicate": True, "existing_id": existing_id}

        mem_id = make_id("mem")

        # GROUNDING_AUDIT F5: supersession is a true-memory silencer — the
        # writer (the consolidator, with a documented record of false
        # facts, §49) could name ANY memory id and flip it retrieval-
        # invisible. Silencing now requires overlap evidence: the new
        # content must actually be about the same thing as the old
        # (Jaccard over significant words ≥ 0.3). Below threshold — or the
        # old entry missing/inactive — the new entry is stored WITHOUT
        # silencing the old, loudly: two contradicting memories coexisting
        # is recoverable; a true memory silenced by an unrelated one is
        # the corruption-worse-than-loss case (§58 addendum).
        if supersedes:
            old = self.get_memory_entry(supersedes)
            if old is None or old.get("status") != "active":
                print(f"⚠️  [SUPERSEDE_REFUSED] {supersedes} "
                      f"{'not found' if old is None else 'not active'} — "
                      f"storing new entry without silencing anything.")
                supersedes = None
            else:
                w_old = set(re.findall(r"\b[a-zA-Z0-9]{3,}\b",
                                       (old.get("content") or "").lower()))
                w_new = set(re.findall(r"\b[a-zA-Z0-9]{3,}\b",
                                       content.lower()))
                union = w_old | w_new
                sim = (len(w_old & w_new) / len(union)) if union else 0.0
                if sim < 0.3:
                    print(f"⚠️  [SUPERSEDE_REFUSED] {supersedes}: content "
                          f"overlap {sim:.2f} < 0.30 — the new entry does "
                          f"not appear to be about the same thing. Storing "
                          f"it WITHOUT silencing the old; both now coexist "
                          f"(contradiction left visible on purpose).")
                    supersedes = None

        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO memory_entries
                   (id, content, category, tags, source_refs, source_timestamp, weight, status, goal_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)""",
                (mem_id, content, category, tags, source_refs, source_timestamp, weight, goal_id)
            )

            if supersedes:
                conn.execute(
                    """UPDATE memory_entries
                       SET status = 'superseded', superseded_by = ?
                       WHERE id = ? AND status = 'active'""",
                    (mem_id, supersedes)
                )
                print(f"[DB] Memory {supersedes} superseded by {mem_id}")

            conn.commit()

        print(f"[DB] Created memory {mem_id} [{category}]: {content[:60]}")
        return {"id": mem_id, "is_duplicate": False, "existing_id": None}

    def get_memory_entry(self, mem_id: str) -> Optional[dict]:
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT * FROM memory_entries WHERE id = ?", (mem_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def search_memories(self, query: str, limit: int = 10, active_only: bool = True) -> list[dict]:
        """FTS5 search on memory entries. Returns ranked results."""
        clean_query = sanitize_fts_query(query)
        if not clean_query:
            return []

        status_filter = "AND m.status = 'active'" if active_only else ""
        sql = f"""
            SELECT m.*, rank FROM memory_entries m
            JOIN memory_entries_fts ON m.rowid = memory_entries_fts.rowid
            WHERE memory_entries_fts MATCH ?
            {status_filter}
            ORDER BY (rank * m.weight) ASC
            LIMIT ?
        """
        try:
            with self._get_connection() as conn:
                cursor = conn.execute(sql, (clean_query, limit))
                return [dict(row) for row in cursor.fetchall()]
        except Exception as e:
            print(f"⚠️  Memory search failed for '{clean_query}': {e}")
            return []

    def get_active_memories_for_goals(
        self, goal_ids, limit: int = 10
    ) -> list[dict]:
        """Active memories tagged with any goal in ``goal_ids``, best first.

        Ordered by weight then recency — NOT by term match. This is the
        lineage-first leg of context.py's tiered retrieval (OPEN_ITEMS #4b):
        FTS search only surfaces a goal's own memories when they happen to
        share vocabulary with the query, so a goal whose record is worded
        differently reads as global_fallback despite having a non-empty
        lineage pool. Pulling the pool directly guarantees the goal's own
        memories are candidates regardless of term overlap; the caller
        fuses them with the FTS results and lets the tier sort rank.
        """
        ids = [g for g in (goal_ids or []) if g]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        sql = f"""
            SELECT * FROM memory_entries
            WHERE status = 'active' AND goal_id IN ({placeholders})
            ORDER BY weight DESC, COALESCE(source_timestamp, created_at) DESC
            LIMIT ?
        """
        with self._get_connection() as conn:
            cursor = conn.execute(sql, (*ids, limit))
            return [dict(row) for row in cursor.fetchall()]

    def get_pinned_memories(self) -> list[dict]:
        """Get all pinned memory entries."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM memory_entries WHERE pinned = 1 AND status = 'active' ORDER BY created_at ASC"
            )
            return [dict(row) for row in cursor.fetchall()]

    def pin_memory(self, mem_id: str) -> bool:
        """Pin a memory entry. Returns False without pinning when the pin
        budget is full (max 8), and — since the audit proposal #42 in
        docs/STATE_TRANSITION_AUDIT — when mem_id names no row, or a row
        whose status is not 'active'. The UPDATE below has always been
        guarded on status, so pinning a superseded or decayed entry was
        already a no-op; what changed is that it now says so instead of
        returning True. Do not "simplify" this back to a bare return: the
        rowcount IS the outcome, and every sibling mutator in this file
        reports it the same way (:1426, :2658, :3351, :3952, :3971)."""
        current_pins = self.get_pinned_memories()
        if len(current_pins) >= 8:
            print(f"⚠️  Pin budget exceeded (max 8). Unpin something first.")
            return False

        with self._get_connection() as conn:
            cursor = conn.execute(
                "UPDATE memory_entries SET pinned = 1 WHERE id = ? AND status = 'active'",
                (mem_id,)
            )
            conn.commit()
            pinned = cursor.rowcount > 0
        if pinned:
            print(f"[DB] Pinned memory {mem_id}")
        else:
            print(f"⚠️  [DB] Pin no-op: {mem_id} is absent or not active.")
        return pinned

    def unpin_memory(self, mem_id: str):
        """Unpin a memory entry."""
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE memory_entries SET pinned = 0 WHERE id = ?",
                (mem_id,)
            )
            conn.commit()
        print(f"[DB] Unpinned memory {mem_id}")

    def touch_memory(self, mem_id: str):
        """Update access tracking for a memory entry (retrieved or recalled)."""
        with self._get_connection() as conn:
            conn.execute(
                """UPDATE memory_entries
                   SET access_count = access_count + 1,
                       last_accessed = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (mem_id,)
            )
            conn.commit()

    def bump_memory_weight(self, mem_id: str, amount: float = 0.5,
                           cap: float = 3.0):
        """Increase weight of a memory entry (e.g., when re-extracted from
        chronicle), capped.

        GROUNDING_AUDIT F10: the duplicate path bumps +0.5 per re-emission,
        so a false fact the consolidator keeps re-deriving climbs the
        retrieval ranking by repetition alone — repetition is not evidence
        (Law 1). The cap bounds repetition-driven growth (default 3.0 ≈
        four bumps from baseline); weights above the cap (set deliberately,
        e.g. seeded memories) are left where they are, never reduced.
        """
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE memory_entries SET weight = MIN(weight + ?, MAX(weight, ?)) "
                "WHERE id = ?",
                (amount, cap, mem_id)
            )
            conn.commit()

    # =====================================================================
    # CONSOLIDATION METHODS (new in v2.3)
    # =====================================================================

    def get_consolidation_cursor(self) -> dict:
        """Get the current consolidation cursor position."""
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT * FROM consolidation_state WHERE id = 1")
            row = cursor.fetchone()
            return dict(row) if row else {"last_message_id": 0, "last_task_updated_at": "1970-01-01 00:00:00"}

    def get_unconsolidated_messages(self, limit: int = 10) -> list[dict]:
        """Get messages not yet processed by consolidation."""
        cursor_state = self.get_consolidation_cursor()
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM messages WHERE id > ? ORDER BY id ASC LIMIT ?",
                (cursor_state["last_message_id"], limit)
            )
            return [dict(row) for row in cursor.fetchall()]

    def get_unconsolidated_tasks(self, limit: int = 5) -> list[dict]:
        """Get completed/failed tasks not yet processed by consolidation."""
        cursor_state = self.get_consolidation_cursor()
        with self._get_connection() as conn:
            cursor = conn.execute(
                """SELECT id, goal, goal_id, result_summary, reviewer_verdict,
                          status, context_blob, updated_at
                   FROM tasks
                   WHERE status IN ('done', 'failed', 'stuck')
                     AND updated_at > ?
                   ORDER BY updated_at ASC
                   LIMIT ?""",
                (cursor_state["last_task_updated_at"], limit)
            )
            return [dict(row) for row in cursor.fetchall()]

    def advance_consolidation_cursor(self, last_message_id: int, last_task_updated_at: str):
        """Advance the cursor after successful consolidation."""
        with self._get_connection() as conn:
            conn.execute(
                """UPDATE consolidation_state
                   SET last_message_id = MAX(last_message_id, ?),
                       last_task_updated_at = MAX(last_task_updated_at, ?)
                   WHERE id = 1""",
                (last_message_id, last_task_updated_at)
            )
            conn.commit()

    def has_unconsolidated_data(self) -> bool:
        """Quick check: is there anything to consolidate?"""
        msgs = self.get_unconsolidated_messages(limit=1)
        if msgs:
            return True
        tasks = self.get_unconsolidated_tasks(limit=1)
        return bool(tasks)

    # =====================================================================
    # AGENT CONTEXT LOGGING METHODS (new in v2.4)
    # =====================================================================

    def log_agent_context(self, agent_type: str, task_id: Optional[str], 
                          invocation_type: str, context_sections: dict,
                          total_tokens: int, full_context_text: str) -> str:
        """Log the context sent to an agent for diagnostic purposes.
        
        Args:
            agent_type: Type of agent ('brainstormer', 'worker', 'reviewer')
            task_id: Associated task ID (nullable)
            invocation_type: Specific invocation type (e.g., 'brainstormer_full', 'worker_execution')
            context_sections: Dict with section names as keys, each containing {content_preview: str, tokens: int}
            total_tokens: Total token count
            full_context_text: Complete context text sent to agent
            
        Returns:
            log_id: The ID of the created log entry
        """
        import os
        # Check if logging is disabled
        if os.environ.get("MINI_LOG_AGENT_CONTEXT", "true").lower() == "false":
            return ""
        
        log_id = make_id("ctxlog")
        context_sections_json = json.dumps(context_sections)
        
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO agent_context_logs 
                   (id, agent_type, task_id, invocation_type, context_sections, total_tokens, full_context_text)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (log_id, agent_type, task_id, invocation_type, context_sections_json, total_tokens, full_context_text)
            )
            conn.commit()
        return log_id

    def get_agent_context_logs(self, agent_type: Optional[str] = None, 
                               task_id: Optional[str] = None, limit: int = 100) -> list[dict]:
        """Retrieve agent context logs with optional filtering.
        
        Args:
            agent_type: Filter by agent type (optional)
            task_id: Filter by task ID (optional)
            limit: Maximum number of logs to return
            
        Returns:
            List of log entries as dictionaries
        """
        query = "SELECT * FROM agent_context_logs WHERE 1=1"
        params = []
        
        if agent_type:
            query += " AND agent_type = ?"
            params.append(agent_type)
        if task_id:
            query += " AND task_id = ?"
            params.append(task_id)
        
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        
        with self._get_connection() as conn:
            cursor = conn.execute(query, params)
            rows = cursor.fetchall()
            result = []
            for row in rows:
                row_dict = dict(row)
                # Parse JSON context_sections
                if row_dict.get("context_sections"):
                    try:
                        row_dict["context_sections"] = json.loads(row_dict["context_sections"])
                    except json.JSONDecodeError:
                        pass
                result.append(row_dict)
            return result

    def get_context_log_stats(self) -> dict:
        """Get summary statistics for agent context logs.
        
        Returns:
            Dict with total logs, breakdown by agent_type, and average context size
        """
        with self._get_connection() as conn:
            # Total count
            cursor = conn.execute("SELECT COUNT(*) as total FROM agent_context_logs")
            total = cursor.fetchone()["total"]
            
            # Count by agent_type
            cursor = conn.execute(
                """SELECT agent_type, COUNT(*) as count, 
                   AVG(total_tokens) as avg_tokens,
                   MAX(total_tokens) as max_tokens,
                   MIN(total_tokens) as min_tokens
                   FROM agent_context_logs 
                   GROUP BY agent_type"""
            )
            by_agent = {}
            for row in cursor.fetchall():
                by_agent[row["agent_type"]] = {
                    "count": row["count"],
                    "avg_tokens": round(row["avg_tokens"] or 0, 2),
                    "max_tokens": row["max_tokens"],
                    "min_tokens": row["min_tokens"]
                }
            
            # Overall average
            cursor = conn.execute("SELECT AVG(total_tokens) as avg FROM agent_context_logs")
            overall_avg = round(cursor.fetchone()["avg"] or 0, 2)
            
            return {
                "total_logs": total,
                "by_agent_type": by_agent,
                "overall_avg_tokens": overall_avg
            }

    # =====================================================================
    # HEARTBEAT METHODS (new in v2.3 - watchdog heartbeat tracking)
    # =====================================================================

    def write_heartbeat(self, component: str, task_id: Optional[str] = None, metadata: Optional[dict] = None):
        """Write a heartbeat timestamp for a component.
        
        Args:
            component: Component name (e.g., 'cognitive_pipeline', 'watchdog')
            task_id: Optional current task being processed
            metadata: Optional dict of additional metadata
        """
        meta_dict = metadata or {}
        if task_id:
            meta_dict["task_id"] = task_id
        meta_json = json.dumps(meta_dict) if meta_dict else None
        with self._get_connection() as conn:
            conn.execute(
                """INSERT INTO system_heartbeats (id, component, last_beat, metadata)
                   VALUES (?, ?, CURRENT_TIMESTAMP, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       last_beat = CURRENT_TIMESTAMP,
                       metadata = excluded.metadata""",
                (component, component, meta_json)
            )
            conn.commit()

    def get_heartbeat_age_seconds(self, component: str) -> int:
        """Get how many seconds since the last heartbeat for a component.
        
        Returns:
            Seconds since last heartbeat, or 999999 if no heartbeat found
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                """SELECT strftime('%s', last_beat) as last_beat_ts
                   FROM system_heartbeats
                   WHERE id = ?""",
                (component,)
            )
            row = cursor.fetchone()
            if not row or not row["last_beat_ts"]:
                return 999999
            
            cursor = conn.execute("SELECT strftime('%s', 'now') as now_ts")
            now_ts = cursor.fetchone()["now_ts"]
            return int(now_ts) - int(row["last_beat_ts"])

    def get_heartbeat(self, component: str) -> Optional[dict]:
        """Get the full heartbeat record for a component."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM system_heartbeats WHERE id = ?",
                (component,)
            )
            row = cursor.fetchone()
            if row:
                result = dict(row)
                if result.get("metadata"):
                    try:
                        result["metadata"] = json.loads(result["metadata"])
                    except json.JSONDecodeError:
                        pass
                return result
            return None

    def heartbeat_table_exists(self) -> bool:
        """Check if the system_heartbeats table exists."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='system_heartbeats'"
            )
            return cursor.fetchone() is not None

# ---------------------------------------------------------------
# Global traps store (Part 5). Carried across from the 2026-08-21
# [ctOS] promotions: run_cognitive.py's trap_write tool calls
# MiniDatabase.append_trap, which delegates to the module-level
# append_trap below. The four *_failure_event* helpers that arrived
# in the same promotion are NOT carried over — nothing referenced
# them; recover from badb00c if wanted.
# ---------------------------------------------------------------
def get_traps(conn: sqlite3.Connection) -> dict:
    """Return the latest global traps entry."""
    try:
        with conn:
            cursor = conn.execute(
                "SELECT content FROM traps ORDER BY id DESC LIMIT 1"
            )
            row = cursor.fetchone()
            if row:
                # Index by position, not name: callers hand us raw sqlite3
                # connections with no row_factory, where row is a plain
                # tuple and row["content"] raises TypeError.
                return {"content": row[0]}
            return {"content": ""}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def write_trap(conn: sqlite3.Connection, content: str) -> str:
    """Write global traps content (always id=1)."""
    if len(content) > TRAPS_CHAR_CAP:
        return json.dumps({
            "error": "traps cap exceeded",
            "chars": len(content),
            "cap": TRAPS_CHAR_CAP,
            "hint": "distill before writing; the traps store is meant to hold decisions and intent, not raw evidence",
        })
    try:
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO traps (id, content, created_at) VALUES (1, ?, ?)",
                (content, time.time()),
            )
        return json.dumps({"ok": True, "chars": len(content)})
    except Exception as e:
        return json.dumps({"error": f"{type(e).__name__}: {e}"})


def append_trap(conn: sqlite3.Connection, text: str) -> str:
    """Append text to the global traps store."""
    # get_traps returns {"content": ...} on success but {"error": ...} on any
    # exception, so indexing ["content"] blind raises KeyError. It does today:
    # NOTHING in production creates the `traps` table (the only CREATE TABLE
    # is in tests/test_trap_query.py, an untracked salvage file), so the SELECT
    # raises "no such table" on every call. Degrade to the tool's normal error
    # JSON instead of killing the whole cycle — a missing feature should read
    # as a failed tool call, not a crashed brainstormer turn.
    # The schema migration is a genuine gap, not fixed here: inventing the
    # table shape from a test fixture is Jason's call, not a merge's.
    snapshot = get_traps(conn)
    if "content" not in snapshot:
        return json.dumps({
            "error": snapshot.get("error", "traps store unavailable"),
            "hint": "the `traps` table has no migration in production; "
                    "trap_write cannot work until one exists",
        })
    existing = snapshot["content"]
    projected = len(existing) + len(text) + (1 if existing else 0)
    if projected > TRAPS_CHAR_CAP:
        return json.dumps({
            "error": "traps cap would be exceeded by append",
            "existing_chars": len(existing),
            "appending_chars": len(text),
            "projected_chars": projected,
            "cap": TRAPS_CHAR_CAP,
            "hint": "rewrite the pad with write_trap to compress, or drop stale notes before appending more",
        })
    new_content = existing + ("\n" if existing else "") + text
    try:
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO traps (id, content, created_at) VALUES (1, ?, ?)",
                (new_content, time.time()),
            )
        return json.dumps({
            "ok": True,
            "appended_chars": len(text),
            "total_chars": projected,
        })
    except Exception as e:
        return json.dumps({"error": f"{type(e).__name__}: {e}"})


def trap_query(conn: sqlite3.Connection, query: str, limit: int = 5) -> dict:
    """FTS5 full-text search over the global traps store.

    Mirrors search_journal's accessor style: sanitize the query, early-return
    an empty result on nothing searchable, JOIN the base table to the fts
    index on rowid, rank-order, and never raise on a malformed query.

    Returns {'count', 'results', 'query'} on success (query is the ORIGINAL
    unsanitized string) or {'error', 'query'} if the MATCH still fails.
    Column access is by index so a plain sqlite3 connection works (no
    row_factory assumption).
    """
    clean = sanitize_fts_query(query)
    if not clean:
        return {"count": 0, "results": [], "query": query}
    try:
        cursor = conn.execute(
            """
            SELECT t.id, t.content, t.created_at
            FROM traps t
            JOIN traps_fts ON t.id = traps_fts.rowid
            WHERE traps_fts MATCH ?
            ORDER BY rank
            LIMIT ?
            """,
            (clean, limit),
        )
        rows = cursor.fetchall()
        results = [
            {"id": row[0], "content": row[1], "created_at": row[2]}
            for row in rows
        ]
        return {"count": len(results), "results": results, "query": query}
    except Exception as e:
        return {"error": str(e), "query": query}
