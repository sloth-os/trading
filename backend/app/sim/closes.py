"""Valuation prices of the sessions the live world closes.

Right after a close the latest quote is the price of that session. Once the market of an instrument has traded
again, only the stored daily bar of the session still tells its closing price.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

import numpy as np

from app.engine.costs import to_price
from app.marketdata.api import MarketData, TradingCalendar
from app.marketdata.types import BarData, date_to_epoch, epoch_to_date
from app.sim.corporate import new_basis_from

__all__ = ["CLOSE_HISTORY", "SessionClose", "quote_is_of_session", "session_of", "stored_close", "traded_until"]

#: Bars to load before the first session in question: the last price of an instrument that did not trade on it.
CLOSE_HISTORY: Final = timedelta(days=14)
#: An instrument whose last bar is older than this and that has no later price has stopped trading.
_ENDED_AFTER: Final = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class SessionClose:
    """The price of an instrument at the end of a session. ``certain`` is false while the bar of that session is
    missing although it should exist; ``price`` is then the one before it, if any."""

    price: Decimal | None
    certain: bool


def session_of(calendar: TradingCalendar, at: datetime) -> date:
    """The session in progress at ``at``, else the last one before it."""
    current = calendar.session_at(at)
    if current is not None:
        return current.day
    last = calendar.last_completed_session(at)
    if last is None:
        raise RuntimeError(f"calendar {calendar.name} has no session before {at}")
    return last


def quote_is_of_session(calendar: TradingCalendar, day: date, now: datetime) -> bool:
    """Whether the instrument's market has not traded again since its session of ``day``, pre-market included."""
    return now < new_basis_from(calendar, calendar.next_session(day))


def traded_until(market_data: MarketData, symbol: str, calendar: TradingCalendar) -> date | None:
    """The day of the latest known price of ``symbol``; ``None`` while its sources are silent."""
    if not market_data.answering(symbol):
        return None
    quote = market_data.cached_quote(symbol)
    return date.min if quote is None else quote.ts.astimezone(calendar.tz).date()


def stored_close(bars: BarData, calendar: TradingCalendar, day: date, *, last_traded: date | None) -> SessionClose:
    """The close of ``day`` in ``bars``. A session without a trade keeps the price before it, and so does an
    instrument that has stopped trading. Bars that end long ago may only be out of date: ``last_traded``
    (:func:`traded_until`) tells the two apart."""
    index = int(np.searchsorted(bars.ts, date_to_epoch(day), side="right")) - 1
    price = None if index < 0 else to_price(float(bars.close[index]))
    if price is None:
        return SessionClose(None, certain=False)
    traded = epoch_to_date(int(bars.ts[index]))
    is_last = index == len(bars) - 1
    ended = last_traded is not None and last_traded <= traded and day - traded > _ENDED_AFTER
    missing = is_last and traded < day and not ended and calendar.is_session(day)
    return SessionClose(price, certain=not missing)
