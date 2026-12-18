"""Adapter for the US Treasury's daily bill rates (``home.treasury.gov``, public domain, keyless).

The only capability is :meth:`TreasuryProvider.rates`: the 13-week (3-month) bill's coupon-equivalent
yield, the platform's short-term risk-free rate. The CSV is parsed by header name because the column
set changed over the years; dates are ``MM/DD/YYYY``, newest first, values in percent.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from datetime import date, datetime
from typing import ClassVar, Final

from app.core.clock import utcnow
from app.core.config import Settings
from app.marketdata.providers.base import (
    PRIORITY_BACKFILL,
    BaseProvider,
    Capability,
    Fetcher,
    NoDataError,
    SchemaChangedError,
)
from app.marketdata.providers.common import parse_float, parse_us_date
from app.marketdata.types import InstrumentRef

NAME: Final = "treasury"
GROUP: Final = "home.treasury.gov"
_BASE: Final = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv"
_TYPE: Final = "daily_treasury_bill_rates"
_DATE_COLUMN: Final = "date"
_RATE_COLUMN: Final = "13 weeks coupon equivalent"
#: Ranges that touch more calendar years than this are served from the complete history file.
_MAX_YEAR_FILES: Final = 2
#: Plausible bounds for a bill yield in percent; anything else is a corrupt cell.
_MIN_PERCENT: Final = -5.0
_MAX_PERCENT: Final = 50.0


def create(settings: Settings, fetcher: Fetcher) -> TreasuryProvider | None:
    """The adapter; it needs no configuration."""
    return TreasuryProvider(fetcher)


def rates_url(year: int | None) -> str:
    """The CSV of one calendar year, or of the complete history when ``year`` is ``None``."""
    period = "all" if year is None else str(year)
    return f"{_BASE}/{period}/all?type={_TYPE}&field_tdr_date_value={period}&page&_format=csv"


def parse_bill_rates(text: str) -> list[tuple[date, float]]:
    """``(date, annualized rate as a fraction)`` rows of the 13-week bill, oldest first.

    Rows with an unreadable date or an empty, unreadable or implausible rate are skipped (the tenor
    did not exist on every date). Raises :class:`SchemaChangedError` when the header lacks the date or
    the 13-week column, or when no row at all is readable.
    """
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    header = next(reader, None)
    if header is None:
        raise NoDataError("bill rates: empty file", provider=NAME)
    names = [" ".join(name.split()).lower() for name in header]
    if _DATE_COLUMN not in names or _RATE_COLUMN not in names:
        raise SchemaChangedError("bill rates: the date or 13-week column is missing", provider=NAME)
    date_at, rate_at = names.index(_DATE_COLUMN), names.index(_RATE_COLUMN)
    observations: dict[date, float] = {}
    lines = 0
    for row in reader:
        if not any(cell.strip() for cell in row):
            continue
        lines += 1
        if len(row) <= max(date_at, rate_at):
            continue
        day = parse_us_date(row[date_at])
        percent = parse_float(row[rate_at])
        if day is None or percent is None or not _MIN_PERCENT <= percent <= _MAX_PERCENT:
            continue
        observations[day] = round(percent / 100, 6)
    if lines and not observations:
        raise SchemaChangedError("bill rates: no readable row", provider=NAME)
    return sorted(observations.items())


class TreasuryProvider(BaseProvider):
    """Short-term risk-free rate from the daily Treasury bill rates."""

    name: ClassVar[str] = NAME
    capabilities: ClassVar[frozenset[Capability]] = frozenset({Capability.RATES})
    asset_classes: ClassVar[frozenset[str]] = frozenset()
    host_groups: ClassVar[tuple[str, ...]] = (GROUP,)
    requires_key: ClassVar[bool] = False
    delayed: ClassVar[bool] = True

    def __init__(self, fetcher: Fetcher, *, clock: Callable[[], datetime] = utcnow) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def provider_symbol(self, instrument: InstrumentRef) -> str | None:
        return None

    async def rates(self, start: date, end: date) -> list[tuple[date, float]]:
        """Observations of the 13-week bill's coupon-equivalent yield in ``[start, end]``, oldest
        first, as fractions (``0.0437`` for 4.37 %). Rates are published on business days in the late
        afternoon New York time. One request per calendar year for short ranges, otherwise one request
        for the complete history. A range without publications (a weekend, today before the
        release) yields an empty list."""
        end = min(end, self._clock().date())
        if end < start:
            return []
        years: list[int | None] = list(range(start.year, end.year + 1))
        if len(years) > _MAX_YEAR_FILES:
            years = [None]
        observations: list[tuple[date, float]] = []
        for year in years:
            text = await self._fetcher.get_text(
                rates_url(year), group=GROUP, headers={"Accept": "text/csv, */*"}, priority=PRIORITY_BACKFILL
            )
            observations.extend(parse_bill_rates(text))
        return [(day, rate) for day, rate in observations if start <= day <= end]
