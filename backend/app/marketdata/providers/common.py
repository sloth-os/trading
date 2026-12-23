"""Parsing and validation shared by the source adapters.

Vendors deliver numbers as display text (``"$1,234.50"``, ``"-0.85%"``, ``"--"``), timestamps in several
encodings and free text that must be treated as untrusted. Everything here is pure: adapters parse with
these helpers and hand over only values that passed validation.
"""

from __future__ import annotations

import html
import math
import re
import unicodedata
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Final
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from app.marketdata.calendar import get_calendar
from app.marketdata.types import CALENDAR_XNYS, TIMEFRAME_DAILY, BarData, QuoteData

NEW_YORK: Final = ZoneInfo("America/New_York")

#: Clock skew accepted before a timestamp counts as lying in the future.
FUTURE_TOLERANCE: Final = timedelta(minutes=2)

#: The prices of a session have settled this long after its close: a closing auction can end minutes after the bell,
#: and what delayed sources show of it comes a quarter of an hour later.
SETTLED_AFTER: Final = timedelta(minutes=20)

#: Decimals kept for prices: vendor series carry float noise such as ``23.713716599999998``.
PRICE_DECIMALS: Final = 6

#: Relative slack for the high / low envelope before a bar counts as inconsistent rather than rounded.
_ENVELOPE_SLACK: Final = 1e-3

_MISSING_MARKERS: Final = frozenset({"", "-", "--", "---", "n/a", "na", "nan", "null", "none", "unch", "unch."})
_NUMBER_RE: Final = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_MINUS_SIGNS: Final = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2014": "-"})

#: A parsed bar before validation: ``(epoch seconds, open, high, low, close, volume)``.
type RawBar = tuple[int, float | None, float | None, float | None, float | None, float | None]


# ---------------------------------------------------------------------------------------------- numbers


