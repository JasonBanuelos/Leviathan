#!/usr/bin/env python3
"""Restore-drill smoke test for backup_db.py snapshots.

Opens a snapshot read-only, runs sanity queries against the durable-record
tables (goals, memory_entries, scratchpads, messages), and reports counts.
A snapshot that opens cleanly and returns plausible counts is restorable.

Usage:
  verify_backup.py [PATH]        verify a specific snapshot
  verify_backup.py               verify the most recent snapshot in backup dir

The backup dir defaults to $LEVIATHAN_BACKUP_DIR or data/backups.
"""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

CHECK_TABLES = ("goals", "memory_entries", "scratchpads", "messages")


def find_latest(backup_dir: Path) -> Path | None:
    if not backup_dir.exists():
        return None
    candidates = [p for p in backup_dir.iterdir()
                  if p.is_file() and p.name.startswith("cognitive_run.db.")]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.name)
    return candidates[-1]


def verify(snapshot: Path) -> int:
    if not snapshot.exists():
        print(f"FAIL: {snapshot} does not exist", file=sys.stderr)
        return 1

    size = snapshot.stat().st_size
    print(f"verifying {snapshot} ({size} bytes)")

    try:
        conn = sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        print(f"FAIL: could not open snapshot: {exc}", file=sys.stderr)
        return 1

    try:
        cur = conn.execute("PRAGMA integrity_check")
        result = cur.fetchone()
        if not result or result[0] != "ok":
            print(f"FAIL: integrity_check returned {result}", file=sys.stderr)
            return 1
        print("OK:   integrity_check = ok")

        existing = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        for table in CHECK_TABLES:
            if table not in existing:
                print(f"WARN: table {table} missing (may be pre-schema-version)")
                continue
            count = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            print(f"OK:   {table}: {count} rows")
    finally:
        conn.close()

    print("OK:   snapshot is restorable")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", help="snapshot path (default: latest)")
    parser.add_argument(
        "--backup-dir",
        default=os.environ.get("LEVIATHAN_BACKUP_DIR", "data/backups"),
    )
    args = parser.parse_args()

    if args.path:
        return verify(Path(args.path))

    latest = find_latest(Path(args.backup_dir))
    if not latest:
        print(f"FAIL: no snapshots found in {args.backup_dir}", file=sys.stderr)
        return 1
    return verify(latest)


if __name__ == "__main__":
    raise SystemExit(main())
