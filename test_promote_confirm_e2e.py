"""
Headline acceptance test (PROMOTE_CONFIRM_MVP_SPEC §7/§8):

  stage a prompt change → simulate watchdog promote (cp) → run one loop
  iteration (loader.reload() + AgentRunner.refresh_prompt()) → confirm_change
  returns in_effect:true WITH ZERO RESTARTS.

Offline: AgentRunner is built with a dummy client/model so no network is used;
only refresh_prompt() (which re-reads the YAML) is exercised.

Run: python3 test_promote_confirm_e2e.py
"""

import shutil
import tempfile
from pathlib import Path

from prompt_loader import PromptLoader
from promotion import PromotionLedger, STATE_PROMOTED, STATE_IN_EFFECT
from agents import AgentRunner

WORKER_V0 = """role: worker
system_prompt: |
  You are the worker. VERSION ZERO baseline behavior.
max_steps: 10
temperature: 0.2
"""

WORKER_V1 = """role: worker
system_prompt: |
  You are the worker. VERSION ONE — strengthened evidence-discipline gate.
max_steps: 10
temperature: 0.2
"""


def test_prompt_change_takes_effect_next_cycle_without_restart():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "prompts").mkdir()
        (root / ".staged").mkdir()
        (root / "data").mkdir()
        (root / "prompts" / "worker.yaml").write_text(WORKER_V0)

        loader = PromptLoader(prompts_dir=str(root / "prompts"))
        # Dummy client/model → constructor does no network.
        runner = AgentRunner(
            role="worker", prompt_loader=loader, client=object(), model="dummy"
        )
        runner.refresh_prompt()
        assert "VERSION ZERO" in runner.system_prompt

        ledger = PromotionLedger(repo_root=str(root))

        def loaded_hash_fn(target_path):
            # prompts/worker.yaml → role "worker"
            return loader.get_loaded_hash("worker")

        # 1. Stage the change and request promotion.
        (root / ".staged" / "worker.yaml").write_text(WORKER_V1)
        rec = ledger.request_promotion("prompts/worker.yaml", "strengthen gate")
        assert rec["requires_restart"] is False
        conf = ledger.confirm_change(rec["id"], loaded_hash_fn=loaded_hash_fn)
        assert conf["promoted"] is False and conf["in_effect"] is False

        # 2. Simulate the watchdog promoting staged → live.
        shutil.copy(root / ".staged" / "worker.yaml", root / "prompts" / "worker.yaml")

        # Promoted, but the running process hasn't reloaded yet.
        conf = ledger.confirm_change(rec["id"], loaded_hash_fn=loaded_hash_fn)
        assert conf["promoted"] is True
        assert conf["in_effect"] is False
        assert conf["state"] == STATE_PROMOTED
        # The live process still runs the old prompt.
        assert "VERSION ZERO" in runner.system_prompt

        # 3. One main-loop iteration: reload + refresh. NO RESTART.
        loader.reload()
        runner.refresh_prompt()
        assert "VERSION ONE" in runner.system_prompt, "hot-reload did not take effect"

        # 4. confirm_change now reports in_effect with zero restarts.
        conf = ledger.confirm_change(rec["id"], loaded_hash_fn=loaded_hash_fn)
        assert conf["in_effect"] is True
        assert conf["state"] == STATE_IN_EFFECT
        assert conf["requires_restart"] is False


def test_bad_staged_yaml_does_not_crash_refresh():
    """A malformed promoted prompt must not crash the cycle (fail-safe)."""
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "prompts").mkdir()
        (root / "prompts" / "worker.yaml").write_text(WORKER_V0)
        loader = PromptLoader(prompts_dir=str(root / "prompts"))
        runner = AgentRunner(
            role="worker", prompt_loader=loader, client=object(), model="dummy"
        )
        runner.refresh_prompt()
        assert "VERSION ZERO" in runner.system_prompt

        # Corrupt the live file, reload, refresh — must keep last-good value.
        (root / "prompts" / "worker.yaml").write_text("{{ this is : not valid yaml ::")
        loader.reload()
        runner.refresh_prompt()  # must not raise
        assert "VERSION ZERO" in runner.system_prompt


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ✅ {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} e2e promote-confirm tests passed")