def parse_decimal(value: object) -> Decimal | None:
    """The number in a vendor string, or ``None`` when there is none.

    Accepts currency signs, thousands separators, a leading sign before or after the currency sign
    (``-$321,000``, ``$-5``), a trailing percent sign (the number is returned as written, not divided
    by 100), accounting negatives (``(1,234.5)``) and plain ``int`` / ``float`` / ``Decimal`` values.
    Placeholders such as ``--`` or ``N/A``, non-finite values, booleans and anything else yield ``None``.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value)) if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    text = value.strip().translate(_MINUS_SIGNS)
    if text.lower() in _MISSING_MARKERS or len(text) > 64:
        return None
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1].strip()
    text = text.removesuffix("%").strip()
    sign = ""
    if text[:1] in "+-":
        sign, text = text[0], text[1:].lstrip()
    text = text.lstrip("$€£¥").lstrip()
    if sign and text[:1] in "+-":
        return None
    text = (sign + text).replace(",", "").replace(" ", "")
    if not _NUMBER_RE.fullmatch(text):
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    return -number if negative else number


def parse_float(value: object) -> float | None:
    """:func:`parse_decimal` as a finite ``float``."""
    number = parse_decimal(value)
    if number is None:
        return None
    result = float(number)
    return result if math.isfinite(result) else None


def parse_positive(value: object) -> float | None:
    """A strictly positive price, or ``None`` (vendors write a missing price as ``0`` or as text)."""
    number = parse_float(value)
    return number if number is not None and number > 0 else None


def snap_ratio(ratio: float, *, precision: float = 0.0) -> float:
    """The simple split ratio next to a measured one (``6.98`` is 7, ``0.1251`` is 1/8, ``1.499`` is 3/2,
    ``1.0498`` is 21/20) or, when there is none within 0.5 %, the measured value with four decimals: the
    factor of a spin-off.

    ``precision`` is the relative error the measurement may have. A whole number within it wins over a
    fraction that happens to be closer (``50.25`` measured from prices near one dollar is 50)."""
    size = ratio if ratio >= 1 else 1 / ratio
    candidates = [Fraction(size).limit_denominator(4)]
    if 1 < size < 1.3:  # stock dividends: one new share for every n held
        held = round(1 / (size - 1))
        candidates.append(Fraction(held + 1, held))
    best = float(min(candidates, key=lambda candidate: abs(float(candidate) - size)))
    if round(size) >= 2 and abs(round(size) / size - 1) <= precision:
        best = float(round(size))
    if abs(best / size - 1) > max(0.005, precision):
        return round(ratio, 4)
    return best if ratio >= 1 else 1 / best


# ------------------------------------------------------------------------------------------- timestamps


def epoch_to_utc(seconds: object) -> datetime | None:
    """A Unix timestamp in seconds as an aware UTC instant."""
    number = parse_float(seconds)
    if number is None or not -62_000_000_000 < number < 253_000_000_000:
        return None
    return datetime.fromtimestamp(number, tz=UTC)


def epoch_ms_to_utc(milliseconds: object) -> datetime | None:
    """A Unix timestamp in milliseconds as an aware UTC instant."""
    number = parse_float(milliseconds)
    return None if number is None else epoch_to_utc(number / 1000)


def wall_clock_ms_to_utc(milliseconds: object, zone: ZoneInfo = NEW_YORK) -> datetime | None:
    """Decodes a local wall-clock time that a vendor encoded *as if it were UTC*.

    The Nasdaq intraday chart does this: ``1796850000000`` reads ``2026-12-09T21:00:00Z`` but means
    9:00 PM in New York.
    """
    pretended = epoch_ms_to_utc(milliseconds)
    if pretended is None:
        return None
    return pretended.replace(tzinfo=zone).astimezone(UTC)


_US_DATE_RE: Final = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


def parse_us_date(value: object) -> date | None:
    """``M/D/YYYY`` with or without zero padding."""
    if not isinstance(value, str):
        return None
    match = _US_DATE_RE.fullmatch(value.strip())
    if not match:
        return None
    try:
        return date(int(match[3]), int(match[1]), int(match[2]))
    except ValueError:
        return None


_ISO_FRACTION_RE: Final = re.compile(r"(\.\d{6})\d+")


def parse_iso_instant(value: object, *, naive_zone: ZoneInfo | None = None) -> datetime | None:
    """An ISO-8601 timestamp as a UTC instant.

    Fractions finer than microseconds are truncated. A value without an offset is read in
    ``naive_zone``; without one it is rejected.
    """
    if not isinstance(value, str) or not 10 <= len(value.strip()) <= 40:
        return None
    try:
        parsed = datetime.fromisoformat(_ISO_FRACTION_RE.sub(r"\1", value.strip()))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        if naive_zone is None:
            return None
        parsed = parsed.replace(tzinfo=naive_zone)
    return parsed.astimezone(UTC)


_MONTHS: Final = {
    name: number
    for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1
    )
}
_DISPLAY_RE: Final = re.compile(
    r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),\s*(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp])\.?[Mm]\.?)?"
)


def parse_display_timestamp(
    value: object, *, zone: ZoneInfo = NEW_YORK, date_only: time = time(16, 0)
) -> datetime | None:
    """Display text such as ``"Dec 10, 2026 9:31 AM ET"`` as a UTC instant.

    The text may carry a prefix (``"Closed at …"``). When it holds only a date, ``date_only`` (the
    regular close by default) is taken as the local time.
    """
    found = display_parts(value)
    if found is None:
        return None
    day, clock = found
    return datetime.combine(day, clock or date_only, tzinfo=zone).astimezone(UTC)


def display_parts(value: object) -> tuple[date, time | None] | None:
    """Date and, when present, local time of display text such as ``"Dec 10, 2026 9:31 AM ET"``."""
    if not isinstance(value, str) or len(value) > 80:
        return None
    match = _DISPLAY_RE.search(value)
    if not match:
        return None
    month = _MONTHS.get(match[1].lower())
    if month is None:
        return None
    try:
        day = date(int(match[3]), month, int(match[2]))
        if match[4] is None:
            return day, None
        hour = int(match[4])
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match[7].lower() == "p" else 0)
        return day, time(hour, int(match[5]), int(match[6] or 0))
    except ValueError:
        return None


def last_final_session(now: datetime) -> tuple[date, datetime]:
    """The last session of the New York exchanges whose daily bar is final, and since when it is."""
    calendar = get_calendar(CALENDAR_XNYS)
    last = calendar.last_completed_session(now - SETTLED_AFTER)
    session = None if last is None else calendar.session(last)
    if session is None:
        raise ValueError(f"no session before {now}")
    return session.day, session.close + SETTLED_AFTER


# ------------------------------------------------------------------------------------------- validation


def build_bars(
    symbol: str,
    rows: Iterable[RawBar],
    *,
    now: datetime,
    timeframe: str = TIMEFRAME_DAILY,
    source: str = "",
    start: date | None = None,
    end: date | None = None,
) -> BarData:
    """Validated bars from parsed rows.

    A row is dropped when its close is missing or not positive, when its key lies in the future, when
    its date is outside ``[start, end]`` or when high and low contradict each other or the open and
    close by more than rounding. A missing or zero open, high or low is replaced by the close (early
    history carries such zeros); a missing or negative volume becomes ``0``. Prices are rounded to
    :data:`PRICE_DECIMALS`. The result is ascending and free of duplicate keys.
    """
    latest = int((now + FUTURE_TOLERANCE).timestamp())
    accepted: list[tuple[int, float, float, float, float, float]] = []
    for ts, raw_open, raw_high, raw_low, raw_close, volume in rows:
        close = _price(raw_close)
        if ts > latest or close is None:
            continue
        if start is not None or end is not None:
            day = datetime.fromtimestamp(ts, tz=UTC).date()
            if (start is not None and day < start) or (end is not None and day > end):
                continue
        open_ = _price(raw_open) or close
        top, bottom = max(open_, close), min(open_, close)
        high = _price(raw_high) or top
        low = _price(raw_low) or bottom
        if high < low or high < top * (1 - _ENVELOPE_SLACK) or low > bottom * (1 + _ENVELOPE_SLACK):
            continue
        accepted.append(
            (
                int(ts),
                round(open_, PRICE_DECIMALS),
                round(max(high, top), PRICE_DECIMALS),
                round(min(low, bottom), PRICE_DECIMALS),
                round(close, PRICE_DECIMALS),
                volume if volume is not None and math.isfinite(volume) and volume >= 0 else 0.0,
            )
        )
    return BarData.from_rows(symbol, accepted, timeframe=timeframe, source=source)


def build_quote(
    *,
    symbol: str,
    price: float | None,
    ts: datetime | None,
    now: datetime,
    source: str,
    delayed: bool,
    bid: float | None = None,
    ask: float | None = None,
    open: float | None = None,
    high: float | None = None,
    low: float | None = None,
    prev_close: float | None = None,
    volume: float | None = None,
    market_state: str = "",
) -> QuoteData | None:
    """A validated quote, or ``None`` when the price is unusable or its time lies in the future.

    Optional fields that fail validation are dropped rather than repaired: non-positive prices, a
    crossed bid / ask, a day range that does not contain itself, a negative volume.
    """
    last = _price(price)
    if last is None or ts is None or ts.tzinfo is None or ts > now + FUTURE_TOLERANCE:
        return None
    bid, ask = _price(bid), _price(ask)
    if bid is not None and ask is not None and bid > ask:
        bid = ask = None
    high, low = _price(high), _price(low)
    if high is not None and low is not None and high < low:
        high = low = None
    return QuoteData(
        symbol=symbol,
        ts=min(ts.astimezone(UTC), now),
        observed_at=now,
        price=last,
        bid=bid,
        ask=ask,
        open=_price(open),
        high=high,
        low=low,
        prev_close=_price(prev_close),
        volume=volume if volume is not None and math.isfinite(volume) and volume >= 0 else None,
        market_state=market_state,
        source=source,
        delayed=delayed,
    )


def _price(value: float | None) -> float | None:
    """``value`` when it is a finite, strictly positive number."""
    return value if value is not None and math.isfinite(value) and value > 0 else None


# ------------------------------------------------------------------------------------------------- text

_TAG_RE: Final = re.compile(r"<[^<>]{0,2000}>")
_SPACE_RE: Final = re.compile(r"\s+")


def clean_text(value: object, *, limit: int = 500) -> str:
    """Plain text from an untrusted headline or description.

    Markup tags and character references are resolved to text, control and invisible formatting
    characters (zero-width characters, bidirectional overrides) are removed, whitespace is collapsed
    and the result is cut to ``limit`` characters. The text stays untrusted: this only makes it safe to
    store and display as plain text.
    """
    if not isinstance(value, str) or not value:
        return ""
    text = html.unescape(_TAG_RE.sub(" ", value[: limit * 20]))
    text = _TAG_RE.sub(" ", text)
    kept = []
    for char in text:
        category = unicodedata.category(char)
        if category in ("Cc", "Zl", "Zp"):
            kept.append(" ")
        elif category not in ("Cf", "Cs", "Co", "Cn"):
            kept.append(char)
    text = _SPACE_RE.sub(" ", "".join(kept)).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def is_latin_text(text: str) -> bool:
    """False when ``text`` holds letters of another script, as the local names of an Asian source do."""
    return all(ord(char) < 0x250 or not char.isalpha() for char in text)


def clean_url(value: object, *, base: str = "", allowed_hosts: Iterable[str] | None = None) -> str:
    """An absolute ``https`` / ``http`` URL, or ``""``.

    A relative reference is resolved against ``base``. With ``allowed_hosts`` the host must be one of
    them or a subdomain of one.
    """
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        return ""
    candidate = value.strip()
    if any(unicodedata.category(char) in ("Cc", "Cf", "Zs", "Zl", "Zp") for char in candidate):
        return ""
    absolute = urljoin(base, candidate) if base else candidate
    try:
        parts = urlsplit(absolute)
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    if parts.scheme not in ("https", "http") or not host or parts.username or parts.password:
        return ""
    if allowed_hosts is not None and not any(host == name or host.endswith("." + name) for name in allowed_hosts):
        return ""
    return absolute
