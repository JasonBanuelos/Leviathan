#!/usr/bin/env python3
"""Post-boot verification: did this launch confirm or kill our five premises?

Written 2026-09-11, BEFORE the boot it checks, so the predictions cannot be
adjusted after seeing the results (ENGINEERING_PRACTICE §10). Run it the
morning after `sbatch run_cognitive.sh` instead of watching the log live.

Read-only and safe against a running pipeline: opens the database with
SQLite's `mode=ro` URI and never constructs MiniDatabase, whose __init__
runs initialize_schema() and _run_migrations() -- both writes, which would
make this a second writer against a live WAL file (INCIDENT_REPORT §3).

THE POINT OF THIS FILE is the third verdict. Every check reports one of:

    CONFIRMED      the prediction held, and here is the evidence
    FALSIFIED      it did not hold, and here is what happened instead
    NO OPPORTUNITY the precondition never occurred, so this boot says
                   NOTHING either way

That third case is not padding. Reading "no rows appeared" as "the feature
is broken" is exactly the error that produced a wrong headline in
docs/audit/LIVE_DEAD_CENSUS.md on 2026-09-10: the `failures` table looked
empty-and-broken when it was really empty-because-idle. A verifier without
a NO OPPORTUNITY verdict manufactures false failures on a quiet run.

Run:
    python3 verify_boot.py [DB_PATH] [LOG_PATH]
Defaults: data/cognitive_run.db, and the newest logs/cognitive-*.log
Exit code is 1 if anything is FALSIFIED, else 0. NO OPPORTUNITY is not a
failure -- it is the honest answer to a question this run could not ask.
"""
import glob
import os
import re
import sqlite3
import sys

DEFAULT_DB = "data/cognitive_run.db"

# Baseline measured read-only on 2026-09-11, before this deploy. Deltas are
# computed against it, so "what changed during this boot" is answerable
# without anyone having remembered to snapshot beforehand.
BASELINE = {
    "failures_total": 9,
    "failures_newest": "2026-08-23 09:49:46",
    "failure_kinds": {"stuck_restrategize": 7, "review_absent": 2},
    "tasks_total": 837,
    "tasks_by_status": {"done": 544, "failed_resolved": 274, "failed": 10,
                        "pending": 5, "paused": 4, "stuck": 0,
                        "awaiting_human": 0, "active": 0},
    "goals_total": 103,
    "goals_failure_state_non_null": 0,
    "goals_done_refusal_nonzero": 0,
    "newest_activity": "2026-08-26 15:40:54",
}

_results = []


def verdict(name, state, detail):
    _results.append((state, name))
    icon = {"CONFIRMED": "✅", "FALSIFIED": "❌", "NO OPPORTUNITY": "➖"}[state]
    print(f"\n{icon} {state}: {name}")
    for line in detail.strip().split("\n"):
        print(f"     {line}")


