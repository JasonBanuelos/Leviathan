"""Standalone tests for the measured brainstormer walltime buffer
(ENGINEERING_PRACTICE §11 F6) and the cycle_summary columns that let a
model swap split cleanly in the swap checks (OPEN_ITEMS #55).

Run: python3 test_walltime_buffer.py
Uses a temporary MiniDatabase file; nothing touches a live DB. Exit code
0 = all pass.
"""

import os
import sqlite3
import sys
import tempfile

import run_cognitive as rc
from db import MiniDatabase


def _db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return MiniDatabase(path), path


def _add(db, walls):
    for i, w in enumerate(walls):
        db.insert_cycle_summary(iteration=i, cycle_type="assessment",
                                wall_seconds=w, steps_used=10)


class _env:
    def __init__(self, value=None):
        self.value = value

    def __enter__(self):
        self.saved = os.environ.pop("LEVIATHAN_CYCLE_WALLTIME_BUFFER_S", None)
        if self.value is not None:
            os.environ["LEVIATHAN_CYCLE_WALLTIME_BUFFER_S"] = str(self.value)

    def __exit__(self, *exc):
        os.environ.pop("LEVIATHAN_CYCLE_WALLTIME_BUFFER_S", None)
        if self.saved is not None:
            os.environ["LEVIATHAN_CYCLE_WALLTIME_BUFFER_S"] = self.saved
        return False


def test_too_little_history_uses_the_fallback():
    db, path = _db()
    try:
        _add(db, [100.0] * (rc.WALLTIME_BUFFER_MIN_ROWS - 1))
        with _env():
            assert rc._cycle_walltime_buffer(db) == rc.BRAINSTORMER_CYCLE_WALLTIME_BUFFER
    finally:
        os.remove(path)


def test_short_cycles_shrink_the_buffer_to_the_floor():
    db, path = _db()
    try:
        _add(db, [240.0] * 100)              # 4-minute cycles
        with _env():
            got = rc._cycle_walltime_buffer(db)
        # 240 × 1.25 + 300 = 600 s, below the resubmit floor.
        assert got == rc.RESUBMIT_BUFFER, got
    finally:
        os.remove(path)


def test_buffer_tracks_p99_with_margin():
    db, path = _db()
    try:
        # 199 cycles at 30 min and one 3-hour outlier, written oldest first
        # so the outlier is not among the newest 20.
        _add(db, [10_800.0] + [1_800.0] * 199)
        with _env():
            got = rc._cycle_walltime_buffer(db)
        # p99 of 200 is the 198th smallest = 1800; recent max = 1800.
        assert got == int(1_800 * 1.25 + 300), got
    finally:
        os.remove(path)


def test_recent_long_cycles_raise_it_immediately():
    db, path = _db()
    try:
        _add(db, [600.0] * 190 + [5_000.0] * 10)   # the newest 10 got long
        with _env():
            got = rc._cycle_walltime_buffer(db)
        assert got == int(5_000 * 1.25 + 300), got
    finally:
        os.remove(path)


def test_ceiling_and_pin():
    db, path = _db()
    try:
        _add(db, [30_000.0] * 50)
        with _env():
            assert rc._cycle_walltime_buffer(db) == rc.WALLTIME_BUFFER_CEILING_S
        with _env(6300):
            assert rc._cycle_walltime_buffer(db) == 6300, "the pin restores 105 min"
    finally:
        os.remove(path)


def test_unreadable_history_falls_back():
    class _Broken:
        def recent_cycle_wall_seconds(self, limit):
            raise sqlite3.OperationalError("no such table")
    with _env():
        assert rc._cycle_walltime_buffer(_Broken()) == rc.BRAINSTORMER_CYCLE_WALLTIME_BUFFER


def test_cycle_summary_records_cap_and_model():
    db, path = _db()
    try:
        db.insert_cycle_summary(iteration=1, cycle_type="structural",
                                wall_seconds=12.0, max_pct_80k=40.0,
                                soft_cap_tokens=96_000, model="GLM-5.3")
        db.insert_cycle_summary(iteration=2, cycle_type="assessment",
                                wall_seconds=8.0)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT soft_cap_tokens, model FROM cycle_summary ORDER BY id").fetchall()
        conn.close()
        assert (rows[0]["soft_cap_tokens"], rows[0]["model"]) == (96_000, "GLM-5.3")
        assert (rows[1]["soft_cap_tokens"], rows[1]["model"]) == (None, None)
    finally:
        os.remove(path)


def test_old_cycle_summary_table_is_migrated():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        # A pre-2026-09-24 table: no soft_cap_tokens, no model.
        conn = sqlite3.connect(path)
        conn.execute("""CREATE TABLE cycle_summary (
            id INTEGER PRIMARY KEY AUTOINCREMENT, iteration INT NOT NULL,
            cycle_type TEXT NOT NULL, goal_id TEXT, cycle_id TEXT,
            root_task_id TEXT, wall_seconds REAL, steps_used INT,
            max_pct_80k REAL, spawn_scouts_count INT NOT NULL DEFAULT 0,
            scout_avg_confidence REAL, terminal_status TEXT,
            scratchpad_delta_chars INT, mode TEXT, error TEXT,
            started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        conn.execute("INSERT INTO cycle_summary (iteration, cycle_type, wall_seconds) "
                     "VALUES (1, 'assessment', 60.0)")
        conn.commit()
        conn.close()
        db = MiniDatabase(path)
        db.insert_cycle_summary(iteration=2, cycle_type="assessment",
                                wall_seconds=30.0, soft_cap_tokens=96_000,
                                model="GLM-5.3")
        assert db.recent_cycle_wall_seconds(10) == [30.0, 60.0]
    finally:
        os.remove(path)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ✅ {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  ❌ {t.__name__}: {e}")
        except Exception as e:
            failed += 1
            print(f"  💥 {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{'❌ FAIL' if failed else '✅ PASS'} — "
          f"{len(tests) - failed}/{len(tests)} tests passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
