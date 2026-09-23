"""Standalone tests for rate_limiter (Stage 1 sub-stage 1d).

Run: python3 test_rate_limiter.py
Uses an injected fake clock/sleeper so the windowing math is exercised
deterministically with no real waiting. A final real-thread block smoke-tests
lock safety. Exit code 0 = all pass.
"""

import sys
import threading
import time

from rate_limiter import RateLimiter


class FakeClock:
    """Monotonic clock we advance by hand; .sleep advances it (no real wait)."""

    def __init__(self, t0=1000.0):
        self.t = t0

    def __call__(self):
        return self.t

    def sleep(self, dt):
        self.t += dt

    def advance(self, dt):
        self.t += dt


def approx(a, b, eps=1e-6):
    return abs(a - b) < eps


def test_under_ceiling_never_waits():
    clk = FakeClock()
    rl = RateLimiter(burst_limit=5, burst_window=10.0, safety_margin=0,
                     clock=clk, sleeper=clk.sleep)
    for _ in range(5):
        assert rl.acquire() == 0.0, "calls under the ceiling must not wait"
    assert clk.t == 1000.0, "no time should have passed"


def test_ceiling_blocks_until_oldest_ages_out():
    clk = FakeClock()
    rl = RateLimiter(burst_limit=5, burst_window=10.0, safety_margin=0,
                     clock=clk, sleeper=clk.sleep)
    for _ in range(5):
        rl.acquire()                       # 5 calls at t=1000
    waited = rl.acquire()                   # 6th must pace
    assert approx(waited, 10.05), f"expected ~10.05s wait, got {waited}"
    assert approx(clk.t, 1010.05), "clock should have advanced by the wait"
    snap = rl.snapshot()
    assert snap["last_min"] == 1, "only the paced call is within the fresh window"
    assert snap["last_hour"] == 6, "all six calls are within the hour"


def test_sliding_window_spaced_calls_do_not_pile_up():
    clk = FakeClock(2000.0)
    rl = RateLimiter(burst_limit=3, burst_window=10.0, safety_margin=0,
                     clock=clk, sleeper=clk.sleep)
    for _ in range(3):
        assert rl.acquire() == 0.0
        clk.advance(4.0)                    # space 4s apart: 2000, 2004, 2008
    # At t=2012 the 2000 call has aged out of the 10s window -> room exists.
    assert rl.acquire() == 0.0, "spaced-out calls must not trip the burst window"


def test_safety_margin_reduces_effective_ceiling():
    rl = RateLimiter(burst_limit=30, burst_window=60.0, safety_margin=2)
    assert rl.effective_burst == 28
    rl2 = RateLimiter(burst_limit=3, burst_window=60.0, safety_margin=10)
    assert rl2.effective_burst == 1, "effective burst floors at 1"


def test_fanout_allowance():
    clk = FakeClock(3000.0)
    rl = RateLimiter(burst_limit=10, burst_window=60.0, safety_margin=0,
                     clock=clk, sleeper=clk.sleep)
    assert rl.fanout_allowance(3, 5) == 3        # min(5, 10//3)
    for _ in range(8):
        rl.acquire()                              # recent = 8, remaining = 2
    assert rl.fanout_allowance(3, 5) == 0         # 2 // 3 == 0
    assert rl.fanout_allowance(1, 5) == 2         # min(5, 2//1)
    assert rl.fanout_allowance(3, 0) == 0         # desired 0
    assert rl.fanout_allowance(0, 4) == 4         # unknown cost -> desired


def test_paced_30_step_cycle_stays_under_30_per_min():
    """The job 537173 failure: a 30-step cycle at ~1.5s/call would 429. With the
    limiter (effective 28/60s), the same 30 calls succeed, paced under ceiling."""
    clk = FakeClock()
    rl = RateLimiter(burst_limit=30, burst_window=60.0, safety_margin=2,
                     clock=clk, sleeper=clk.sleep)
    for _ in range(30):
        rl.acquire(label="brainstormer")
        clk.advance(1.5)                          # model's own ~1.5s/call
    # Invariant: at no point did the trailing-60s window exceed the effective
    # ceiling (acquire enforces this before recording). Spot-check the end state.
    snap = rl.snapshot()
    assert snap["last_min"] <= rl.effective_burst, (
        f"window {snap['last_min']} exceeded ceiling {rl.effective_burst}"
    )
    assert snap["total_calls"] == 30
    assert snap["total_wait_s"] > 0, "a 30-call burst at 1.5s/call must pace"


