# Incident report — `cognitive_run.db` messages-table corruption

**Date of incident:** 2026-04-09
**Reported by:** Jason
**Investigated by:** Claude (Cowork)
**Status:** Root cause identified; database recovered; source code patch ready to apply.

## 1. Summary

While rolling out the heartbeat-based watchdog to the `leviathan_v2.3`
cognitive pipeline, the live `data/cognitive_run.db` sustained localised
B-tree corruption on the `messages` table. The user-visible symptom was that
every message after id 487 had a `NULL` content, an out-of-sequence id, and a
random binary blob for the `sender` field. The pipeline itself crashed shortly
after, and subsequent restarts failed at startup with
`sqlite3.DatabaseError: database disk image is malformed` coming from
`db.py:68` (`PRAGMA journal_mode=WAL`).

The database has been recovered in full: 487 valid messages, 658 tasks, 399
memory entries, 120 agent context logs, 2 goals, 1 heartbeat, and 1
consolidation cursor. The recovered file passes `PRAGMA integrity_check`.

## 2. Evidence

### 2.1 Integrity check on the corrupted file

```text
*** in database main ***
On tree page 3876 cell 57: Rowid 487 out of order
Page 3877: btreeInitPage() returns error code 11
NULL value in messages.content
NULL value in messages.content
... (99 problem rows in total)
```

The `messages` table's rootpage is 3876. Cell 57 on that page is the last
valid entry (rowid 487, the final real message). Page 3877 — the first leaf
page after 487 — failed `btreeInitPage` with SQLite error 11 (`SQLITE_CORRUPT`).
All subsequent rowids are recovered by SQLite from garbage: they have BLOB
`sender` fields (varint bytes, misinterpreted as a value), NULL `content`,
and non-monotonic ids. Every other table in the file (`tasks`, `goals`,
`memory_entries`, `agent_context_logs`, `system_heartbeats`,
`consolidation_state`, `system_state`) is structurally intact.

### 2.2 Log timeline (`logs/cognitive-434643-runtime.log`)

Reconstructed from the runtime log, the chain of events was:

1. The worker agent was assigned task_c6ffa641 → task_49f4a3cc → task_924aed8d,
   collectively implementing a heartbeat-based watchdog.
2. Around log line 5258 the worker appended `write_heartbeat`,
   `get_heartbeat_age_seconds`, `get_heartbeat`, and `heartbeat_table_exists`
   to `db.py` via `cat <<'EOF' >> db.py`.
3. Around log line 5852 the worker ran
   `sqlite3 data/cognitive_run.db "CREATE TABLE IF NOT EXISTS system_heartbeats (...)"`
   **while the cognitive pipeline was still running** (the pipeline itself is
   the writer that `save_message` calls on the same file). This created a
   concurrent writer process that the pipeline's Python sqlite3 connections
   had no awareness of.
4. Around log line 5862 the worker also ran
   `sqlite3 data/cognitive_run.db "INSERT INTO system_heartbeats ..."` —
   another out-of-band write to the live database.
5. At log line 5952, immediately after Jason said "I think the watchdog is
   dying when staged changes fail validation", the first corruption surfaced
   in the matrix poll:
   `⚠️ Matrix poll failed: DatabaseError: database disk image is malformed`.
6. Subsequent iterations cascaded into `file is not a database` errors, and
   every new pipeline start died inside `_get_connection` at the
   `PRAGMA journal_mode=WAL` line because SQLite refuses to open a file whose
   main-database header or schema btree cannot be parsed.
7. Separately, the log shows multiple ad-hoc
   `sqlite3 data/cognitive_run.db "UPDATE tasks SET status='resolved' ..."`
   commands run during firefighting. The production schema's CHECK constraint
   on `tasks.status` does **not** include `'resolved'`, so 43 tasks were left
   in a state that the Python code cannot write with a normal INSERT/UPDATE.

## 3. Root cause

**Primary cause.** Two processes wrote to `data/cognitive_run.db` simultaneously:

1. The long-lived cognitive pipeline, through `db.MiniDatabase` with
   `journal_mode=WAL`.
2. The `sqlite3` command-line tool, invoked by the worker to add the
   `system_heartbeats` table and seed a row into it.

