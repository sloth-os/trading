"""Wall-clock helpers. All timestamps in the system are timezone-aware UTC."""

from __future__ import annotations

from datetime import UTC, date, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC datetime (naive values are taken to be UTC). A moment that UTC has no date for,
    at either end of the calendar, is a ``ValueError``."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    try:
        return value.astimezone(UTC)
    except OverflowError:
        raise ValueError("the time is outside the calendar") from None


def day_start(day: date) -> datetime:
    """Midnight UTC of ``day`` — the key under which daily bars are stored."""
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def iso_z(value: datetime) -> str:
    """ISO 8601 with a ``Z`` suffix, as used by the API."""
    return ensure_utc(value).isoformat().replace("+00:00", "Z")
