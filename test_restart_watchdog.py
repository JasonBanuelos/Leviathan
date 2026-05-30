"""
Tests for the agent-driven restart_watchdog guard (PROMOTE_CONFIRM_MVP_SPEC §5.4).

The launch is mocked (no real sbatch); we only exercise the guard logic.

Run: python3 test_restart_watchdog.py
"""

import hashlib
import tempfile
from pathlib import Path
from unittest import mock

import promotion
from promotion import PromotionLedger, restart_watchdog


def _setup(d: str) -> PromotionLedger:
    root = Path(d)
    (root / "prompts").mkdir()
    (root / ".staged").mkdir()
    (root / "data").mkdir()
    return PromotionLedger(repo_root=str(root))


def _stage_and_request(ledger: PromotionLedger):
    root = ledger.repo_root
    (root / "prompts" / "worker.yaml").write_bytes(b"v0")
    (root / ".staged" / "worker.yaml").write_bytes(b"v1")
    return ledger.request_promotion("prompts/worker.yaml", "pending")


def test_noop_without_pending_change():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        res = restart_watchdog(ledger, lambda: 99999, watchdog_interval=120)
        assert res["ok"] is False
        assert "no pending change" in res["reason"]


def test_noop_when_watchdog_healthy():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        _stage_and_request(ledger)
        res = restart_watchdog(ledger, lambda: 30, watchdog_interval=120)
        assert res["ok"] is False
        assert "healthy" in res["reason"]


def test_fires_on_stale_heartbeat():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        _stage_and_request(ledger)
        # First call stale (returns big age), post-check returns fresh.
        ages = iter([99999] + [10] * 50)

        fake = mock.Mock()
        fake.returncode = 0
        fake.stdout = "Submitted batch job 4242"
        fake.stderr = ""
        with mock.patch.object(promotion.subprocess, "run", return_value=fake) as run:
            res = restart_watchdog(
                ledger,
                lambda: next(ages),
                watchdog_interval=120,
                poll_seconds=5,
            )
        assert run.called
        assert res["ok"] is True
        assert res["heartbeat_refreshed"] is True


def test_cooldown_respected():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        _stage_and_request(ledger)
        fake = mock.Mock()
        fake.returncode = 0
        fake.stdout = "Submitted batch job 1"
        fake.stderr = ""
        with mock.patch.object(promotion.subprocess, "run", return_value=fake):
            first = restart_watchdog(
                ledger, lambda: 99999, watchdog_interval=120, poll_seconds=1
            )
        assert first["ok"] is True
        # Second immediate call: cooldown should block (no launch).
        with mock.patch.object(promotion.subprocess, "run") as run2:
            second = restart_watchdog(
                ledger, lambda: 99999, watchdog_interval=120, cooldown_s=600, poll_seconds=1
            )
        assert second["ok"] is False
        assert "cooldown" in second["reason"]
        assert not run2.called


def test_launch_failure_reported():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        _stage_and_request(ledger)
        fake = mock.Mock()
        fake.returncode = 1
        fake.stdout = ""
        fake.stderr = "sbatch: error: no partition"
        with mock.patch.object(promotion.subprocess, "run", return_value=fake):
            res = restart_watchdog(
                ledger, lambda: 99999, watchdog_interval=120, poll_seconds=1
            )
        assert res["ok"] is False
        assert "exited 1" in res["reason"]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ✅ {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} restart_watchdog tests passed")
