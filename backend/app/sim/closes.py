"""Valuation prices of the sessions the live world closes.

The closing price of a session is not the latest quote at the bell: the closing auction comes after it, and some
sources go on with the trades after hours. It is known when the prices have settled, twenty minutes after the close:
from sources whose quotes rest at it until the market trades again
(:meth:`app.marketdata.api.MarketData.closing_quotes`), and from the daily bar. Generated prices are settled at once.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

import numpy as np

from app.core.clock import day_start
from app.engine.costs import to_price
from app.marketdata.api import MarketData, TradingCalendar
from app.marketdata.types import CALENDAR_24X7, BarData, date_to_epoch, epoch_to_date
from app.sim.corporate import new_basis_from

__all__ = [
    "CLOSE_HISTORY",
    "SessionClose",
    "has_closed",
    "last_close",
    "quote_is_of_session",
    "session_of",
    "stored_close",
    "traded_until",
    "trades_on",
]

#: Bars to load before the first session in question: the last price of an instrument that did not trade on it.
CLOSE_HISTORY: Final = timedelta(days=14)
#: An instrument whose last bar is older than this and that has no later price has stopped trading.
_ENDED_AFTER: Final = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class SessionClose:
    """The price of an instrument at the end of a session. ``certain`` is false while the closing price is not known
    although there must be one; ``price`` is then the latest one that is, if any."""

    price: Decimal | None
    certain: bool
    #: From the daily bars, which carry a split from midnight of its ex-date on. Quotes are on the basis of the books.
    stored: bool = False
    #: The earliest time at which it may have been made: before the session when the instrument did not trade in it. A bar
    #: does not tell when the last trade of its session was. A coin trades until its day ends.
    made: datetime | None = None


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


def has_closed(calendar: TradingCalendar, day: date, now: datetime) -> bool:
    """Whether the session of ``day`` is over. That of a coin ends hours after the close of the exchanges."""
    session = calendar.session(day)
    return session is None or now >= session.close


def trades_on(calendar: TradingCalendar, at: datetime, now: datetime) -> bool:
    """Whether the latest price counts for the moment ``at`` within a session: while that session goes on. Afterwards the
    latest one may be from the trades after hours, and the closing price of :func:`session_of` counts."""
    session = calendar.session_at(at)
    return session is not None and now < session.close


def traded_until(market_data: MarketData, symbol: str, calendar: TradingCalendar) -> date | None:
    """The day of the latest known price of ``symbol``; ``None`` while its sources are silent."""
    if not market_data.answering(symbol):
        return None
    quote = market_data.cached_quote(symbol)
    return date.min if quote is None else quote.ts.astimezone(calendar.tz).date()


def last_close(bars: BarData, calendar: TradingCalendar) -> tuple[Decimal, datetime] | None:
    """The latest closing price in ``bars`` and when it was made."""
    price = None if bars.is_empty else to_price(float(bars.close[-1]))
    if price is None:
        return None
    day = epoch_to_date(int(bars.ts[-1]))
    session = calendar.session(day)
    return price, day_start(day) if session is None else session.close


def stored_close(bars: BarData, calendar: TradingCalendar, day: date, *, last_traded: date | None) -> SessionClose:
    """The close of ``day`` in ``bars``. A session without a trade keeps the price before it, and so does an
    instrument that has stopped trading. Bars that end long ago may only be out of date: ``last_traded``
    (:func:`traded_until`) tells the two apart."""
    index = int(np.searchsorted(bars.ts, date_to_epoch(day), side="right")) - 1
    price = None if index < 0 else to_price(float(bars.close[index]))
    if price is None:
        return SessionClose(None, certain=False, stored=True)
    traded = epoch_to_date(int(bars.ts[index]))
    is_last = index == len(bars) - 1
    ended = last_traded is not None and last_traded <= traded and day - traded > _ENDED_AFTER
    missing = is_last and traded < day and not ended and calendar.is_session(day)
    session = calendar.session(traded)
    made = None if session is None else session.close if calendar.name == CALENDAR_24X7 else session.open
    return SessionClose(price, certain=not missing, stored=True, made=made)
