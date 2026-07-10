"""Tests for the worker-tier write guard (§54 candidate 2).

The guard is a best-effort tripwire at MiniSWEEnvAdapter.execute() blocking
write-capable commands whose target is the live DB, the backup tree, or a
tracked source file of the running pipeline. Motivating incidents: the
launch-day stale-task DB overwrite (§54) and the worker db.py print→logger
"cleanup" that silently darkened DB observability for weeks (§55).

Run: python3 test_write_guard.py
"""
import json

import env_adapter as ea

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


class _StubEnv:
    """Fake mini-swe env that records what reached it."""
    def __init__(self):
        self.executed = []

    def execute(self, action):
        self.executed.append(action["command"])
        return {"returncode": 0, "output": "ran"}


def test_checker_blocks_incident_shapes():
    print("checker blocks the incident shapes:")
    blocked = [
        # The launch-day overwrite, verbatim shape.
        "cp ~/leviathan_stable/data/cognitive_run.db data/cognitive_run.db",
        "mv /tmp/old.db data/cognitive_run.db",
        "dd if=/dev/zero of=data/cognitive_run.db",
        "truncate -s 0 data/cognitive_run.db-wal",
        "rm -rf data/backups/",
        "echo x > data/cognitive_run.db",
        "python3 gen.py >> data/backups/latest.db",
        # The §55 db.py silencing, verbatim shape.
        "sed -i 's/print/logger.info/' db.py",
        "cp /tmp/patched.py run_cognitive.py",
        "mv prompts/brainstormer.yaml prompts/b.yaml.bak",
        "tee ./handler.py < /tmp/new_handler.py",
        "patch db.py < /tmp/fix.diff",
        # A write hidden behind a chain.
        "cat notes.txt && cp bad.py db.py",
    ]
    for cmd in blocked:
        ok, reason = ea.check_command_write_guard(cmd)
        check(f"blocks: {cmd[:60]}", ok is False and bool(reason))


def test_checker_allows_legitimate_work():
    print("checker allows legitimate worker activity:")
    allowed = [
        "cat data/cognitive_run.db",              # read
        "sqlite3 data/cognitive_run.db 'SELECT count(*) FROM tasks'",
        "grep -rn 'def create_goal' db.py",       # read of tracked source
        "python3 -c 'print(1)'",
        "echo results > /tmp/out.txt",            # write elsewhere
        "sed -i 's/x/y/' /tmp/db.py",             # same basename, elsewhere
        "cp /tmp/a.py /tmp/b.py",
        "rm -rf /tmp/scratch",
        "git diff db.py",                         # git is not a write command here
        "python3 run_experiment.py > results.log",
        "ls -la data/",
    ]
    for cmd in allowed:
        ok, reason = ea.check_command_write_guard(cmd)
        check(f"allows: {cmd[:60]}", ok is True)


def test_execute_hook_enforce():
    print("execute() blocks under enforce and passes clean commands through:")
    saved = ea.WRITE_GUARD_MODE
    try:
        ea.WRITE_GUARD_MODE = "enforce"
        stub = _StubEnv()
        adapter = ea.MiniSWEEnvAdapter(stub)

        out = json.loads(adapter.execute("cp /tmp/x.db data/cognitive_run.db"))
        check("blocked returncode 1", out["returncode"] == 1)
        check("blocked names the promotion flow",
              "request_promotion" in out["output"])
        check("nothing reached the env", stub.executed == [])

        out = json.loads(adapter.execute("echo hello"))
        check("clean command executed", stub.executed == ["echo hello"])
        check("clean command output returned", out.get("output") == "ran")

        # Read-only path unaffected (its own validator runs instead).
        ro = ea.ReadOnlyEnvAdapter(adapter)
        out = json.loads(ro.execute("cat db.py"))
        check("readonly read of tracked source still fine",
              out.get("output") == "ran")
    finally:
        ea.WRITE_GUARD_MODE = saved


def test_execute_hook_warn_and_off():
    print("warn logs but allows; off disables:")
    saved = ea.WRITE_GUARD_MODE
    try:
        for mode in ("warn", "off"):
            ea.WRITE_GUARD_MODE = mode
            stub = _StubEnv()
            adapter = ea.MiniSWEEnvAdapter(stub)
            adapter.execute("cp /tmp/x.db data/cognitive_run.db")
            check(f"{mode} lets the command through", len(stub.executed) == 1)
    finally:
        ea.WRITE_GUARD_MODE = saved


if __name__ == "__main__":
    test_checker_blocks_incident_shapes()
    test_checker_allows_legitimate_work()
    test_execute_hook_enforce()
    test_execute_hook_warn_and_off()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
