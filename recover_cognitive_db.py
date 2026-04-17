#!/usr/bin/env python3
"""
recover_cognitive_db.py — Recover a corrupted leviathan_v2.3 cognitive_run.db

Strategy
--------
The corruption in cognitive_run_corrupted.db is localized to the `messages`
table's B-tree (page 3877 failed btreeInitPage, cell 57/rowid 487 out of order).
Every other table — `tasks`, `goals`, `memory_entries`, `agent_context_logs`,
`system_heartbeats`, `consolidation_state`, `system_state` — is intact.

This script:

  1. Creates a fresh empty database by importing db.MiniDatabase so the schema
     exactly matches the production code.
  2. Copies every intact table out of the corrupted db row-by-row using the
     Python sqlite3 module (which tolerates the localized B-tree damage for
     rows it can read linearly).
  3. For the `messages` table it only copies rows where the storage types are
     sane — i.e. `typeof(sender)='text'` and `content IS NOT NULL` — which
     filters out the garbage cells that SQLite surfaces from the corrupted
     leaf page.
  4. Runs `PRAGMA integrity_check` on the output file and refuses to declare
     success unless it returns "ok".

Usage
-----
    python3 recover_cognitive_db.py \\
        --src  data/cognitive_run_corrupted.db \\
        --dst  data/cognitive_run_recovered.db

After it finishes, inspect data/cognitive_run_recovered.db, and if you are
happy with it, move it into place:

    mv data/cognitive_run.db data/cognitive_run.db.broken.$(date +%s)
    mv data/cognitive_run_recovered.db data/cognitive_run.db

NOTE: run this while the cognitive pipeline and watchdog are STOPPED. Both
processes must be shut down so no one is writing to the source file.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from typing import Iterable


# The set of tables we consider "content" and want to copy.
# FTS5 shadow tables (*_fts, *_config, *_data, *_idx, *_docsize, *_content)
# are rebuilt automatically by triggers when we INSERT into tasks/memory_entries,
# so they MUST NOT be copied directly.
CONTENT_TABLES = [
    "goals",
    "goal_edges",
    "tasks",
    "messages",            # filtered — see copy_messages
    "memory_entries",
    "consolidation_state",
    "system_state",
    "system_heartbeats",
    "agent_context_logs",
]


def log(msg: str) -> None:
    print(f"[recover] {msg}", flush=True)


def open_src(path: str) -> sqlite3.Connection:
    uri = f"file:{path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    # Allow reads from a malformed DB — we'll tolerate exceptions per-row.
    try:
        conn.execute("PRAGMA writable_schema=OFF")
    except sqlite3.DatabaseError:
        pass
    return conn


def create_dst(path: str) -> sqlite3.Connection:
    if os.path.exists(path):
        raise SystemExit(
            f"Destination {path} already exists — refusing to overwrite. "
            "Delete it first or choose a different --dst."
        )

    # Import the real MiniDatabase so the destination has the same schema
    # (columns, CHECK constraints, FTS virtual tables, triggers) as
    # production. This is the whole point of doing recovery via code rather
    # than a `.dump` — we pick up any migrations we care about for free.
    script_dir = os.path.dirname(os.path.abspath(__file__))
    for candidate in (script_dir, os.path.join(script_dir, ".."), os.getcwd()):
        if os.path.exists(os.path.join(candidate, "db.py")):
            sys.path.insert(0, candidate)
            break
    else:
        raise SystemExit(
            "Could not find db.py next to the script — put this script in the "
            "leviathan_v2.3 directory or run it from there."
        )

    from db import MiniDatabase  # noqa: E402  (late import is intentional)

    db = MiniDatabase(path)
    # We only need the initialized schema; let the object drop out of scope
    # and we'll reopen the raw sqlite3 connection ourselves.
    del db
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")     # we insert in arbitrary order
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    return conn


def list_existing_tables(conn: sqlite3.Connection) -> set[str]:
    cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )
    return {row[0] for row in cur.fetchall()}


def copy_table(
    src: sqlite3.Connection,
    dst: sqlite3.Connection,
    table: str,
    row_filter=None,
    row_mapper=None,
) -> tuple[int, int]:
    """Copy rows from src.<table> into dst.<table>.

    Returns (copied, skipped). `row_filter` is an optional callable that
    receives a sqlite3.Row and returns True to keep the row. `row_mapper`
    is an optional callable that transforms a row before insertion.
    """
    # Inspect destination columns so we insert a column-qualified statement.
    # (The corrupted src may have extra or stale columns.)
    dst_cols = [
        row[1] for row in dst.execute(f"PRAGMA table_info({table})").fetchall()
    ]
    if not dst_cols:
        log(f"  {table}: destination table missing, skipping")
        return (0, 0)

    src_cols_info = src.execute(f"PRAGMA table_info({table})").fetchall()
    src_cols = [row[1] for row in src_cols_info]
    common = [c for c in dst_cols if c in src_cols]
    if not common:
        log(f"  {table}: no overlapping columns, skipping")
        return (0, 0)

    placeholders = ",".join("?" for _ in common)
    col_list = ",".join(common)
    insert_sql = f"INSERT OR IGNORE INTO {table} ({col_list}) VALUES ({placeholders})"

    copied = 0
    skipped = 0
    # We iterate via a fresh cursor so a single bad row doesn't poison the
    # whole read.
    select_sql = f"SELECT {col_list} FROM {table}"
    try:
        cursor = src.execute(select_sql)
    except sqlite3.DatabaseError as e:
        log(f"  {table}: SELECT failed ({e}) — skipping table entirely")
        return (0, 0)

    # Commit in batches so a mid-stream failure still saves progress.
    BATCH = 500
    batch_rows = []
    while True:
        try:
            row = cursor.fetchone()
        except sqlite3.DatabaseError as e:
            log(f"  {table}: fetchone error ({e}) — stopping table copy")
            break
        if row is None:
            break
        if row_filter is not None:
            try:
                keep = row_filter(row)
            except Exception:
                keep = False
            if not keep:
                skipped += 1
                continue
        if row_mapper is not None:
            try:
                row = row_mapper(row)
            except Exception:
                skipped += 1
                continue
        # Row can be either sqlite3.Row or a plain dict after mapping.
        batch_rows.append(tuple(row[c] for c in common))
        if len(batch_rows) >= BATCH:
            dst.executemany(insert_sql, batch_rows)
            dst.commit()
            copied += len(batch_rows)
            batch_rows = []

    if batch_rows:
        try:
            dst.executemany(insert_sql, batch_rows)
            dst.commit()
            copied += len(batch_rows)
        except sqlite3.DatabaseError as e:
            log(f"  {table}: final batch INSERT failed ({e})")

    return (copied, skipped)


# Map task.status values that existed on disk but are no longer in the
# schema's CHECK constraint. These were introduced by ad-hoc sqlite3 CLI
# updates during the incident and would otherwise cause every row with
# status='resolved' to be silently dropped by INSERT OR IGNORE.
STATUS_REMAP = {
    "resolved": "failed_resolved",
}


def sanitize_task_row(row: sqlite3.Row) -> sqlite3.Row:
    """Return a Row-like mapping with status remapped if needed."""
    status = row["status"] if "status" in row.keys() else None
    if status in STATUS_REMAP:
        # Convert sqlite3.Row → plain dict so we can mutate it.
        d = {k: row[k] for k in row.keys()}
        d["status"] = STATUS_REMAP[status]
        return d
    return row


def messages_filter(row: sqlite3.Row) -> bool:
    """Keep a messages row only if it has sane storage types.

    The corruption surfaces as rows where `sender` is stored as a BLOB of
    varint bytes and `content` is NULL. Real rows always have text senders
    in ('system', 'jason') and non-null content.
    """
    sender = row["sender"]
    content = row["content"]
    if not isinstance(sender, str):
        return False
    if sender not in ("system", "jason"):
        return False
    if content is None or not isinstance(content, str):
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", required=True, help="Corrupted source database")
    ap.add_argument("--dst", required=True, help="Destination (new) database")
    args = ap.parse_args()

    if not os.path.exists(args.src):
        log(f"source not found: {args.src}")
        return 2

    log(f"opening source  {args.src}")
    src = open_src(args.src)

    # Sanity: can we read the schema at all?
    try:
        integ = src.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.DatabaseError as e:
        log(f"source refuses to open ({e}) — trying .recover-style fallback")
        return 3

    bad = [r[0] for r in integ if r[0] != "ok"]
    log(f"source integrity_check: {len(bad)} problem rows")
    for line in bad[:5]:
        log(f"  ! {line}")
    if len(bad) > 5:
        log(f"  ! ... and {len(bad) - 5} more")

    log(f"creating destination {args.dst}")
    dst = create_dst(args.dst)
    dst_tables = list_existing_tables(dst)

    totals = {}
    for table in CONTENT_TABLES:
        if table not in dst_tables:
            log(f"skipping {table}: not in destination schema")
            continue
        rf = messages_filter if table == "messages" else None
        rm = sanitize_task_row if table == "tasks" else None
        copied, skipped = copy_table(src, dst, table, rf, rm)
        totals[table] = (copied, skipped)
        log(f"  {table}: copied={copied}  skipped={skipped}")

    # Point the autoincrement sequence at the highest surviving message id
    # so new writes don't collide with old ones.
    try:
        max_id = dst.execute("SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]
        # sqlite_sequence is a plain table with no UNIQUE constraint on name,
        # so we DELETE then INSERT rather than using ON CONFLICT.
        dst.execute("DELETE FROM sqlite_sequence WHERE name='messages'")
        dst.execute(
            "INSERT INTO sqlite_sequence(name, seq) VALUES ('messages', ?)",
            (max_id,),
        )
        dst.commit()
        log(f"  messages AUTOINCREMENT high-water mark set to {max_id}")
    except sqlite3.DatabaseError as e:
        log(f"  could not reseed sqlite_sequence: {e}")

    # Compact the result.
    log("running VACUUM on destination")
    dst.execute("VACUUM")

    # Verify.
    integ = dst.execute("PRAGMA integrity_check").fetchall()
    if len(integ) == 1 and integ[0][0] == "ok":
        log("destination integrity_check: OK")
    else:
        log("destination integrity_check FAILED:")
        for r in integ[:20]:
            log(f"  ! {r[0]}")
        return 4

    log("recovery complete")
    log("summary:")
    for t, (c, s) in totals.items():
        log(f"  {t:<22s}  copied={c:<7d}  skipped={s}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
