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

Offsite leg (OPEN_ITEMS #3, destination settled §53 2026-07-03): when
LEVIATHAN_OFFSITE_REMOTE is set (e.g. "gdrive:leviathan-backups"), every
cycle mirrors the snapshot directory to that rclone remote with
`rclone sync` — the local retention policy IS the offsite retention
policy, one source of truth. Deploys inert: unset remote = no rclone
call, so the leg ships before Jason's one-time `rclone config` on ARC
(token scoped to drive.file — it can only see files it created). Threat
model (recorded §53): defends against shared-ACCOUNT failure (ARC access
ending, quota purges, anything inside the account deleting files); sync
does propagate local deletions, and Drive's 30-day trash absorbs the
worst case BY DESIGN — do not "fix" this to copy-only without a queue
decision (unbounded Drive growth was the rejected alternative). Offsite
failures are loud but never block the local snapshot.

Per §32.2 this script and its scheduling are operational infrastructure;
they sit outside autonomous-modification scope.
"""
import argparse
import os
import sqlite3
import subprocess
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


def offsite_sync(backup_dir: Path, remote: str) -> bool:
    """Mirror the snapshot directory to the rclone remote. Returns True on a
    clean sync. Every failure mode (rclone absent, misconfigured remote,
    network down, hung transfer) is a loud stderr line and False — the local
    snapshot is already on disk and the loop must keep running."""
    rclone = os.environ.get("LEVIATHAN_RCLONE_BIN", "rclone")
    timeout = int(os.environ.get("LEVIATHAN_OFFSITE_TIMEOUT_S", "900"))
    cmd = [rclone, "sync", str(backup_dir), remote,
           "--transfers", "2", "--checkers", "4"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
    except FileNotFoundError:
        print(f"[backup_db] OFFSITE FAILED: '{rclone}' not found — is rclone "
              f"installed and on PATH?", file=sys.stderr, flush=True)
        return False
    except subprocess.TimeoutExpired:
        print(f"[backup_db] OFFSITE FAILED: rclone sync exceeded {timeout}s "
              f"and was killed; will retry next cycle",
              file=sys.stderr, flush=True)
        return False
    except Exception as exc:
        print(f"[backup_db] OFFSITE FAILED: {type(exc).__name__}: {exc}",
              file=sys.stderr, flush=True)
        return False
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-3:]
        print(f"[backup_db] OFFSITE FAILED: rclone exit {proc.returncode}: "
              f"{' | '.join(tail)}", file=sys.stderr, flush=True)
        return False
    print(f"[backup_db] offsite sync ok → {remote}", flush=True)
    return True


def cycle(db_path: Path, backup_dir: Path, offsite_remote: str = "") -> None:
    target = take_snapshot(db_path, backup_dir)
    kept, deleted = prune(backup_dir)
    size = target.stat().st_size
    print(
        f"[backup_db] {datetime.now(timezone.utc).isoformat()} "
        f"wrote {target.name} ({size} bytes); kept={kept} deleted={deleted}",
        flush=True,
    )
    if offsite_remote:
        offsite_sync(backup_dir, offsite_remote)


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
    parser.add_argument(
        "--offsite-remote",
        default=os.environ.get("LEVIATHAN_OFFSITE_REMOTE", ""),
        help="rclone remote to mirror snapshots to, e.g. "
             "'gdrive:leviathan-backups' (default: $LEVIATHAN_OFFSITE_REMOTE; "
             "empty = offsite leg disabled)",
    )
    args = parser.parse_args()

    db_path = Path(args.db)
    backup_dir = Path(args.backup_dir)
    offsite_remote = args.offsite_remote.strip()

    if not db_path.exists():
        print(f"[backup_db] DB not found at {db_path}; nothing to back up",
              file=sys.stderr)
        return 1

    if args.once:
        cycle(db_path, backup_dir, offsite_remote)
        return 0

    interval = args.loop
    offsite_note = (f"offsite={offsite_remote}" if offsite_remote
                    else "offsite=disabled")
    print(f"[backup_db] loop starting; db={db_path} dir={backup_dir} "
          f"interval={interval}s {offsite_note}", flush=True)
    while True:
        try:
            cycle(db_path, backup_dir, offsite_remote)
        except Exception as exc:
            print(f"[backup_db] cycle failed: {exc}", file=sys.stderr, flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
