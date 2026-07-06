"""Tests for nio_log_filter — the Olm/Megolm session log-noise suppressor.

Crucially exercises the case the prior fix (briefing §36) got wrong: a nio crypto
child logger created *after* the filter is installed (as happens on lazy
login-time creation) must still be suppressed. No matrix-nio needed.
Run: python3 test_nio_log_filter.py
"""
import io
import logging

import nio_log_filter
from nio_log_filter import install_nio_log_filter, NioSessionNoiseFilter, _FILTER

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


def _make_record(name, msg):
    return logging.LogRecord(name, logging.WARNING, __file__, 1, msg, None, None)


def test_filter_logic():
    print("filter logic:")
    f = NioSessionNoiseFilter()
    check("drops 'Missing Olm session ...'", f.filter(_make_record("nio.crypto", "Missing Olm session for device ABC")) is False)
    check("drops 'No Megolm session'", f.filter(_make_record("nio.crypto", "No Megolm session")) is False)
    check("keeps 'Olm account loaded from store'", f.filter(_make_record("nio", "Olm account loaded from store")) is True)
    check("keeps 'Decryption failed: malformed payload'", f.filter(_make_record("nio", "Decryption failed: malformed payload")) is True)
    # 2026-07 relaunch-smoke patterns:
    check("drops 'Missing session for device ...'", f.filter(_make_record("nio.crypto", "Missing session for device CebMqftHHF")) is False)
    check("drops undecryptable-from-UNKNOWN-device", f.filter(_make_record("nio.crypto", "Received a undecryptable Megolm event from a unknown device HHF...")) is False)
    # The narrow-wording guarantee: undecryptable events NOT attributed to
    # an unknown device (e.g. a live message from a known device failing
    # to decrypt) must stay visible for triage.
    check("keeps undecryptable from KNOWN device", f.filter(_make_record("nio.crypto", "Received a undecryptable Megolm event from device CebMqftHHF")) is True)
    check("keeps generic undecryptable wording", f.filter(_make_record("nio.crypto", "Received an undecryptable event")) is True)


def test_lazy_child_logger_suppressed():
    """The regression: install the filter, THEN create the child logger
    (as nio does at login), and confirm its noise is still dropped."""
    print("lazy child logger (the prior-fix regression):")
    root = logging.getLogger()
    saved_level = root.level
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setLevel(logging.WARNING)
    root.addHandler(handler)
    root.setLevel(logging.WARNING)
    try:
        # Install AFTER the handler exists; child logger created AFTER install.
        install_nio_log_filter()
        child = logging.getLogger("nio.crypto.sessions_created_late")
        child.warning("Missing Olm session for device XYZ")
        child.warning("Olm account loaded from store")
        out = buf.getvalue()
        check("noise suppressed from handler output", "Missing Olm session" not in out)
        check("legit line preserved", "Olm account loaded from store" in out)
    finally:
        root.removeHandler(handler)
        try:
            handler.removeFilter(_FILTER)
        except Exception:
            pass
        root.removeFilter(_FILTER)
        root.setLevel(saved_level)


def test_lastresort_and_idempotency():
    print("lastResort coverage + idempotency:")
    install_nio_log_filter()
    if logging.lastResort is not None:
        check("filter attached to lastResort", _FILTER in logging.lastResort.filters)
    # Calling again must not double-attach (singleton dedup by identity).
    root = logging.getLogger()
    install_nio_log_filter()
    install_nio_log_filter()
    check("root filter not duplicated", root.filters.count(_FILTER) <= 1)


if __name__ == "__main__":
    test_filter_logic()
    test_lazy_child_logger_suppressed()
    test_lastresort_and_idempotency()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