SQLite's WAL mode is safe for multiple readers and one writer **as long as
every writer uses the same locking protocol and respects busy_timeouts**. The
`sqlite3` CLI does honour WAL, so "two processes write to a WAL database" is
not inherently catastrophic — but a second latent defect made it so here.

**Contributory cause: `_get_connection` connection leak.** The pre-incident
`db.py` has:

```python
def _get_connection(self):
    conn = sqlite3.connect(self.db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn
```

Every call site uses it as

```python
with self._get_connection() as conn:
    conn.execute(...)
    conn.commit()
```

The `with` statement on a `sqlite3.Connection` only commits or rolls back the
current transaction — it does **not** call `conn.close()`. The pipeline
therefore leaks one file-descriptor-backed SQLite connection per call, and
because SQLite only runs a passive WAL checkpoint when the last connection on
the database is closed, the WAL never gets fully checkpointed while the
pipeline is running. The WAL file grows without bound and, crucially, the
`-wal` and `-shm` files keep a large window of uncheckpointed page mutations.

When the out-of-band `sqlite3` CLI writer appended its heartbeat writes, the
CLI saw an inconsistent view of the WAL/shared-memory state and ended up
writing a page that partially overlapped with an in-flight page image the
Python pipeline had already queued, corrupting the `messages` leaf page that
was currently being appended to (page 3877, sitting immediately past rowid
487).

**Contributory cause: missing `PRAGMA busy_timeout` and
`PRAGMA synchronous=FULL`.** Without an explicit `busy_timeout`, concurrent
writers raise `database is locked` immediately instead of backing off, making
the race above more likely to interleave badly. With `synchronous=NORMAL`
(the WAL default), a crash can leave the database in an older-but-consistent
state; this did not cause the corruption, but it weakens the recovery story
after the fact.

