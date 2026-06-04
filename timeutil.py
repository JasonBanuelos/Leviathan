"""
Time utilities for the cognitive pipeline — v2.3

Layer 1 of the message/work-timing effort (see MESSAGE_TIMING_SPEC.md §4).
Every caller that needs to surface time to the reasoning layer goes through
these helpers so formatting stays consistent and tunable in one place.

Ground truth: SQLite ``CURRENT_TIMESTAMP`` is UTC and naive (no tzinfo, no
fractional seconds, e.g. ``'2026-05-30 14:23:00'``). So all parsing here
assumes naive timestamps are UTC, and conversion math is clean.

This module has no project dependencies on purpose — it sits below db.py in
the layering and is safe to import from anywhere.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# The default Jason timezone. db.get_jason_timezone() is the live source of
# truth; this constant is only the fallback when no valid zone is available.
DEFAULT_TIMEZONE = "America/Los_Angeles"


def resolve_timezone(tz=None) -> ZoneInfo:
    """Coerce ``tz`` into a ZoneInfo, falling back to DEFAULT_TIMEZONE.

    ``tz`` may be a ZoneInfo, an IANA name string (``'Asia/Tokyo'``), or
    None/empty. Anything that does not resolve to a real IANA zone — including
    junk like ``'PST'`` or ``'California'`` — falls back to the default rather
    than raising, so render paths can never crash on a bad stored value.
    """
    if isinstance(tz, ZoneInfo):
        return tz
    if tz:
        try:
            return ZoneInfo(str(tz))
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    return ZoneInfo(DEFAULT_TIMEZONE)


def now_utc() -> datetime:
    """Return the current time as an aware UTC datetime."""
    return datetime.now(timezone.utc)


def _parse_ts(ts) -> datetime:
    """Parse a timestamp into an aware UTC datetime.

    Accepts an aware datetime (returned in UTC), a naive datetime (assumed
    UTC), or a SQLite-style string (``'2026-05-30 14:23:00'``, optionally with
    a trailing ``Z`` or fractional seconds). Naive values are treated as UTC
    because that is what ``CURRENT_TIMESTAMP`` produces.
    """
    if isinstance(ts, datetime):
        dt = ts
    else:
        s = str(ts).strip()
        if s.endswith("Z"):
            s = s[:-1]
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_local(ts, tz=None) -> datetime:
    """Convert a UTC timestamp to an aware datetime in ``tz``.

    ``ts`` is anything ``_parse_ts`` accepts; ``tz`` is an IANA name, a
    ZoneInfo, or None (default zone). Used to anchor absolute labels in
    Jason's *current* timezone (historical messages are rendered in the
    current zone by design — see spec §3).
    """
    return _parse_ts(ts).astimezone(resolve_timezone(tz))


def age(ts, now=None) -> timedelta:
    """Return how long ago ``ts`` was, as a timedelta (now - ts).

    ``now`` defaults to :func:`now_utc`. Negative results (clock skew, a
    timestamp slightly in the future) are possible; :func:`humanize_age`
    clamps them to "just now".
    """
    reference = _parse_ts(now) if now is not None else now_utc()
    return reference - _parse_ts(ts)


def format_clock(dt: datetime) -> str:
    """Render the local clock as e.g. ``'9:15pm'`` / ``'12:03am'``.

    %I is zero-padded 01-12, so there is at most one leading zero to strip
    (the format never emits ``'00'``), making lstrip('0') safe here. Public so
    render paths (the manifest "now" header, message stamps) share one clock
    format with :func:`humanize_age` — Layer 1's single-home-for-formatting
    rule (spec §4).
    """
    return dt.strftime("%I:%M%p").lstrip("0").lower()


def humanize_age(delta: timedelta, when_local=None) -> str:
    """Render a relative age: ``'just now'`` / ``'4m ago'`` / ``'2h ago'`` /
    ``'yesterday 9:15pm'`` / ``'3d ago'``.

    ``delta`` is a timedelta (typically from :func:`age`). The day-anchored
    form (``'yesterday 9:15pm'``) needs a clock reading, which a bare delta
    cannot provide — pass the event's local datetime as ``when_local`` (e.g.
    from :func:`to_local`) to unlock it; otherwise the one-day case renders as
    ``'1d ago'``.
    """
    seconds = delta.total_seconds()
    if seconds < 45:
        return "just now"

    minutes = seconds / 60.0
    if minutes < 60:
        return "{}m ago".format(int(minutes))

    hours = minutes / 60.0
    if hours < 24:
        return "{}h ago".format(int(hours))

    days = int(seconds // 86400)
    if days == 1:
        if when_local is not None:
            return "yesterday {}".format(format_clock(when_local))
        return "1d ago"
    return "{}d ago".format(days)


def in_quiet_hours(local_dt: datetime, start_hour: int = 20, end_hour: int = 9) -> bool:
    """True if ``local_dt`` (an aware local datetime) falls inside the quiet
    window ``[start_hour, end_hour)``.

    Handles the across-midnight wrap: with the default 20→9, quiet means
    ``hour >= 20`` OR ``hour < 9``. A non-wrapping window (``start < end``) is
    the simple in-range check. Used by Locutus's send door (LOCUTUS_SPEC §4.3).
    """
    h = local_dt.hour
    if start_hour == end_hour:
        return False  # zero-width window: never quiet
    if start_hour < end_hour:
        return start_hour <= h < end_hour
    return h >= start_hour or h < end_hour


def next_local_hour(now, tz, hour: int) -> datetime:
    """Return the next occurrence of ``hour:00`` in ``tz``, as an aware UTC
    datetime.

    If the target hour today has already passed (or is exactly now), roll to
    tomorrow. Used to compute auto-expiring availability windows (e.g. "going
    to bed" → suppress until next 9am local). ``now`` is anything
    :func:`_parse_ts` accepts; defaults to :func:`now_utc`.
    """
    reference = _parse_ts(now) if now is not None else now_utc()
    local = reference.astimezone(resolve_timezone(tz))
    target = local.replace(hour=int(hour), minute=0, second=0, microsecond=0)
    if target <= local:
        target = target + timedelta(days=1)
    return target.astimezone(timezone.utc)


def humanize_duration(value) -> str:
    """Render a non-directional span: ``'45s'`` / ``'23m'`` / ``'1h 45m'`` /
    ``'2d 3h'``.

    Unlike :func:`humanize_age`, this carries no "ago"/"from now" direction —
    it is for elapsed/remaining spans (cycle elapsed, walltime remaining, task
    age). ``value`` is a timedelta or a number of seconds; negatives clamp to
    ``'0s'``.
    """
    seconds = value.total_seconds() if isinstance(value, timedelta) else value
    seconds = int(max(0, seconds))
    if seconds < 60:
        return "{}s".format(seconds)
    minutes = seconds // 60
    if minutes < 60:
        return "{}m".format(minutes)
    hours, rem_min = divmod(minutes, 60)
    if hours < 24:
        return "{}h {}m".format(hours, rem_min) if rem_min else "{}h".format(hours)
    days, rem_hr = divmod(hours, 24)
    return "{}d {}h".format(days, rem_hr) if rem_hr else "{}d".format(days)
