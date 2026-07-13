"""Offline tests for the watchdog heartbeat check + resubmit guard.

Incident 2026-07-13: with the pipeline healthy (heartbeat 14s old two
minutes earlier), one heartbeat READ hit a transient SQLITE_BUSY;
db_query collapsed the error into empty output, check_heartbeat scored
it "No heartbeat found" (crash #1), and the status-1 path blind-submitted
a second pipeline (job 627308) alongside the healthy one.

Covers:
  - db_query_strict: distinguishes "no rows" (rc 0) from "couldn't ask"
    (rc != 0), with a busy-timeout so transient locks are waited out
  - check_heartbeat: fresh=0, stale/missing=1, no table=2, and the new
    locked-DB=3 (indeterminate — never a crash verdict)
  - maybe_restart_pipeline: never submits while a pipeline job is present
  - WATCHDOG_NO_MAIN=1 source guard (implicitly: these tests would hang
    without it)

Run: python3 test_watchdog_heartbeat.py
"""
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.abspath(__file__))
WATCHDOG = os.path.join(REPO, "watchdog.sh")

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


# Source-time neutral LEVIATHAN_DIR: watchdog.sh sources $LEVIATHAN_DIR/.env
# (credentials moved out of the script 2026-07-13), and a real .env on the
# host could override MINI_DB_PATH mid-test. Point at an empty dir unless a
# test overrides it.
_NEUTRAL_DIR = tempfile.mkdtemp(prefix="watchdog_test_neutral_")


def bash(snippet, env_extra=None, timeout=30):
    """Source watchdog.sh (main suppressed) and run a snippet."""
    env = dict(os.environ)
    env["WATCHDOG_NO_MAIN"] = "1"
    env.setdefault("USER", "testuser")
    env.setdefault("LEVIATHAN_DIR", _NEUTRAL_DIR)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["bash", "-c", f'source "{WATCHDOG}"; {snippet}'],
        capture_output=True, text=True, env=env, timeout=timeout,
    )


def make_heartbeat_db(path, last_beat_sql=None):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE system_heartbeats (id TEXT PRIMARY KEY, component TEXT,"
        " last_beat TIMESTAMP, metadata TEXT)"
    )
    if last_beat_sql:
        conn.execute(
            "INSERT INTO system_heartbeats (id, component, last_beat) "
            f"VALUES ('cognitive_pipeline', 'cognitive_pipeline', {last_beat_sql})"
        )
    conn.commit()
    conn.close()


CHECK_SNIPPET = ('rc=0; check_heartbeat cognitive_pipeline || rc=$?; '
                 'echo "HB_RC=$rc"')


