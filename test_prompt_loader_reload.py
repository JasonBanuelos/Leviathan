"""
Tests for PromptLoader hot-reload hash tracking (PROMOTE_CONFIRM_MVP_SPEC §5.1).

Run: python3 test_prompt_loader_reload.py
"""

import hashlib
import tempfile
from pathlib import Path

from prompt_loader import PromptLoader

_MINIMAL_YAML = """role: {role}
system_prompt: |
  {body}
max_steps: 5
temperature: 0.3
"""


def _write(dir_path: Path, role: str, body: str) -> str:
    raw = _MINIMAL_YAML.format(role=role, body=body).encode()
    (dir_path / f"{role}.yaml").write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_hash_recorded_on_load():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d)
        h = _write(p, "worker", "version one")
        loader = PromptLoader(prompts_dir=str(p))
        assert loader.get_loaded_hash("worker") is None  # not loaded yet
        loader.load("worker")
        assert loader.get_loaded_hash("worker") == h


def test_hash_changes_when_file_changes():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d)
        _write(p, "worker", "version one")
        loader = PromptLoader(prompts_dir=str(p))
        loader.load("worker")
        h1 = loader.get_loaded_hash("worker")

        # Rewrite the file; cache must still hold the OLD hash until reload.
        h2_expected = _write(p, "worker", "version two — different")
        loader.load("worker")  # cache hit → unchanged
        assert loader.get_loaded_hash("worker") == h1
        assert h1 != h2_expected

        loader.reload("worker")
        assert loader.get_loaded_hash("worker") is None  # dropped on reload
        loader.load("worker")
        assert loader.get_loaded_hash("worker") == h2_expected


def test_reload_all_drops_hashes():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d)
        _write(p, "worker", "w")
        _write(p, "reviewer", "r")
        loader = PromptLoader(prompts_dir=str(p))
        loader.load("worker")
        loader.load("reviewer")
        assert loader.get_loaded_hash("worker") is not None
        assert loader.get_loaded_hash("reviewer") is not None
        loader.reload()
        assert loader.get_loaded_hash("worker") is None
        assert loader.get_loaded_hash("reviewer") is None


def test_loaded_hash_matches_file_bytes():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d)
        _write(p, "worker", "exact bytes matter")
        loader = PromptLoader(prompts_dir=str(p))
        loader.load("worker")
        on_disk = hashlib.sha256((p / "worker.yaml").read_bytes()).hexdigest()
        assert loader.get_loaded_hash("worker") == on_disk


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ✅ {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} prompt-loader reload tests passed")
