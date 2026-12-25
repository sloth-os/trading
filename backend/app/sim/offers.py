"""Whether the latest price of an instrument is one at which an order of now can fill.

The sources tell the last trade, and they go on telling it while there is none: before the opening, while a share is halted
for news, or when it changes hands only once an hour. What has become known since is not in that price, and nobody would
sell at it any more. An order waits for the next trade then. Coins are never halted: between two trades their
source tells the best bid and ask of the moment, and those are offers as well.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final

from app.engine.costs import plausible_spread, to_price
from app.engine.types import Quote
from app.marketdata.api import TradingCalendar
from app.marketdata.types import CALENDAR_24X7, QuoteData

__all__ = ["engine_quote", "is_offer", "silent_since"]

#: Orders fill at a trade that is at most this old.
_OFFER_LASTS: Final = timedelta(minutes=5)
#: What a delayed source tells is that much older.
_SOURCE_DELAY: Final = timedelta(minutes=15)


def _tells_offers(quote: QuoteData, calendar: TradingCalendar) -> bool:
    last = to_price(quote.price)
    return (
        calendar.name == CALENDAR_24X7
        and last is not None
        and plausible_spread(last, to_price(quote.bid), to_price(quote.ask)) is not None
    )


def silent_since(quote: QuoteData, calendar: TradingCalendar, now: datetime) -> datetime | None:
    """The time of the last trade when that is all ``quote`` tells and it is too long ago to deal at its price at
    ``now``."""
    lasts = _OFFER_LASTS + (_SOURCE_DELAY if quote.delayed else timedelta(0))
    return None if now - quote.ts <= lasts or _tells_offers(quote, calendar) else quote.ts


def is_offer(quote: QuoteData, calendar: TradingCalendar) -> bool:
    """Whether one could deal at ``quote`` when it was observed: in the regular session, at a price of that session."""
    session = calendar.session_at(quote.observed_at)
    return (
        quote.market_state == "regular"
        and session is not None
        and (quote.ts >= session.open or calendar.name == CALENDAR_24X7)
        and silent_since(quote, calendar, quote.observed_at) is None
    )


def engine_quote(quote: QuoteData, calendar: TradingCalendar) -> Quote:
    """The engine's view of a quote; it is in session when it :func:`is_offer`."""
    session = calendar.session_at(quote.observed_at) if is_offer(quote, calendar) else None
    # A trade from before midnight tells nothing about the day that has begun for a coin.
    of_session = session is not None and quote.ts >= session.open
    return Quote(
        ts=quote.ts,
        observed_at=quote.observed_at,
        price=quote.price,
        bid=quote.bid,
        ask=quote.ask,
        in_session=session is not None,
        session_open=quote.open if of_session else None,
        session_start=session.open if session is not None and of_session else None,
    )