def test_request_slot_enforces_max_concurrent():
    """The ARC max-concurrent-requests ceiling (10 per user; 2 here for the
    test): at no point may more than max_concurrent requests be in flight,
    no matter how many threads want one."""
    rl = RateLimiter(burst_limit=10_000, burst_window=60.0, safety_margin=0,
                     max_concurrent=2)
    hold = threading.Event()
    lock = threading.Lock()
    active = [0]
    max_seen = [0]

    def worker():
        with rl.request_slot("t"):
            with lock:
                active[0] += 1
                max_seen[0] = max(max_seen[0], active[0])
            hold.wait(2.0)
            with lock:
                active[0] -= 1

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    time.sleep(0.3)                      # two enter and park; three block
    assert rl.snapshot()["in_flight"] == 2, "exactly max_concurrent in flight"
    hold.set()
    for t in threads:
        t.join()
    assert max_seen[0] <= 2, f"in-flight peaked at {max_seen[0]}, cap is 2"
    assert rl.snapshot()["in_flight"] == 0, "all slots released"
    assert rl.total_calls == 5, "every thread eventually got through"


def test_request_slot_releases_on_exception():
    rl = RateLimiter(burst_limit=10_000, burst_window=60.0, safety_margin=0,
                     max_concurrent=1)
    try:
        with rl.request_slot("x"):
            raise ValueError("boom")
    except ValueError:
        pass
    assert rl.snapshot()["in_flight"] == 0, "slot must release on exception"
    with rl.request_slot("y"):             # must not deadlock
        assert rl.snapshot()["in_flight"] == 1


def test_fanout_allowance_bounded_by_free_slots():
    """Fanout sizing reserves one slot for the parent/other roles and never
    hands out more children than free in-flight slots."""
    rl = RateLimiter(burst_limit=100, burst_window=60.0, safety_margin=0,
                     max_concurrent=4)
    assert rl.fanout_allowance(1, 10) == 3        # 4 slots - 0 in flight - 1 reserve
    with rl.request_slot("a"), rl.request_slot("b"):
        assert rl.fanout_allowance(1, 10) == 1    # 4 - 2 - 1
    assert rl.fanout_allowance(0, 10) == 3        # unknown cost -> slots bound


