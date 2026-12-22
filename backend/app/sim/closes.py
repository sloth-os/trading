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
from app.marketdata.api import TradingCalendar
from app.marketdata.types import BarData, date_to_epoch, epoch_to_date
from app.sim.corporate import new_basis_from

__all__ = ["CLOSE_HISTORY", "SessionClose", "quote_is_of_session", "stored_close"]

#: Bars to load before the first session in question: the last price of an instrument that did not trade on it.
CLOSE_HISTORY: Final = timedelta(days=14)
#: An instrument whose last bar is older than this has stopped trading and keeps its last price.
_ENDED_AFTER: Final = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class SessionClose:
    """The price of an instrument at the end of a session. ``certain`` is false while the bar of that session is
    missing although it should exist; ``price`` is then the one before it, if any."""

    price: Decimal | None
    certain: bool


def quote_is_of_session(calendar: TradingCalendar, day: date, now: datetime) -> bool:
    """Whether the instrument's market has not traded again since its session of ``day``, pre-market included."""
    return now < new_basis_from(calendar, calendar.next_session(day))


def stored_close(bars: BarData, calendar: TradingCalendar, day: date) -> SessionClose:
    """The close of ``day`` in ``bars``, which reach up to the present. A session without a trade keeps the
    price before it."""
    index = int(np.searchsorted(bars.ts, date_to_epoch(day), side="right")) - 1
    price = None if index < 0 else to_price(float(bars.close[index]))
    if price is None:
        return SessionClose(None, certain=False)
    traded = epoch_to_date(int(bars.ts[index]))
    is_last = index == len(bars) - 1
    missing = is_last and traded < day and day - traded <= _ENDED_AFTER and calendar.is_session(day)
    return SessionClose(price, certain=not missing)
