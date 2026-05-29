#!/usr/bin/env python3
"""
fix_stale_paths.py — rewrite stale repo-path references baked into the DB.

Background
----------
The pipeline used to live at ``~/leviathan_v2.3`` and now runs from
``~/Leviathan`` (the Slurm submit dir is ``/home/j23/Leviathan``). The code
and prompts no longer reference the old path, but consolidated *memories* and
*task context* still do — so the brainstormer/worker act on stale locations
(e.g. probing ``/home/j23/leviathan_v2.3/`` or ``cd``-ing to the wrong dir).
This is a data problem, not a code problem; this script fixes the data.

Scope
-----
Rewrites text columns that feed live agent context + retrieval:
  - memory_entries: content, tags, source_refs
  - tasks:          goal, context_blob, success_criteria, worker_prompt,
                    result_summary, trajectory_log, reviewer_verdict

The ``messages`` table is intentionally LEFT UNTOUCHED — it is a historical
conversation record and should not be rewritten.

Safety
------
  * Dry-run by default. Nothing is written without ``--apply``.
  * ``--apply`` makes a timestamped backup copy of the DB file first.
  * All writes happen in a single transaction.

Usage
-----
  python3 fix_stale_paths.py                  # dry-run against default DB
  python3 fix_stale_paths.py --db /path/to/cognitive_run.db
  python3 fix_stale_paths.py --apply          # actually write (after backup)
"""

import argparse
import os
import shutil
import sqlite3
import sys
import time

# Ordered replacement pairs. Order matters: rewrite the most specific form
# first so the bare-token rule doesn't double-rewrite an already-fixed path.
DEFAULT_REPLACEMENTS = [
    ("/home/j23/leviathan_v2.3", "/home/j23/Leviathan"),
    ("~/leviathan_v2.3", "~/Leviathan"),
    ("leviathan_v2.3", "Leviathan"),
]

# table -> list of text columns to scan/rewrite. Edit here to adjust scope.
TARGETS = {
    "memory_entries": ["content", "tags", "source_refs"],
    "tasks": [
        "goal", "context_blob", "success_criteria", "worker_prompt",
        "result_summary", "trajectory_log", "reviewer_verdict",
    ],
}


def apply_replacements(value: str, replacements: list[tuple[str, str]]) -> str:
    for old, new in replacements:
        value = value.replace(old, new)
    return value


def _snippet(text: str, needle: str, pad: int = 40) -> str:
    i = text.find(needle)
    if i < 0:
        return text[:80]
    start = max(0, i - pad)
    end = min(len(text), i + len(needle) + pad)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}".replace("\n", " ")


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _existing_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def scan_and_fix(conn, replacements, apply: bool) -> int:
    """Return the number of (row, column) cells that need changing."""
    # The bare token of the first old path drives the WHERE filter so we only
    # pull rows that actually contain a stale reference.
    probe = replacements[0][0].rsplit("/", 1)[-1]  # e.g. "leviathan_v2.3"
    total_cells = 0

    for table, columns in TARGETS.items():
        if not _table_exists(conn, table):
            print(f"⏭️  Table '{table}' not present — skipping.")
            continue
        present = _existing_columns(conn, table)
        cols = [c for c in columns if c in present]
        missing = [c for c in columns if c not in present]
        if missing:
            print(f"ℹ️  {table}: columns not in schema, skipped: {', '.join(missing)}")
        if not cols:
            continue

        where = " OR ".join(f"{c} LIKE ?" for c in cols)
        params = [f"%{probe}%"] * len(cols)
        rows = conn.execute(
            f"SELECT id, {', '.join(cols)} FROM {table} WHERE {where}", params
        ).fetchall()

        for row in rows:
            row_id = row[0]
            updates = {}
            for idx, col in enumerate(cols, start=1):
                old_val = row[idx]
                if not isinstance(old_val, str) or probe not in old_val:
                    continue
                new_val = apply_replacements(old_val, replacements)
                if new_val != old_val:
                    updates[col] = new_val
                    total_cells += 1
                    print(f"\n• {table}.{col}  (id={row_id})")
                    print(f"    before: {_snippet(old_val, probe)}")
                    print(f"    after : {_snippet(new_val, replacements[0][1].rsplit('/', 1)[-1])}")
            if updates and apply:
                set_clause = ", ".join(f"{c} = ?" for c in updates)
                conn.execute(
                    f"UPDATE {table} SET {set_clause} WHERE id = ?",
                    [*updates.values(), row_id],
                )

    return total_cells


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    default_db = os.environ.get("MINI_DB_PATH", "data/cognitive_run.db")
    ap.add_argument("--db", default=default_db,
                    help=f"path to the SQLite DB (default: {default_db})")
    ap.add_argument("--apply", action="store_true",
                    help="actually write changes (default: dry-run). Backs up first.")
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print(f"❌ DB not found: {args.db}", file=sys.stderr)
        sys.exit(1)

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"=== fix_stale_paths.py [{mode}] ===")
    print(f"DB: {os.path.abspath(args.db)}")
    print("Replacements:")
    for old, new in DEFAULT_REPLACEMENTS:
        print(f"  {old!r} -> {new!r}")

    if args.apply:
        backup = f"{args.db}.pre-pathfix.{int(time.time())}"
        shutil.copy2(args.db, backup)
        print(f"🛟  Backup written: {backup}")

    conn = sqlite3.connect(args.db)
    try:
        cells = scan_and_fix(conn, DEFAULT_REPLACEMENTS, apply=args.apply)
        if args.apply:
            conn.commit()
    finally:
        conn.close()

    print(f"\n{'='*50}")
    if cells == 0:
        print("✅ No stale path references found. Nothing to do.")
    elif args.apply:
        print(f"✅ Rewrote {cells} cell(s). Backup retained alongside the DB.")
    else:
        print(f"🔎 Found {cells} cell(s) to rewrite. Re-run with --apply to write them.")


if __name__ == "__main__":
    main()
