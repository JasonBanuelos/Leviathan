"""Tests for backup_db.py's offsite leg (OPEN_ITEMS #3, destination §53).

Deterministic, offline: a fake ``rclone`` (a shell script recording its
argv) stands in for the real binary via LEVIATHAN_RCLONE_BIN, so the suite
never touches the network or a real remote. Covers: the sync command shape,
the disabled path (no remote → no call), the loud-but-non-fatal failure
modes (nonzero exit, missing binary), and the cycle() wiring.
Run: python3 test_offsite_backup.py
"""
import os
import stat
import tempfile
import shutil
import sqlite3
from pathlib import Path

import backup_db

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


def _make_fake_rclone(tmp: Path, exit_code: int = 0) -> Path:
    """A shell script masquerading as rclone: appends its argv to a log and
    exits with ``exit_code``."""
    log = tmp / "rclone_calls.log"
    script = tmp / "fake_rclone"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{log}"\n'
        f"exit {exit_code}\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return script


def _make_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE goals (id TEXT)")
    conn.execute("INSERT INTO goals VALUES ('g1')")
    conn.commit()
    conn.close()


def test_sync_command_shape():
    print("offsite_sync command shape:")
    tmp = Path(tempfile.mkdtemp())
    try:
        backup_dir = tmp / "backups"
        backup_dir.mkdir()
        (backup_dir / "cognitive_run.db.snap").write_text("x")
        fake = _make_fake_rclone(tmp, exit_code=0)
        os.environ["LEVIATHAN_RCLONE_BIN"] = str(fake)
        try:
            ok = backup_db.offsite_sync(backup_dir, "gdrive:leviathan-backups")
        finally:
            del os.environ["LEVIATHAN_RCLONE_BIN"]
        check("clean sync returns True", ok is True)
        call = (tmp / "rclone_calls.log").read_text().strip()
        check("invokes 'sync'", call.startswith("sync "))
        check("names the backup dir", str(backup_dir) in call)
        check("names the remote", "gdrive:leviathan-backups" in call)
    finally:
        shutil.rmtree(tmp)


def test_disabled_when_no_remote():
    print("disabled path — empty remote makes no rclone call:")
    tmp = Path(tempfile.mkdtemp())
    try:
        db_path = tmp / "cognitive_run.db"
        _make_db(db_path)
        backup_dir = tmp / "backups"
        fake = _make_fake_rclone(tmp, exit_code=0)
        os.environ["LEVIATHAN_RCLONE_BIN"] = str(fake)
        try:
            # cycle() with no remote must never invoke rclone.
            backup_db.cycle(db_path, backup_dir, offsite_remote="")
        finally:
            del os.environ["LEVIATHAN_RCLONE_BIN"]
        check("no rclone call logged", not (tmp / "rclone_calls.log").exists())
        check("local snapshot still written",
              any(p.name.startswith("cognitive_run.db.")
                  for p in backup_dir.iterdir()))
    finally:
        shutil.rmtree(tmp)


def test_failure_is_loud_but_nonfatal():
    print("offsite failure modes — loud, never raises:")
    tmp = Path(tempfile.mkdtemp())
    try:
        backup_dir = tmp / "backups"
        backup_dir.mkdir()
        (backup_dir / "cognitive_run.db.snap").write_text("x")

        # Nonzero exit → False, no exception.
        fake = _make_fake_rclone(tmp, exit_code=3)
        os.environ["LEVIATHAN_RCLONE_BIN"] = str(fake)
        try:
            ok = backup_db.offsite_sync(backup_dir, "gdrive:x")
        finally:
            del os.environ["LEVIATHAN_RCLONE_BIN"]
        check("nonzero exit → False", ok is False)

        # Missing binary → False, no exception.
        os.environ["LEVIATHAN_RCLONE_BIN"] = str(tmp / "does_not_exist_rclone")
        try:
            ok = backup_db.offsite_sync(backup_dir, "gdrive:x")
        finally:
            del os.environ["LEVIATHAN_RCLONE_BIN"]
        check("missing binary → False", ok is False)
    finally:
        shutil.rmtree(tmp)


def test_cycle_wires_offsite():
    print("cycle() wires the snapshot → offsite in order:")
    tmp = Path(tempfile.mkdtemp())
    try:
        db_path = tmp / "cognitive_run.db"
        _make_db(db_path)
        backup_dir = tmp / "backups"
        fake = _make_fake_rclone(tmp, exit_code=0)
        os.environ["LEVIATHAN_RCLONE_BIN"] = str(fake)
        try:
            backup_db.cycle(db_path, backup_dir, offsite_remote="gdrive:x")
        finally:
            del os.environ["LEVIATHAN_RCLONE_BIN"]
        snaps = [p for p in backup_dir.iterdir()
                 if p.name.startswith("cognitive_run.db.")]
        check("snapshot taken", len(snaps) == 1)
        call = (tmp / "rclone_calls.log").read_text().strip()
        # The synced dir must contain the snapshot just written.
        check("offsite sync ran after snapshot", str(backup_dir) in call)
    finally:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    test_sync_command_shape()
    test_disabled_when_no_remote()
    test_failure_is_loud_but_nonfatal()
    test_cycle_wires_offsite()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
