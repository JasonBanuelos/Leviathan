"""
Rate-aware scheduler — Stage 1 sub-stage 1d.

Why this exists (audit H.1/H.5 + the job 537173 full-log review, briefing §45):
in the fast-call K2.6 regime the binding constraint is the *per-minute burst*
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
        sleeper=time.sleep,
        clock=time.monotonic,
    ):
        self.burst_limit = (
            burst_limit if burst_limit is not None
            else _env_int("LEVIATHAN_BURST_LIMIT", 30)
        )
        self.burst_window = (
            burst_window if burst_window is not None
            else _env_float("LEVIATHAN_BURST_WINDOW", 60.0)
        )
        self.hourly_limit = (
            hourly_limit if hourly_limit is not None
            else _env_int("LEVIATHAN_HOURLY_LIMIT", 1000)
        )
        # Headroom below the hard ceiling for races and other roles' calls.
        self.safety_margin = (
            safety_margin if safety_margin is not None
            else _env_int("LEVIATHAN_RATE_SAFETY_MARGIN", 2)
        )
        self._sleep = sleeper
        self._clock = clock
        self._times: deque[float] = deque()  # monotonic ts, ascending, pruned 1h
        self._lock = threading.Lock()
        self.total_calls = 0
        self.total_wait = 0.0

    @property
    def effective_burst(self) -> int:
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

    def fanout_allowance(self, expected_calls_per_child: int, desired: int) -> int:
        """How many children (scouts/workers) may be dispatched right now
        without exceeding the burst budget. The shared gate for spawn_scouts and
        parallel worker dispatch (briefing §5.7/§5.8). Does not reserve the
        budget — callers acquire() per child as those calls actually fire."""
        if desired <= 0:
            return 0
        if expected_calls_per_child <= 0:
            return desired
        with self._lock:
            now = self._clock()
            self._prune(now)
            remaining = max(0, self.effective_burst - self._recent(now))
        return max(0, min(desired, remaining // expected_calls_per_child))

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
