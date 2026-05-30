"""
Tests for the promotion ledger (PROMOTE_CONFIRM_MVP_SPEC §5.2/§5.3).

Run: python3 test_promotion.py
"""

import hashlib
import tempfile
import threading
from pathlib import Path

from promotion import (
    PromotionLedger,
    classify_target,
    sha256_file,
    STATE_STAGED,
    STATE_PROMOTED,
    STATE_IN_EFFECT,
    STATE_SUPERSEDED,
    STATE_DRIFT,
)


def _setup(d: str) -> PromotionLedger:
    root = Path(d)
    (root / "prompts").mkdir()
    (root / ".staged").mkdir()
    (root / "data").mkdir()
    return PromotionLedger(repo_root=str(root))


def _stage(root: Path, basename: str, content: bytes) -> str:
    (root / ".staged" / basename).write_bytes(content)
    return hashlib.sha256(content).hexdigest()


def test_classifier():
    ok, restart, _ = classify_target("prompts/worker.yaml")
    assert ok and restart is False
    ok, restart, _ = classify_target("agents.py")
    assert ok and restart is True
    assert classify_target("prompts/sub/x.yaml")[0] is False
    assert classify_target("../etc/passwd")[0] is False
    assert classify_target("/abs/path.py")[0] is False
    assert classify_target("data/foo.json")[0] is False


def test_request_requires_staged_file():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        res = ledger.request_promotion("prompts/worker.yaml", "no staged file yet")
        assert "error" in res


def test_request_and_confirm_staged():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        root = Path(d)
        # live file exists with old content
        (root / "prompts" / "worker.yaml").write_bytes(b"old")
        staged_hash = _stage(root, "worker.yaml", b"new and improved")
        rec = ledger.request_promotion("prompts/worker.yaml", "strengthen evidence gate")
        assert rec["status"] == STATE_STAGED
        assert rec["staged_hash"] == staged_hash
        assert rec["requires_restart"] is False

        # Not promoted yet (live still old).
        conf = ledger.confirm_change(rec["id"])
        assert conf["state"] == STATE_STAGED
        assert conf["promoted"] is False and conf["in_effect"] is False


def test_promote_then_in_effect():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        root = Path(d)
        (root / "prompts" / "worker.yaml").write_bytes(b"old")
        staged_hash = _stage(root, "worker.yaml", b"new content")
        rec = ledger.request_promotion("prompts/worker.yaml", "x")

        # Simulate the watchdog promoting: copy staged → live.
        (root / "prompts" / "worker.yaml").write_bytes(b"new content")
        conf = ledger.confirm_change(rec["id"])
        assert conf["promoted"] is True
        assert conf["in_effect"] is False  # not reloaded yet
        assert conf["state"] == STATE_PROMOTED

        # Simulate loader reload: loaded_hash now == staged_hash.
        conf = ledger.confirm_change(rec["id"], loaded_hash_fn=lambda _t: staged_hash)
        assert conf["in_effect"] is True
        assert conf["state"] == STATE_IN_EFFECT


def test_code_change_requires_restart():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        root = Path(d)
        (root / "agents.py").write_bytes(b"# old")
        _stage(root, "agents.py", b"# new code")
        rec = ledger.request_promotion("agents.py", "fix bug")
        assert rec["requires_restart"] is True
        # promote it
        (root / "agents.py").write_bytes(b"# new code")
        conf = ledger.confirm_change(rec["id"], loaded_hash_fn=lambda _t: "irrelevant")
        assert conf["promoted"] is True
        assert conf["in_effect"] is False  # code needs restart
        assert conf["requires_restart"] is True
        assert conf["state"] == STATE_PROMOTED


def test_supersede():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        root = Path(d)
        (root / "prompts" / "worker.yaml").write_bytes(b"v0")
        _stage(root, "worker.yaml", b"v1")
        r1 = ledger.request_promotion("prompts/worker.yaml", "first")
        _stage(root, "worker.yaml", b"v2")
        r2 = ledger.request_promotion("prompts/worker.yaml", "second")
        c1 = ledger.confirm_change(r1["id"])
        c2 = ledger.confirm_change(r2["id"])
        assert c1["state"] == STATE_SUPERSEDED
        assert c2["state"] == STATE_STAGED


def test_drift():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        root = Path(d)
        (root / "prompts" / "worker.yaml").write_bytes(b"original")
        _stage(root, "worker.yaml", b"staged")
        rec = ledger.request_promotion("prompts/worker.yaml", "x")
        # Live becomes something matching neither staged nor pre-live.
        (root / "prompts" / "worker.yaml").write_bytes(b"tampered-by-someone-else")
        conf = ledger.confirm_change(rec["id"])
        assert conf["state"] == STATE_DRIFT


def test_list_open():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        root = Path(d)
        (root / "prompts" / "worker.yaml").write_bytes(b"v0")
        _stage(root, "worker.yaml", b"v1")
        ledger.request_promotion("prompts/worker.yaml", "pending change")
        opens = ledger.list_open()
        assert len(opens) == 1
        assert opens[0]["target_path"] == "prompts/worker.yaml"


def test_concurrent_writes_are_atomic():
    with tempfile.TemporaryDirectory() as d:
        ledger = _setup(d)
        root = Path(d)
        # Stage 10 distinct top-level files and request them from threads.
        for i in range(10):
            (root / f"mod{i}.py").write_bytes(b"old")
            _stage(root, f"mod{i}.py", f"new{i}".encode())

        def worker(i):
            ledger.request_promotion(f"mod{i}.py", f"reason {i}")

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        records = ledger._read_records()
        assert len(records) == 10, f"expected 10 records, got {len(records)} (lost update?)"


def test_sha256_file_missing():
    with tempfile.TemporaryDirectory() as d:
        assert sha256_file(Path(d) / "nope") is None


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ✅ {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} promotion tests passed")