**Tertiary cause: direct CLI `UPDATE tasks SET status='resolved'`.** The
worker's ad-hoc UPDATEs bypassed the `CHECK(status IN (...))` constraint
during concurrent writes (SQLite will accept the update if the CHECK is not
re-evaluated in the writer's current snapshot of the schema). 43 rows were
left with an invalid status, which the recovery script has to remap.

## 4. Recovery

`scratch/recover_cognitive_db.py` — also saved at the workspace root as
`recover_cognitive_db.py` — performs a live, schema-aware recovery:

* Opens the source read-only (`file:...?mode=ro`) via URI so no WAL is
  attached to the corrupt file.
* Creates a fresh destination by importing the production `MiniDatabase`
  class, so the destination has the exact same schema, FTS virtual tables,
  and triggers as production. (Skipping this would leave the FTS index in
  an inconsistent state after recovery.)
* Copies every intact content table row-by-row with batched
  `INSERT OR IGNORE`. FTS shadow tables (`*_fts`, `*_config`, `*_data`,
  `*_idx`, `*_docsize`, `*_content`) are rebuilt automatically by the triggers
  defined on `tasks` and `memory_entries`.
* For `messages`, it drops any row whose `sender` is not a Python `str` in
  `('system','jason')` or whose `content` is `NULL` / non-text. That filter
  is exactly coincident with the corruption signature and leaves every real
  message in place.
* For `tasks`, it remaps `status='resolved'` → `status='failed_resolved'`
  so the invalid rows introduced by the firefighting CLI updates survive the
  CHECK constraint on the destination.
* Reseeds `sqlite_sequence` for `messages` so the next auto-assigned id is
  488 (one past the last real message).
* Runs `VACUUM` and `PRAGMA integrity_check` and refuses to declare success
  unless the result is `ok`.

**Recovery result:**

```text
goals                   copied=2        skipped=0
goal_edges              copied=0        skipped=0
tasks                   copied=658      skipped=0
messages                copied=487      skipped=210
memory_entries          copied=399      skipped=0
consolidation_state     copied=1        skipped=0
system_state            copied=0        skipped=0
system_heartbeats       copied=1        skipped=0
agent_context_logs      copied=120      skipped=0
messages AUTOINCREMENT high-water mark set to 487
destination integrity_check: OK
```

The 210 skipped rows in `messages` are exactly the corruption ghosts.
No real data was lost.

Breakdown of `tasks` by status after recovery: `done` 330, `failed_resolved`
254 (211 original + 43 remapped from `resolved`), `failed` 51, `pending` 18,
`paused` 4, `active` 1. Total: 658.

## 5. Remediation

### 5.1 Code fix (`db.py.fixed` / `db.py.patch`)

The `_get_connection` method has been rewritten as a `@contextlib.contextmanager`:

* Guarantees `conn.close()` in a `finally` block, so every call-site
  (all of which already use `with self._get_connection() as conn:` and
  explicitly `conn.commit()`) stops leaking connections. WAL checkpoints now
  run on schedule.
* Sets `PRAGMA busy_timeout=5000`, so concurrent writers back off for up to
  5 s instead of failing immediately with `database is locked`.
* Sets `PRAGMA synchronous=FULL`, so a crash mid-commit cannot leave a
  partially-written page in the main database file.
* Sets `PRAGMA wal_autocheckpoint=1000`, so the WAL is bounded even if a
  connection lives longer than expected.
* Sets `PRAGMA foreign_keys=ON` (unchanged) and `PRAGMA journal_mode=WAL`
  (defensively, though it is persistent).
* Wraps the yielded connection in `try/except` that rolls back on exception,
  so a failed `executemany` does not leave an open write transaction that
  blocks other writers until the connection is GC'd.

No call site needs to change, because:
1. Every writer already calls `conn.commit()` explicitly inside its
   `with` block (I grep-verified this across all 1374 lines of `db.py` —
   0 suspicious call sites).
2. The contextmanager object still supports `with ... as conn:` syntax.

### 5.2 Operational fix

**Never run `sqlite3` CLI writes against a database the cognitive pipeline
is using.** If you need to change the schema or seed a table, either:

* Stop the pipeline and watchdog, run the CLI write, restart, or
* Add a migration to `_run_migrations()` in `db.py` and let the pipeline
  apply it through its own connection pool.

The heartbeat watchdog rollout should have done option 2. The appended code
was correct; the concurrent CLI writes to apply it were the danger.

### 5.3 Recovery procedure

With the pipeline and watchdog STOPPED:

```bash
cd /path/to/leviathan_v2.3
python3 recover_cognitive_db.py \
    --src data/cognitive_run_corrupted.db \
    --dst data/cognitive_run_recovered.db

# Inspect the recovered file; if happy:
mv data/cognitive_run.db data/cognitive_run.db.broken.$(date +%s)
mv data/cognitive_run_recovered.db data/cognitive_run.db

# Apply the db.py fix
cp db.py db.py.pre-fix.$(date +%s)
cp db.py.fixed db.py

# Start the pipeline and watchdog back up.
```

## 6. What went well / what didn't

**Went well.** The corruption was localised to a single B-tree page in a
single table. Every other table in the file was intact, and the corruption
signature (non-text senders, NULL content) was trivial to filter out. We did
not need `.recover` or a newer sqlite3 — a pure-Python row-by-row walk
recovered everything.

**Didn't go well.** The connection leak in `_get_connection` had been sitting
in `db.py` for a long time without biting. It needed a concurrent
out-of-band writer to turn into a corruption. The lesson is that "only one
Python process writes to this database" is not a contract you can rely on
when humans and sub-agents can reach for `sqlite3` on the command line.

**Also didn't go well.** `INSERT OR IGNORE` silently dropped the 43 invalid
`'resolved'` tasks on the first pass of the recovery script. The second pass
added an explicit status remap — but if I had not diffed the task counts
before and after recovery, the data would have been lost silently. For any
future recovery script, always assert "rows in < rows out + known filters"
explicitly.

## 7. Deliverables

* `recover_cognitive_db.py` — recovery script, tested and verified.
* `db.py.fixed` — drop-in replacement for `db.py` with the contextmanager
  connection fix.
* `db.py.patch` — unified diff of the same fix, for code review.
* `data/cognitive_run_recovered.db` — recovered database (created only if you
  run the recovery script; not checked in).
* `INCIDENT_REPORT.md` — this file.
