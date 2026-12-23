"""A generated market of its own seed, for a world whose future nobody may compute.

The generated market of the installation follows from a configured seed, so whoever has a world of their own can
look at its later sessions. A world with its own secret seed is served by :class:`PrivateMarket` instead: prices,
volumes and dividends are computed from that seed on every request and are never written to the bar cache, which
is shared by symbol. The seed is part of no result, message or representation.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Final, Protocol

from app.core.errors import NotFound
from app.marketdata import synthetic
from app.marketdata.api import MarketData
from app.marketdata.types import TIMEFRAME_DAILY, ActionData, BarData

__all__ = ["EARLIEST_SECRET_SESSION", "PriceSource", "PrivateMarket", "new_market_seed"]

#: Every generated instrument closes at a published price on this date, whatever the seed. A market whose
#: present lies before it would tell everybody where prices are heading.
EARLIEST_SECRET_SESSION: Final = synthetic.REF_DATE
_SEED_BYTES: Final = 16
#: History served when a request names no start.
_DEFAULT_HISTORY: Final = timedelta(days=20 * 366)
_CALENDAR_DAYS_PER_BAR: Final = 1.6
_HISTORY_SLACK_DAYS: Final = 14
#: A quote and a valuation price need the last one or two bars. All members of a competition ask for the same ones
#: after every session, so these are kept. They follow from the key alone and never become outdated.
_TAIL_BARS: Final = 2
_MAX_TAILS: Final = 4096
_tails: Final[dict[tuple[str, str, date, int], BarData]] = {}


def new_market_seed() -> str:
    """A random seed of 128 bits: the prices one has seen do not allow finding it by trying."""
    return secrets.token_hex(_SEED_BYTES)


class PriceSource(Protocol):
    """The part of :class:`~app.marketdata.api.MarketData` that depends on the seed of a generated market."""

    async def bars(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = "1d",
        limit: int | None = None,
        allow_fetch: bool = True,
    ) -> BarData: ...

    async def bars_many(
        self,
        symbols: Sequence[str],
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = "1d",
        allow_fetch: bool = True,
    ) -> dict[str, BarData]: ...

    async def avg_daily_volume(self, symbol: str, *, end: date | None = None, window: int = 20) -> float | None: ...

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]: ...


class PrivateMarket:
    """The generated instruments under a seed of their own.

    ``end`` is required: these are pure functions of the date and do not know the clock of the world.
    """

    def __init__(self, reference: MarketData, seed: str) -> None:
        #: Names and calendars of the instruments, which do not depend on the seed.
        self._reference = reference
        self._seed = seed

    def _generate(self, symbol: str, start: date | None, end: date, timeframe: str, limit: int | None) -> BarData:
        if timeframe != TIMEFRAME_DAILY:
            bars = synthetic.minute_bars(self._seed, symbol, end, timeframe=timeframe)
            return bars if limit is None else bars.tail(limit)
        if start is None:
            days = _DEFAULT_HISTORY.days if limit is None else int(limit * _CALENDAR_DAYS_PER_BAR) + _HISTORY_SLACK_DAYS
            start = end - timedelta(days=days)
        bars = synthetic.daily_bars(self._seed, symbol, start, end)
        return bars if limit is None else bars.tail(limit)

    async def bars(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = TIMEFRAME_DAILY,
        limit: int | None = None,
        allow_fetch: bool = True,
    ) -> BarData:
        """Bars up to and including ``end`` (intraday: of the session of ``end``)."""
        instrument = await self._reference.resolve(symbol)
        if end is None:
            raise ValueError("a private market needs the date it is read at")
        if start is not None or timeframe != TIMEFRAME_DAILY or limit is None or limit > _TAIL_BARS:
            return await asyncio.to_thread(self._generate, instrument.symbol, start, end, timeframe, limit)
        key = (self._seed, instrument.symbol, end, limit)
        if (kept := _tails.get(key)) is None:
            kept = await asyncio.to_thread(self._generate, instrument.symbol, None, end, timeframe, limit)
            if len(_tails) >= _MAX_TAILS:
                _tails.clear()
            _tails[key] = kept
        return kept

    async def bars_many(
        self,
        symbols: Sequence[str],
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = TIMEFRAME_DAILY,
        allow_fetch: bool = True,
    ) -> dict[str, BarData]:
        found: dict[str, BarData] = {}
        for symbol in dict.fromkeys(symbols):
            try:
                bars = await self.bars(symbol, start=start, end=end, timeframe=timeframe)
            except NotFound:
                continue
            found[bars.symbol] = bars
        return found

    async def avg_daily_volume(self, symbol: str, *, end: date | None = None, window: int = 20) -> float | None:
        bars = await self.bars(symbol, end=end, limit=window)
        return None if bars.is_empty else float(bars.volume.mean())

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]:
        """Dividends up to and including ``end``; generated instruments do not split."""
        instrument = await self._reference.resolve(symbol)
        if end is None:
            raise ValueError("a private market needs the date it is read at")
        if "dividend" not in kinds:
            return []
        return await asyncio.to_thread(
            synthetic.dividends, self._seed, instrument.symbol, start or synthetic.FIRST_DATE, end
        )