def ro(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def q1(conn, sql, params=()):
    try:
        r = conn.execute(sql, params).fetchone()
        return dict(r) if r else {}
    except sqlite3.Error as e:
        return {"__error__": str(e)}


def qall(conn, sql, params=()):
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    except sqlite3.Error as e:
        return [{"__error__": str(e)}]


def newest_log():
    c = sorted(glob.glob("logs/cognitive-*.log"), key=os.path.getmtime)
    return c[-1] if c else None


def grep(log, pattern):
    if not log or not os.path.exists(log):
        return []
    rx = re.compile(pattern)
    out = []
    with open(log, errors="replace") as f:
        for line in f:
            if rx.search(line):
                out.append(line.rstrip()[:200])
    return out


def main():
    db_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DB
    log_path = sys.argv[2] if len(sys.argv) > 2 else newest_log()
    if not os.path.exists(db_path):
        print(f"No database at {db_path!r}"); return 2

    print(f"Verifying {db_path}")
    print(f"Log: {log_path or '(none found — log checks will be inconclusive)'}")
    conn = ro(db_path)

    # Did anything happen at all? Everything below is read against this.
    newest = q1(conn, "SELECT MAX(created_at) AS v FROM messages").get("v")
    print(f"Baseline newest activity : {BASELINE['newest_activity']}")
    print(f"Current newest message   : {newest}")
    ran = bool(newest and newest > BASELINE["newest_activity"])
    print(f"=> the pipeline {'DID' if ran else 'did NOT'} produce new activity")

    # ---------- 1. enforce flip ----------
    refusals = q1(conn, "SELECT COUNT(*) AS n FROM goals "
                        "WHERE COALESCE(done_refusal_count,0) > 0").get("n", 0)
    gate_lines = grep(log_path, r"DONE_GATE|refused .* done|done_gate")
    if refusals > BASELINE["goals_done_refusal_nonzero"]:
        verdict("1. Enforce flip is live and biting", "CONFIRMED",
                f"{refusals} goal(s) now carry a non-zero done_refusal_count "
                f"(baseline {BASELINE['goals_done_refusal_nonzero']}).\n"
                f"Log lines mentioning the gate: {len(gate_lines)}\n"
                "Next: check each refusal opened a post-mortem (OPEN_ITEMS #2).")
    elif not ran:
        verdict("1. Enforce flip is live and biting", "NO OPPORTUNITY",
                "The pipeline produced no new activity — nothing tried to close "
                "a goal, so the gate was never asked a question.")
    else:
        verdict("1. Enforce flip is live and biting", "NO OPPORTUNITY",
                "The run happened but no goal was refused a close. That is not "
                "evidence the gate works — only that nothing tested it.\n"
                f"Gate-related log lines: {len(gate_lines)}")

    # ---------- 2. scan in detect mode writes nothing ----------
    non_null = q1(conn, "SELECT COUNT(*) AS n FROM goals "
                        "WHERE failure_state IS NOT NULL").get("n", 0)
    detect_lines = grep(log_path, r"\[GOAL_FAILURE:detect\]")
    write_lines = grep(log_path, r"\[GOAL_FAILURE\]|\[GOAL_RECOVERED\]")
    if non_null > 0 or write_lines:
        verdict("2. Goal-failure scan ran in detect mode and wrote nothing",
                "FALSIFIED",
                f"{non_null} goal(s) have a non-NULL failure_state "
                f"(expected 0) and {len(write_lines)} write-mode log line(s).\n"
                "LEVIATHAN_GOAL_FAILURE_SCAN was not 'detect'. Check .env.\n"
                "Recovery: db.reset_goal_failure(goal_id) per affected goal.\n"
                + "\n".join(write_lines[:5]))
    elif detect_lines:
        verdict("2. Goal-failure scan ran in detect mode and wrote nothing",
                "CONFIRMED",
                f"{len(detect_lines)} detect-mode line(s), 0 writes. The scan "
                "is reaching goals and declining to mark them:\n"
                + "\n".join(detect_lines[:5]))
    elif ran:
        verdict("2. Goal-failure scan ran in detect mode and wrote nothing",
                "CONFIRMED",
                "0 writes, and no detect lines — which is the predicted result: "
                "only 1 of 103 goals is active and it matches no rule.\n"
                "Weak confirmation: silence is also what a scan that never ran "
                "would produce. Grep the log for 'Goal-failure scan error' to "
                "rule out the exception path.")
    else:
        verdict("2. Goal-failure scan ran in detect mode and wrote nothing",
                "NO OPPORTUNITY", "No new pipeline activity.")

    # ---------- 3. 'stuck' gets written ----------
    stuck = q1(conn, "SELECT COUNT(*) AS n FROM tasks "
                     "WHERE status='stuck'").get("n", 0)
    # agents.py:2313 emits "Action: {parsed.action}" into the trajectory, so
    # the real log line is `Action: stuck` — unquoted, capitalised. An earlier
    # pattern here required quotes and missed it, which would have reported
    # NO OPPORTUNITY on a run that actually falsified the premise.
    declared = grep(log_path,
                    r"(?i)\baction\b\s*[:=]\s*['\"]?stuck\b"
                    r"|declared itself stuck|worker_stuck")
    if stuck > BASELINE["tasks_by_status"]["stuck"]:
        verdict("3. A worker declaring 'stuck' writes tasks.status='stuck'",
                "CONFIRMED",
                f"{stuck} task(s) at status='stuck' (baseline 0). First writer "
                "of that status in this database's history.")
    elif declared:
        verdict("3. A worker declaring 'stuck' writes tasks.status='stuck'",
                "FALSIFIED",
                f"{len(declared)} log line(s) show a worker declaring stuck, but "
                "0 tasks carry the status. worker_action_outcome is not being "
                "reached, or its result is being overwritten.\n"
                + "\n".join(declared[:5]))
    else:
        verdict("3. A worker declaring 'stuck' writes tasks.status='stuck'",
                "NO OPPORTUNITY",
                "No worker declared itself stuck this run, so the new mapping "
                "was never exercised. Says nothing either way.")

    # ---------- 4. pin_memory reports real outcomes ----------
    noop = grep(log_path, r"\[DB\] Pin no-op")
    pinned = grep(log_path, r"\[DB\] Pinned memory")
    if noop:
        verdict("4. pin_memory reports the outcome, not the attempt",
                "CONFIRMED",
                f"{len(noop)} no-op line(s) — the fix firing on a non-active "
                "memory, which previously reported success:\n" + "\n".join(noop[:3]))
    elif pinned:
        verdict("4. pin_memory reports the outcome, not the attempt",
                "NO OPPORTUNITY",
                f"{len(pinned)} successful pin(s) and no no-ops. The corrected "
                "path only differs when pinning a superseded/decayed/absent "
                "memory, which did not happen.")
    else:
        verdict("4. pin_memory reports the outcome, not the attempt",
                "NO OPPORTUNITY", "Nothing was pinned this run.")

    # ---------- 5. worker-path record_failure ----------
    newest_fail = q1(conn, "SELECT MAX(created_at) AS v FROM failures").get("v")
    new_rows = qall(conn, "SELECT failure_kind, COUNT(*) AS n FROM failures "
                          "WHERE created_at > ? GROUP BY failure_kind",
                    (BASELINE["failures_newest"],))
    worker_kinds = {"worker_exception", "worker_no_finish", "reviewer_rejected"}
    got_worker = {r["failure_kind"] for r in new_rows if "failure_kind" in r} & worker_kinds
    failed_now = q1(conn, "SELECT COUNT(*) AS n FROM tasks "
                          "WHERE status='failed'").get("n", 0)
    new_failed = failed_now - BASELINE["tasks_by_status"]["failed"]
    if got_worker:
        verdict("5. Worker-path record_failure fires", "CONFIRMED",
                f"New rows for: {sorted(got_worker)}. These three kinds had "
                "ZERO rows in the database's entire history until now.\n"
                f"All new failure rows since baseline: {new_rows}")
    elif new_failed > 0:
        verdict("5. Worker-path record_failure fires", "FALSIFIED",
                f"{new_failed} task(s) newly entered status='failed' and NO "
                "worker-path failure row was written. The call sites are "
                "wrapped in try/except that prints and continues — grep the log "
                "for 'failure capture failed'.\n"
                f"New failure rows since baseline: {new_rows or 'none'}")
    else:
        verdict("5. Worker-path record_failure fires", "NO OPPORTUNITY",
                "No task entered status='failed' this run, so the three "
                "unobserved kinds had no chance to fire. Still unfalsified and "
                "unproven — exactly as before the boot.\n"
                f"failures newest: {newest_fail} (baseline "
                f"{BASELINE['failures_newest']})")

    # ---------- safety net ----------
    print("\n" + "=" * 68)
    print("SAFETY CHECKS (not predictions — things that should never be true)")
    print("=" * 68)
    for label, sql, bad in [
        ("tasks in an invalid status",
         "SELECT COUNT(*) AS n FROM tasks WHERE status NOT IN "
         "('pending','active','done','failed','stuck','awaiting_human',"
         "'failed_resolved','paused')", 0),
        ("goals in an invalid status",
         "SELECT COUNT(*) AS n FROM goals WHERE status NOT IN "
         "('active','paused','done')", 0),
    ]:
        n = q1(conn, sql).get("n", 0)
        print(f"  {'OK ' if n == bad else '!! '} {label}: {n}")
    for pat, label in [(r"WRITE_GUARD", "[WRITE_GUARD] hits"),
                       (r"database is locked|database disk image", "SQLite lock/corruption"),
                       (r"Migration:", "schema migrations (wrong DB if on a live boot)"),
                       (r"failure capture failed", "swallowed failure-capture errors")]:
        hits = grep(log_path, pat)
        print(f"  {'OK ' if not hits else '!! '} {label}: {len(hits)}")

    conn.close()
    counts = {}
    for state, _ in _results:
        counts[state] = counts.get(state, 0) + 1
    print("\n" + "=" * 68)
    print(f"RESULT  {counts.get('CONFIRMED',0)} confirmed, "
          f"{counts.get('FALSIFIED',0)} falsified, "
          f"{counts.get('NO OPPORTUNITY',0)} no opportunity")
    if counts.get("NO OPPORTUNITY"):
        print("  'No opportunity' means the run could not test that premise —")
        print("  it is not a pass. Those stay open until a run exercises them.")
    print("=" * 68)
    return 1 if counts.get("FALSIFIED") else 0


if __name__ == "__main__":
    raise SystemExit(main())
