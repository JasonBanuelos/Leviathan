#!/usr/bin/env python3
"""Periodic SQLite snapshot loop for the Leviathan cognitive DB.

Uses SQLite's online .backup API (safe under concurrent writes). Snapshots
are written to a separate directory from the live DB. Retention is wall-
clock based so backup cadence can be tuned without breaking the policy.

Modes:
  --once          Take one snapshot + prune, then exit.
  --loop SECONDS  Run forever, snapshot every SECONDS seconds.

Retention buckets (relative to wall clock at prune time):
  - last 24h        keep every snapshot
  - 24h to 30d      keep the earliest snapshot per calendar day (UTC)
  - 30d to 365d     keep the earliest snapshot per calendar month (UTC)
  - older than 365d delete

Per §32.2 this script and its scheduling are operational infrastructure;
they sit outside autonomous-modification scope.
"""
import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKUP_PREFIX = "cognitive_run.db."
TIMESTAMP_FMT = "%Y-%m-%dT%H-%M-%SZ"


def take_snapshot(db_path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime(TIMESTAMP_FMT)
    target = backup_dir / f"{BACKUP_PREFIX}{ts}"
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return target


def list_snapshots(backup_dir: Path) -> list[tuple[datetime, Path]]:
    if not backup_dir.exists():
        return []
    out: list[tuple[datetime, Path]] = []
    for p in backup_dir.iterdir():
        if not p.is_file() or not p.name.startswith(BACKUP_PREFIX):
            continue
        try:
            ts = datetime.strptime(
                p.name[len(BACKUP_PREFIX):], TIMESTAMP_FMT
            ).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        out.append((ts, p))
    out.sort()
    return out


def select_keepers(
    snapshots: list[tuple[datetime, Path]], now: datetime
) -> set[Path]:
    day_cutoff = now - timedelta(days=1)
    month_cutoff = now - timedelta(days=30)
    year_cutoff = now - timedelta(days=365)

    keep: set[Path] = set()
    by_day: dict[str, Path] = {}
    by_month: dict[str, Path] = {}

    for ts, p in snapshots:
        if ts >= day_cutoff:
            keep.add(p)
        elif ts >= month_cutoff:
            day_key = ts.strftime("%Y-%m-%d")
            if day_key not in by_day:
                by_day[day_key] = p
        elif ts >= year_cutoff:
            month_key = ts.strftime("%Y-%m")
            if month_key not in by_month:
                by_month[month_key] = p

    keep.update(by_day.values())
    keep.update(by_month.values())
    return keep


def prune(backup_dir: Path) -> tuple[int, int]:
    snapshots = list_snapshots(backup_dir)
    keep = select_keepers(snapshots, datetime.now(timezone.utc))
    deleted = 0
    for _, p in snapshots:
        if p in keep:
            continue
        try:
            p.unlink()
            deleted += 1
        except OSError as exc:
            print(f"[backup_db] could not delete {p}: {exc}", file=sys.stderr)
    return len(keep), deleted


def cycle(db_path: Path, backup_dir: Path) -> None:
    target = take_snapshot(db_path, backup_dir)
    kept, deleted = prune(backup_dir)
    size = target.stat().st_size
    print(
        f"[backup_db] {datetime.now(timezone.utc).isoformat()} "
        f"wrote {target.name} ({size} bytes); kept={kept} deleted={deleted}",
        flush=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true",
                      help="take one snapshot + prune, then exit")
    mode.add_argument("--loop", type=int, metavar="SECONDS",
                      help="run forever, snapshot every SECONDS seconds")
    parser.add_argument(
        "--db",
        default=os.environ.get("MINI_DB_PATH", "data/cognitive_run.db"),
        help="path to live DB (default: $MINI_DB_PATH or data/cognitive_run.db)",
    )
    parser.add_argument(
        "--backup-dir",
        default=os.environ.get("LEVIATHAN_BACKUP_DIR", "data/backups"),
        help="snapshot directory (default: $LEVIATHAN_BACKUP_DIR or data/backups)",
    )
    args = parser.parse_args()

    db_path = Path(args.db)
    backup_dir = Path(args.backup_dir)

    if not db_path.exists():
        print(f"[backup_db] DB not found at {db_path}; nothing to back up",
              file=sys.stderr)
        return 1

    if args.once:
        cycle(db_path, backup_dir)
        return 0

    interval = args.loop
    print(f"[backup_db] loop starting; db={db_path} dir={backup_dir} "
          f"interval={interval}s", flush=True)
    while True:
        try:
            cycle(db_path, backup_dir)
        except Exception as exc:
            print(f"[backup_db] cycle failed: {exc}", file=sys.stderr, flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