def test_thread_safety_count_integrity():
    # High ceiling so nothing paces; pure lock-contention smoke test.
    rl = RateLimiter(burst_limit=10_000, burst_window=60.0, safety_margin=0)
    n_threads, per = 16, 100

    def worker():
        for _ in range(per):
            rl.acquire()

    threads = [threading.Thread(target=worker) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert rl.total_calls == n_threads * per, (
        f"expected {n_threads * per} recorded, got {rl.total_calls}"
    )


# ── Per-model concurrency (ARC docs 2026-09-23) ──────────────────────────


def _peak_concurrency(rl, models, settle=0.3):
    """Start one thread per entry in ``models``, each holding
    request_slot(model=m) until released. Returns (peak per model id,
    peak per family, in-flight snapshot while parked)."""
    from rate_limiter import ARC_MODELS
    hold = threading.Event()
    lock = threading.Lock()
    active_m, active_f, peak_m, peak_f = {}, {}, {}, {}

    def worker(m):
        fam = ARC_MODELS.get(m, (m, True))[0]
        with rl.request_slot("t", model=m):
            with lock:
                active_m[m] = active_m.get(m, 0) + 1
                active_f[fam] = active_f.get(fam, 0) + 1
                peak_m[m] = max(peak_m.get(m, 0), active_m[m])
                peak_f[fam] = max(peak_f.get(fam, 0), active_f[fam])
            hold.wait(3.0)
            with lock:
                active_m[m] -= 1
                active_f[fam] -= 1

    threads = [threading.Thread(target=worker, args=(m,)) for m in models]
    for t in threads:
        t.start()
    time.sleep(settle)
    parked = rl.snapshot()
    hold.set()
    for t in threads:
        t.join()
    return peak_m, peak_f, parked


def test_tables_list_the_same_models():
    """agents._MODEL_FAMILIES (role tiers) and rate_limiter.ARC_MODELS
    (concurrency) are two copies of one docs page. A model in one and not
    the other would either be unlimited-by-default or unreachable."""
    import agents
    from rate_limiter import ARC_MODELS, ARC_FAMILY_CONCURRENCY
    assert set(ARC_MODELS) == agents._KNOWN_MODEL_IDS, (
        f"only in rate_limiter: {set(ARC_MODELS) - agents._KNOWN_MODEL_IDS}; "
        f"only in agents: {agents._KNOWN_MODEL_IDS - set(ARC_MODELS)}")
    assert {f for f, _ in ARC_MODELS.values()} == set(ARC_FAMILY_CONCURRENCY)
    assert agents.DEFAULT_MODEL_FAMILY in agents._MODEL_FAMILIES
    for gone in ("Kimi-K3", "Kimi-K2.6", "GLM-5.2", "DeepSeek-V4-Flash"):
        assert gone not in agents._MODEL_FAMILIES, f"{gone} is retired"
        assert not any(i.startswith(gone) for i in agents._KNOWN_MODEL_IDS)


def test_pools_for_readings():
    from rate_limiter import UNKNOWN_MODEL_CONCURRENCY
    both = RateLimiter(blank_row_concurrency=1)
    assert both.pools_for("GLM-5.3") == [("family:GLM-5.3", 4)]
    assert both.pools_for("GLM-5.3-thinking-high") == [
        ("variant:GLM-5.3-thinking-high", 1), ("family:GLM-5.3", 4)]
    assert both.pools_for("DeepSeek-V4.1-Flash-thinking-max") == [
        ("variant:DeepSeek-V4.1-Flash-thinking-max", 1),
        ("family:DeepSeek-V4.1-Flash", 10)]
    shared = RateLimiter(blank_row_concurrency=0)
    assert shared.pools_for("GLM-5.3-thinking-high") == [("family:GLM-5.3", 4)]
    assert both.pools_for(None) == [], "label-only callers: global only"
    assert both.pools_for("Kimi-K3") == [
        ("model:Kimi-K3", UNKNOWN_MODEL_CONCURRENCY)], "unknown → strict"


def test_blank_row_defaults_to_strict():
    """The conservative reading is the default, not an opt-in."""
    import os
    saved = os.environ.pop("LEVIATHAN_BLANK_ROW_CONCURRENCY", None)
    try:
        assert RateLimiter().blank_row_concurrency == 1
    finally:
        if saved is not None:
            os.environ["LEVIATHAN_BLANK_ROW_CONCURRENCY"] = saved


def test_family_limit_enforced():
    rl = RateLimiter(blank_row_concurrency=1)
    peak_m, _, parked = _peak_concurrency(rl, ["GLM-5.3"] * 7)
    assert peak_m["GLM-5.3"] == 4, f"GLM-5.3 peaked at {peak_m['GLM-5.3']}, cap 4"
    assert parked["pools_in_use"] == {"family:GLM-5.3": "4/4"}, parked
    assert rl.snapshot()["in_flight"] == 0 and rl.snapshot()["pools_in_use"] == {}
    assert rl.total_calls == 7, "every request eventually ran"


def test_blank_variant_and_family_both_enforced():
    """Reading (b) caps thinking-high at 1; reading (a) caps the family at
    4 across GLM-5.3 and thinking-high combined. Both must hold at once."""
    rl = RateLimiter(blank_row_concurrency=1)
    peak_m, peak_f, _ = _peak_concurrency(
        rl, ["GLM-5.3-thinking-high"] * 3 + ["GLM-5.3"] * 5)
    assert peak_m["GLM-5.3-thinking-high"] == 1, peak_m
    assert peak_f["GLM-5.3"] <= 4, f"GLM family peaked at {peak_f['GLM-5.3']}"
    assert rl.total_calls == 8


def test_shared_reading_lifts_variant_cap():
    rl = RateLimiter(blank_row_concurrency=0)
    peak_m, _, _ = _peak_concurrency(rl, ["GLM-5.3-thinking-high"] * 6)
    assert peak_m["GLM-5.3-thinking-high"] == 4, peak_m


def test_full_pool_does_not_block_other_models():
    """Per-model means per model: a saturated GLM pool must not hold up a
    DeepSeek request (the old single semaphore could only do global)."""
    rl = RateLimiter(blank_row_concurrency=1)
    peak_m, _, parked = _peak_concurrency(
        rl, ["GLM-5.3"] * 6 + ["DeepSeek-V4.1-Flash"] * 3)
    assert peak_m["DeepSeek-V4.1-Flash"] == 3, peak_m
    assert parked["in_flight"] == 7, f"4 GLM + 3 DeepSeek parked, got {parked}"


def test_model_pools_release_on_exception():
    rl = RateLimiter(blank_row_concurrency=1)
    for _ in range(3):
        try:
            with rl.request_slot("x", model="GLM-5.3-thinking-high"):
                raise ValueError("boom")
        except ValueError:
            pass
    snap = rl.snapshot()
    assert snap["in_flight"] == 0 and snap["pools_in_use"] == {}, snap
    with rl.request_slot("y", model="GLM-5.3-thinking-high"):  # no deadlock
        assert rl.snapshot()["pools_in_use"] == {
            "variant:GLM-5.3-thinking-high": "1/1", "family:GLM-5.3": "1/4"}


def test_every_call_site_passes_model():
    """A request_slot() call without model= silently skips every per-model
    pool — registered, not reachable. Checked over the tracked tree, not a
    hand-kept list of call sites."""
    import ast
    import os
    import subprocess
    repo = os.path.dirname(os.path.abspath(__file__))
    files = subprocess.run(["git", "-C", repo, "ls-files", "*.py"],
                           capture_output=True, text=True).stdout.split()
    sites, missing = 0, []
    for f in files:
        base = os.path.basename(f)
        if base.startswith(("test_", "staged_")) or base == "rate_limiter.py":
            continue
        tree = ast.parse(open(os.path.join(repo, f)).read(), f)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "request_slot"):
                sites += 1
                if not any(k.arg == "model" for k in node.keywords):
                    missing.append(f"{f}:{node.lineno}")
    assert sites >= 5, f"found only {sites} request_slot call sites — scan broken?"
    assert not missing, f"request_slot without model=: {missing}"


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