def test_check_heartbeat_verdicts():
    print("check_heartbeat verdicts:")
    d = tempfile.mkdtemp()
    try:
        db = os.path.join(d, "hb.db")

        make_heartbeat_db(db, "CURRENT_TIMESTAMP")
        r = bash(CHECK_SNIPPET, {"MINI_DB_PATH": db})
        check("fresh heartbeat → 0",
              "HB_RC=0" in r.stdout and "Heartbeat fresh" in r.stdout)

        os.remove(db)
        make_heartbeat_db(db, "datetime('now', '-2000 seconds')")
        r = bash(CHECK_SNIPPET, {"MINI_DB_PATH": db})
        check("stale heartbeat → 1",
              "HB_RC=1" in r.stdout and "STALE HEARTBEAT" in r.stderr)

        os.remove(db)
        make_heartbeat_db(db, None)  # table exists, no row
        r = bash(CHECK_SNIPPET, {"MINI_DB_PATH": db})
        check("missing row → 1",
              "HB_RC=1" in r.stdout and "No heartbeat found" in r.stderr)

        os.remove(db)
        sqlite3.connect(db).execute("CREATE TABLE unrelated (x)")
        r = bash(CHECK_SNIPPET, {"MINI_DB_PATH": db})
        check("no heartbeat table → 2 (legacy mode)", "HB_RC=2" in r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_locked_db_is_indeterminate():
    print("locked DB is indeterminate, never a crash verdict "
          "(the job-627308 incident):")
    d = tempfile.mkdtemp()
    try:
        db = os.path.join(d, "hb.db")
        make_heartbeat_db(db, "CURRENT_TIMESTAMP")

        locker = sqlite3.connect(db, check_same_thread=False)
        locker.execute("BEGIN EXCLUSIVE")
        release = threading.Timer(9.0, locker.rollback)
        release.start()
        try:
            # .timeout 5000 waits 5s, lock is held 9s → strict query fails
            r = bash(CHECK_SNIPPET, {"MINI_DB_PATH": db}, timeout=25)
        finally:
            release.cancel()
            try:
                locker.rollback()
            except Exception:
                pass
            locker.close()
        check("locked DB → 3 (indeterminate)", "HB_RC=3" in r.stdout)
        check("says indeterminate, not 'No heartbeat found'",
              "indeterminate" in r.stderr
              and "No heartbeat found" not in r.stderr)

        # And a lock RELEASED within the busy timeout is simply waited out.
        locker2 = sqlite3.connect(db, check_same_thread=False)
        locker2.execute("BEGIN EXCLUSIVE")
        threading.Timer(1.5, locker2.rollback).start()
        r = bash(CHECK_SNIPPET, {"MINI_DB_PATH": db}, timeout=25)
        locker2.close()
        check("transient lock waited out → fresh (0)", "HB_RC=0" in r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_strict_vs_collapsing_query():
    print("db_query_strict fails loudly where db_query collapses:")
    r = bash('DB_PATH=/nonexistent/nope.db; rc=0; '
             'db_query_strict "SELECT 1;" || rc=$?; echo "STRICT_RC=$rc"; '
             'if out=$(db_query "SELECT 1;"); then :; fi; '
             'echo "LEGACY_OUT=[$out]"')
    check("strict: missing DB → nonzero", "STRICT_RC=1" in r.stdout)
    check("legacy: missing DB → empty output", "LEGACY_OUT=[]" in r.stdout)
    with open(WATCHDOG) as f:
        src = f.read()
    bare = [ln for ln in src.splitlines()
            if "sqlite3 " in ln and "timeout 5000" not in ln
            and not ln.strip().startswith("#")]
    check("every sqlite3 call in watchdog.sh carries the busy timeout",
          not bare)


def test_resubmit_guard():
    print("maybe_restart_pipeline never doubles a live pipeline:")
    d = tempfile.mkdtemp()
    try:
        with open(os.path.join(d, "ok.py"), "w") as f:
            f.write("x = 1\n")
        stubs = (
            'resubmit_pipeline() { echo "RESUBMITTED"; return 0; }; '
            'notify_matrix() { echo "NOTIFY_MATRIX"; }; '
            'notify_db() { :; }; '
        )
        r = bash(stubs +
                 'find_pipeline_job() { echo "999888"; return 0; }; '
                 'maybe_restart_pipeline; echo "MR_RC=$?"',
                 {"LEVIATHAN_DIR": d})
        check("job present → no resubmit",
              "RESUBMITTED" not in r.stdout and "MR_RC=0" in r.stdout)
        check("job present → says so loudly",
              "NOT resubmitting" in r.stderr and "999888" in r.stderr)

        r = bash(stubs +
                 'find_pipeline_job() { echo ""; return 1; }; '
                 'maybe_restart_pipeline; echo "MR_RC=$?"',
                 {"LEVIATHAN_DIR": d})
        check("empty slot → resubmits", "RESUBMITTED" in r.stdout)
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    if shutil.which("sqlite3") is None:
        print("⚠️  SKIP: sqlite3 CLI not on PATH — the watchdog itself "
              "requires it; install sqlite3 to run these tests.")
        raise SystemExit(0)
    test_check_heartbeat_verdicts()
    test_locked_db_is_indeterminate()
    test_strict_vs_collapsing_query()
    test_resubmit_guard()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
