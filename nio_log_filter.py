"""Suppress matrix-nio's repeating "No/Missing Olm/Megolm session" crypto log
noise without hiding anything actionable.

Why this is its own module (and not inline in matrix_client): the prior fix
(briefing §36, commit 0c8f2db) attached a ``logging.Filter`` only to the
``nio.*`` loggers that existed *at import time*. That misses the actual
emitters — nio's crypto loggers (``nio.crypto.sessions``,
``nio.crypto.olm_machine``, …) are created lazily when the Olm machine
initialises on first login/sync, **after** import, so they never received the
filter. And a ``Filter`` on a *parent* logger is not consulted for records
propagated up from *child* loggers — only handler-level filters are. So the
noise sailed straight through to ``lastResort`` / the root handlers and into the
logs. The briefing even noted the filter was never verified against a live run.

This version filters at the points every nio record passes through *at emit
time*, regardless of when a child logger is created:

  * ``logging.lastResort`` — the default WARNING→stderr sink when logging is
    unconfigured (the common case here; there is no ``basicConfig`` in the
    codebase), so nio WARNINGs land here;
  * the root logger's handlers — when the host has configured logging; handler
    filters *do* see records propagated from any nio child logger, which is what
    makes this timing-independent;
  * each ``nio.*`` logger and its own handlers — covers ``propagate=False``
    setups and direct emission at the source.

``install_nio_log_filter()`` is idempotent (singleton filter, dedup by
identity), so it is safe to call at import and again after login once the crypto
loggers exist. The module depends only on stdlib ``logging`` — no matrix-nio —
so it is unit-testable without nio installed (``test_nio_log_filter.py``).

Do NOT widen the patterns to bare "olm"/"session": that would swallow legitimate
lines like "Olm account loaded from store" that should stay visible for triage.
"""

import logging

# Lowercased substrings of the known repeating noise. Kept narrow on purpose.
_PATTERNS = (
    "no olm session",
    "missing olm session",
    "no megolm session",
    "missing megolm session",
    "no inbound session",
    "missing inbound session",
    # Two adjacent patterns observed on the 2026-07 relaunch smoke (the
    # original six were confirmed working live in the same run). Both fire
    # per-device/per-event against ~300 lurker devices in the room:
    #   - group-session establishment logs one line per device without an
    #     olm session (sessions are claimed on demand; expected, harmless)
    #   - historical-event replay logs one line per undecryptable event
    #     from unknown devices (§45 noted these as cosmetic at boot)
    # The undecryptable pattern is deliberately the FULL nio wording
    # (including "from a unknown device") so undecryptable events from
    # KNOWN devices — e.g. a live Jason message failing to decrypt —
    # stay visible for triage.
    "missing session for device",
    "undecryptable megolm event from a unknown device",
)


class NioSessionNoiseFilter(logging.Filter):
    """Drop records whose message contains a known session-noise pattern.

    Returns False (drop) only for those; everything else passes, so genuine
    failures ("Decryption failed: malformed payload", "Olm account loaded from
    store") remain visible.
    """

    def filter(self, record):
        try:
            msg = record.getMessage().lower()
        except Exception:
            return True
        return not any(p in msg for p in _PATTERNS)


# Module singleton so identity checks dedupe the filter across re-calls.
_FILTER = NioSessionNoiseFilter()


def _add_once(target) -> None:
    """Attach the singleton filter to a logger/handler if not already present."""
    try:
        if _FILTER not in target.filters:
            target.addFilter(_FILTER)
    except Exception:
        pass


def install_nio_log_filter() -> None:
    """Attach the noise filter everywhere nio crypto records can surface.

    Idempotent and timing-independent. Call at import and again after login
    (once nio's crypto loggers/handlers have been created).
    """
    # 1) Default sink when logging is unconfigured (the likely path here).
    if logging.lastResort is not None:
        _add_once(logging.lastResort)

    # 2) Root logger + its handlers. Handler-level filters see records
    #    propagated from any nio child logger — the key timing-independent catch.
    root = logging.getLogger()
    _add_once(root)
    for h in list(root.handlers):
        _add_once(h)

    # 3) Existing nio.* loggers and their own handlers (propagate=False / direct
    #    emission). Lazily-created ones are still covered by (1)/(2) at emit time;
    #    re-calling after login attaches here too for completeness.
    for name, lg in list(logging.Logger.manager.loggerDict.items()):
        if isinstance(lg, logging.Logger) and (name == "nio" or name.startswith("nio.")):
            _add_once(lg)
            for h in list(lg.handlers):
                _add_once(h)
