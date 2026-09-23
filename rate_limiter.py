"""
Rate-aware scheduler — Stage 1 sub-stage 1d.

⚠️ **Status 2026-08-21: burst/hourly pacing is DISARMED by default.** ARC's
published limits changed — the per-minute and hourly request ceilings this
module was built to pace against no longer appear in the docs. The only
documented limits are concurrency (rejected, not queued, when exceeded) and
8,000 tokens per non-streaming request. So `request_slot()`'s concurrency
semaphores are now the load-bearing half and the pacer is inert
unless `LEVIATHAN_BURST_LIMIT` / `_HOURLY_LIMIT` are set positive.
**2026-09-23: concurrency is now PER MODEL** — see the ARC_* tables below;
callers pass `model=` to request_slot(). The pacer
is kept rather than deleted because a removed limit can be reinstated, and
re-deriving a correct sliding-window pacer under deadline is expensive. The
history below explains why it was built and stays accurate for that era.

Why this exists (audit H.1/H.5 + the job 537173 full-log review, briefing §45):
in the fast-call K2.6 regime the binding constraint was the *per-minute burst*
ceiling (~30 req/min on the shared model), and it is tripped by a single
agent's sequential step loop — NOT by parallel fanout. A 30-step brainstormer
cycle at ~1-2 s/call issues ~30 requests inside one minute and 429s on its
forced-decision call, wasting the whole cycle (3 such trips in 537173: the boot
mark_goal_done burst plus two ordinary 30-step cycles at 02:03 and 02:11). The
original §5.7 sketch gated *fanout* against the loose 1000/hr ceiling; that does
not address the observed failure. So 1d is first and foremost a global pacer
that every LLM call passes through.

`acquire()` blocks just long enough to keep the trailing-`burst_window` request
count under `effective_burst`, then records the call. `fanout_allowance()` is
the same primitive expressed for dispatch: how many scouts/workers may start now
without blowing the burst budget (the shared gate §5.7/§5.8 call for, ready for
when those land). `snapshot()` exposes the live state for once-per-iteration
logging.

Process-global and thread-safe — correct for the in-process worker threading
model (§5.8: threads share this counter). It is NOT shared across separate OS
processes; the design is single-process (a second concurrent process would
share the API key's server-side limit but not this counter — out of scope, and
avoided by the restart/watchdog discipline). All thresholds are env-overridable
(LEVIATHAN_* convention).
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from contextlib import contextmanager


# ── ARC per-model concurrency (docs read 2026-09-23) ─────────────────────
# ARC moved from one per-user ceiling (10) to per-model limits: "Maximum
# concurrent requests: Per model. Concurrency varies per model. Additional
# requests are rejected…". The model table gives a number only on the FIRST
# row of each family — gpt-oss-120b 10, GLM-5.3 4, DeepSeek-V4.1-Flash 10 —
# and leaves the variant rows beneath it blank.
#
# That blank is ambiguous, and the evidence to hand cannot settle it: the
# PDF's text coordinates put each number on its family's first row, which a
# top-aligned merged cell and a per-row value both produce, and
# docs.arc.vt.edu was not reachable from the session that wrote this. Two
# readings:
#   (a) merged cell — the variants are reasoning_effort presets of one
#       deployment and share the family's pool;
#   (b) per row — a blank variant has its own smaller limit (Jason read
#       GLM-5.3-thinking-high as 1).
# Enforced: BOTH. Every model holds a slot in its family pool (a), and a
# blank-row variant also holds one in its own pool of
# LEVIATHAN_BLANK_ROW_CONCURRENCY, default 1 (b). An over-limit request is
# REJECTED and costs a whole cycle; waiting costs only latency, so the
# ambiguity resolves toward waiting. In practice only the three parallel
# knowledge scouts ever overlap, so reading (b) serialises scouts and
# nothing else. Once ARC confirms (a), set LEVIATHAN_BLANK_ROW_CONCURRENCY=0
# to drop the variant pools. Do not "simplify" this to one pool per family
# without that confirmation.
#
# agents._MODEL_FAMILIES holds the same lineup as role tiers;
# test_rate_limiter.py asserts the two id sets are identical, so a model
# added to one table and not the other fails the suite, not the first boot.
ARC_FAMILY_CONCURRENCY = {
    "gpt-oss-120b": 10,
    "GLM-5.3": 4,
    "DeepSeek-V4.1-Flash": 10,
}
# model id → (family, whether the docs row carries its own number)
ARC_MODELS = {
    "gpt-oss-120b": ("gpt-oss-120b", True),
    "gpt-oss-120b-thinking-low": ("gpt-oss-120b", False),
    "gpt-oss-120b-thinking-high": ("gpt-oss-120b", False),
    "GLM-5.3": ("GLM-5.3", True),
    "GLM-5.3-thinking-high": ("GLM-5.3", False),
    "DeepSeek-V4.1-Flash": ("DeepSeek-V4.1-Flash", True),
    "DeepSeek-V4.1-Flash-thinking-low": ("DeepSeek-V4.1-Flash", False),
    "DeepSeek-V4.1-Flash-thinking-max": ("DeepSeek-V4.1-Flash", False),
}
# A model id ARC's table does not list has an unknown limit: one at a time.
UNKNOWN_MODEL_CONCURRENCY = 1


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


class RateLimiter:
    """Global pacer for LLM API calls keyed on a sliding burst window.

    A sliding 60s window capped at `effective_burst` is strictly safe against a
    server-side fixed-window limiter of the same size: it guarantees no more
    than `effective_burst` calls in ANY `burst_window` span, hence no more than
    that in any clock-minute the server might count.
    """

    def __init__(
        self,
        burst_limit: int | None = None,
        burst_window: float | None = None,
        hourly_limit: int | None = None,
        safety_margin: int | None = None,
        max_concurrent: int | None = None,
        blank_row_concurrency: int | None = None,
        sleeper=time.sleep,
        clock=time.monotonic,
    ):
        # ARC's published limits changed (docs read 2026-08-21): the
        # per-minute and hourly request ceilings this limiter was built to
        # pace against are GONE. The only documented limits are now 10
        # concurrent requests and 8,000 tokens per non-streaming request.
        # So burst/hourly pacing defaults to DISABLED (0) — it now buys
        # nothing but latency — while the machinery is kept intact, because
        # a provider that removed a limit can reinstate one, and re-deriving
        # a correct sliding-window pacer under deadline is the expensive
        # version of this. Set LEVIATHAN_BURST_LIMIT / _HOURLY_LIMIT to a
        # positive number to arm it again.
        #
        # Concurrency is a different axis and is still enforced hard: the
        # docs say excess requests are *rejected*, not queued, so the
        # semaphore in request_slot() is load-bearing.
        self.burst_limit = (
            burst_limit if burst_limit is not None
            else _env_int("LEVIATHAN_BURST_LIMIT", 0)
        )
        self.burst_window = (
            burst_window if burst_window is not None
            else _env_float("LEVIATHAN_BURST_WINDOW", 60.0)
        )
        self.hourly_limit = (
            hourly_limit if hourly_limit is not None
            else _env_int("LEVIATHAN_HOURLY_LIMIT", 0)
        )
        # Headroom below the hard ceiling for races and other roles' calls.
        self.safety_margin = (
            safety_margin if safety_margin is not None
            else _env_int("LEVIATHAN_RATE_SAFETY_MARGIN", 2)
        )
        # Process-wide in-flight ceiling. ARC's own limit was 10 per user
        # (docs, 2026-06); since 2026-09 it is per model (the pools below)
        # and no user-wide number is documented. Kept at 10 as a backstop
        # over all models combined. A request is in-flight for its full
        # duration — including stream consumption — so this is a separate
        # axis from the per-minute request-start pacing above.
        self.max_concurrent = (
            max_concurrent if max_concurrent is not None
            else _env_int("LEVIATHAN_MAX_CONCURRENT", 10)
        )
        self._slots = threading.Semaphore(self.max_concurrent)
        self._in_flight = 0
        # Per-model pools — see the ARC_* tables at the top of this module.
        # 0 = reading (a) only: blank-row variants share their family pool.
        self.blank_row_concurrency = (
            blank_row_concurrency if blank_row_concurrency is not None
            else _env_int("LEVIATHAN_BLANK_ROW_CONCURRENCY", 1)
        )
        self._pools: dict[str, tuple[threading.Semaphore, int]] = {}
        self._pool_in_use: dict[str, int] = {}
        self._warned_unknown: set[str] = set()
        self._sleep = sleeper
        self._clock = clock
        self._times: deque[float] = deque()  # monotonic ts, ascending, pruned 1h
        self._lock = threading.Lock()
        self.total_calls = 0
        self.total_wait = 0.0

    @property
    def pacing_enabled(self) -> bool:
        """False when burst pacing is disarmed (the ARC 2026-08 default)."""
        return self.burst_limit > 0

    @property
    def effective_burst(self) -> int:
        if not self.pacing_enabled:
            return 0
        return max(1, self.burst_limit - self.safety_margin)

    def _prune(self, now: float) -> None:
        cutoff = now - 3600.0
        while self._times and self._times[0] < cutoff:
            self._times.popleft()

    def _recent(self, now: float) -> int:
        """Count calls in the trailing burst window. Timestamps are ascending,
        so scan from the tail and stop at the first that falls outside."""
        wstart = now - self.burst_window
        c = 0
        for t in reversed(self._times):
            if t >= wstart:
                c += 1
            else:
                break
        return c

    def acquire(self, label: str = "", record: bool = True) -> float:
        """Block until a call may proceed under the burst ceiling, then record
        it. Returns the seconds waited (0.0 when no wait was needed)."""
        waited = 0.0
        if not self.pacing_enabled:
            # Disarmed: still record the call so snapshot()/vitals keep
            # counting throughput honestly, but never sleep.
            with self._lock:
                now = self._clock()
                self._prune(now)
                if record:
                    self._times.append(now)
                    self.total_calls += 1
            return 0.0
        while True:
            with self._lock:
                now = self._clock()
                self._prune(now)
                recent = self._recent(now)
                if recent < self.effective_burst:
                    if record:
                        self._times.append(now)
                        self.total_calls += 1
                        self.total_wait += waited
                    return waited
                # At the ceiling: wait until the oldest in-window call ages out.
                wstart = now - self.burst_window
                oldest_in_window = next(t for t in self._times if t >= wstart)
                sleep_for = max(0.05, (oldest_in_window + self.burst_window) - now + 0.05)
            print(
                f"      [RateLimit] pacing {label or 'call'}: "
                f"{recent}/{self.effective_burst} in {self.burst_window:.0f}s "
                f"window — waiting {sleep_for:.1f}s"
            )
            self._sleep(sleep_for)
            waited += sleep_for

    def pools_for(self, model: str | None) -> list[tuple[str, int]]:
        """The (pool name, limit) pairs a request to ``model`` must hold,
        in acquisition order. None → [] (the global ceiling only; kept for
        label-only callers). Variant before family before global, the same
        order for every request, so two requests can never each hold what
        the other is waiting for."""
        if not model:
            return []
        entry = ARC_MODELS.get(model)
        if entry is None:
            with self._lock:
                first = model not in self._warned_unknown
                self._warned_unknown.add(model)
            if first:
                print(f"⚠️  [RateLimit] model {model!r} is not in ARC's "
                      f"concurrency table (docs read 2026-09-23) — limiting "
                      f"it to {UNKNOWN_MODEL_CONCURRENCY} in flight")
            return [(f"model:{model}", UNKNOWN_MODEL_CONCURRENCY)]
        family, row_has_number = entry
        pools = []
        if not row_has_number and self.blank_row_concurrency > 0:
            pools.append((f"variant:{model}", self.blank_row_concurrency))
        pools.append((f"family:{family}", ARC_FAMILY_CONCURRENCY[family]))
        return pools

    def _pool(self, name: str, limit: int) -> threading.Semaphore:
        with self._lock:
            if name not in self._pools:
                self._pools[name] = (threading.Semaphore(limit), limit)
                self._pool_in_use[name] = 0
            return self._pools[name][0]

    def _take(self, sem: threading.Semaphore, what: str, label: str) -> None:
        if not sem.acquire(blocking=False):
            print(f"      [RateLimit] {label or 'call'}: {what} — "
                  f"waiting for a slot")
            sem.acquire()

    @contextmanager
    def request_slot(self, label: str = "", model: str | None = None):
        """Hold in-flight slots for the duration of one API request, with
        burst pacing on entry. Wrap the WHOLE request — for streaming calls
        that includes consuming the stream, since the request stays in-flight
        server-side until the last chunk. This is what enforces ARC's
        per-model concurrency limits (pass ``model``) and the process-wide
        ceiling; acquire() alone only paces request *starts*."""
        held: list[tuple[str, threading.Semaphore]] = []
        got_global = False
        try:
            for name, limit in self.pools_for(model):
                sem = self._pool(name, limit)
                self._take(sem, f"{name} at its limit of {limit}", label)
                held.append((name, sem))
                with self._lock:
                    self._pool_in_use[name] += 1
            self._take(self._slots,
                       f"{self.max_concurrent} requests in flight", label)
            got_global = True
            with self._lock:
                self._in_flight += 1
            self.acquire(label=label)
            yield
        finally:
            if got_global:
                with self._lock:
                    self._in_flight -= 1
                self._slots.release()
            for name, sem in reversed(held):
                with self._lock:
                    self._pool_in_use[name] -= 1
                sem.release()

    def fanout_allowance(self, expected_calls_per_child: int, desired: int) -> int:
        """How many children (scouts/workers) may be dispatched right now
        without exceeding the burst budget or the in-flight ceiling. The shared
        gate for spawn_scouts and parallel worker dispatch (briefing §5.7/§5.8).
        Advisory sizing only — it does not reserve budget; per-call
        request_slot()/acquire() provide the hard guarantee as calls fire."""
        if desired <= 0:
            return 0
        with self._lock:
            now = self._clock()
            self._prune(now)
            remaining = max(0, self.effective_burst - self._recent(now))
            # Leave one in-flight slot free for the parent / other roles so a
            # full fanout cannot starve the rest of the pipeline.
            free_slots = max(0, self.max_concurrent - self._in_flight - 1)
        # With pacing disarmed the burst budget is not a constraint at all,
        # so concurrency alone bounds the fanout. Without this the
        # zero-budget `remaining` would collapse every fanout to 0 children.
        if not self.pacing_enabled or expected_calls_per_child <= 0:
            return min(desired, free_slots)
        return max(0, min(desired, free_slots,
                          remaining // expected_calls_per_child))

    def snapshot(self) -> dict:
        with self._lock:
            now = self._clock()
            self._prune(now)
            return {
                "last_min": self._recent(now),
                "last_hour": len(self._times),
                "burst_limit": self.burst_limit,
                "effective_burst": self.effective_burst,
                "hourly_limit": self.hourly_limit,
                "in_flight": self._in_flight,
                "max_concurrent": self.max_concurrent,
                "pools_in_use": {
                    name: f"{self._pool_in_use[name]}/{limit}"
                    for name, (_, limit) in self._pools.items()
                    if self._pool_in_use[name]
                },
                "total_calls": self.total_calls,
                "total_wait_s": round(self.total_wait, 1),
            }


_GLOBAL_LIMITER: RateLimiter | None = None
_GLOBAL_LOCK = threading.Lock()


def get_rate_limiter() -> RateLimiter:
    """Return the process-global limiter, creating it on first use."""
    global _GLOBAL_LIMITER
    if _GLOBAL_LIMITER is None:
        with _GLOBAL_LOCK:
            if _GLOBAL_LIMITER is None:
                _GLOBAL_LIMITER = RateLimiter()
    return _GLOBAL_LIMITER
