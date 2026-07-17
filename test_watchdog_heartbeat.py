"""Offline tests for the watchdog heartbeat check + resubmit guard.

Incident 2026-07-13: with the pipeline healthy (heartbeat 14s old two
minutes earlier), one heartbeat READ hit a transient SQLITE_BUSY;
db_query collapsed the error into empty output, check_heartbeat scored
it "No heartbeat found" (crash #1), and the status-1 path blind-submitted
a second pipeline (job 627308) alongside the healthy one.

Incident 2 (OPEN_ITEMS #21, job 631343, 2026-07-16): the first
idle-by-design boot drew "⚠️ Pipeline appears stale — last message was
279474s ago" plus escalating "may be stuck" Matrix alerts. Message
recency stopped being a liveness signal once no-work-means-no-cycles
became the intended state — an idle pipeline writes no messages
indefinitely while its heartbeat stays fresh. The silence alert is now
gated on the heartbeat verdict health_check already holds.

Covers:
  - db_query_strict: distinguishes "no rows" (rc 0) from "couldn't ask"
    (rc != 0), with a busy-timeout so transient locks are waited out
  - check_heartbeat: fresh=0, stale/missing=1, no table=2, and the new
    locked-DB=3 (indeterminate — never a crash verdict)
  - maybe_restart_pipeline: never submits while a pipeline job is present
  - health_check Check 2: fresh heartbeat + old messages = designed idle
    (no alert); indeterminate = no verdict; alert preserved for the
    no-heartbeat legacy case, with its dedup/escalation and reset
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


# Drive health_check's Check 2 with everything around it stubbed: the
# pipeline "runs", handler imports pass, the heartbeat verdict and message
# age come from env vars, and notify_matrix records instead of sending.
# WATCHDOG_START=0 puts us far past the boot grace window.
_HC_STUBS = (
    'is_pipeline_running() { return 0; }; '
    'check_handler_imports() { return 0; }; '
    'check_heartbeat() { return "${HB_STUB}"; }; '
    'get_last_message_age_seconds() { echo "${MSG_AGE}"; }; '
    'get_restart_loop_count() { echo 0; }; '
    'notify_matrix() { echo "NOTIFY_MATRIX: $1"; }; '
    'notify_db() { :; }; '
    'WATCHDOG_START=0; '
)
_HC_RUN = 'rc=0; health_check || rc=$?; echo "HC_RC=$rc"'


def test_silence_alert_gated_on_heartbeat():
    print("silence alert gated on heartbeat freshness (OPEN_ITEMS #21):")

    # Fresh heartbeat + very old messages: the job-631343 false-positive
    # shape. Healthy verdict, calm log line, NO Matrix alert.
    r = bash(_HC_STUBS + _HC_RUN, {"HB_STUB": "0", "MSG_AGE": "279474"})
    check("fresh heartbeat + old messages → healthy (rc 0)",
          "HC_RC=0" in r.stdout)
    check("no Matrix alert", "NOTIFY_MATRIX" not in r.stdout)
    check("says idle by design, not stuck",
          "idle by design" in r.stdout
          and "appears stale" not in r.stdout + r.stderr)

    # Indeterminate heartbeat (locked DB): no verdict either way.
    r = bash(_HC_STUBS + _HC_RUN, {"HB_STUB": "3", "MSG_AGE": "279474"})
    check("indeterminate heartbeat → no alert",
          "NOTIFY_MATRIX" not in r.stdout and "HC_RC=0" in r.stdout)
    check("says no silence verdict", "no silence verdict" in r.stderr)

    # No heartbeat table (legacy DB): message age is the only signal left —
    # the alert must still fire there.
    r = bash(_HC_STUBS + _HC_RUN, {"HB_STUB": "2", "MSG_AGE": "279474"})
    check("legacy (no heartbeat table) → alert preserved",
          "NOTIFY_MATRIX" in r.stdout and "may be stuck" in r.stdout)
    check("legacy warn names the missing voucher",
          "no heartbeat to vouch" in r.stderr)

    # Old-but-not-alert-worthy silence in legacy mode: warn only (>1h),
    # no Matrix alert (<2h).
    r = bash(_HC_STUBS + _HC_RUN, {"HB_STUB": "2", "MSG_AGE": "5000"})
    check("legacy 1-2h silence → warn without alert",
          "NOTIFY_MATRIX" not in r.stdout
          and "appears stale" in r.stderr)

    # Fresh messages: no staleness talk at all, regardless of verdict path.
    r = bash(_HC_STUBS + _HC_RUN, {"HB_STUB": "0", "MSG_AGE": "60"})
    check("recent messages → healthy, no staleness output",
          "HC_RC=0" in r.stdout and "idle by design" not in r.stdout)


def test_silence_alert_dedup_and_reset_intact():
    print("legacy-mode dedup/escalation and reset survive the gating:")

    # Two passes inside the re-alert interval → exactly one alert; then
    # activity resumes → state cleared and says so.
    snippet = (
        _HC_STUBS +
        'MSG_AGE=10000; health_check >/dev/null; '
        'MSG_AGE=10500; ' + _HC_RUN + '; '
        'MSG_AGE=100; health_check | grep -c "activity resumed" | '
        'sed "s/^/RESUMED=/"'
    )
    # Stub notify_matrix writes to stdout; the first health_check's alert is
    # swallowed by >/dev/null, so seeing NO alert on the second call is the
    # dedup working (SILENCE_NOTIFIED_AT persists within one shell).
    r = bash(snippet, {"HB_STUB": "2", "MSG_AGE": "10000"})
    check("second pass within interval → no re-alert",
          "NOTIFY_MATRIX" not in r.stdout)
    check("activity resumed clears silence state", "RESUMED=1" in r.stdout)

    # A stale heartbeat still takes the status-1 exit before Check 2 —
    # the crash-counter lane, not the silence lane.
    r = bash(_HC_STUBS + _HC_RUN, {"HB_STUB": "1", "MSG_AGE": "279474"})
    check("stale heartbeat → status-1 exit, not a silence alert",
          "HC_RC=1" in r.stdout and "NOTIFY_MATRIX" not in r.stdout
          and "Stale heartbeat detected" in r.stderr)


if __name__ == "__main__":
    if shutil.which("sqlite3") is None:
        print("⚠️  SKIP: sqlite3 CLI not on PATH — the watchdog itself "
              "requires it; install sqlite3 to run these tests.")
        raise SystemExit(0)
    test_check_heartbeat_verdicts()
    test_locked_db_is_indeterminate()
    test_strict_vs_collapsing_query()
    test_resubmit_guard()
    test_silence_alert_gated_on_heartbeat()
    test_silence_alert_dedup_and_reset_intact()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
