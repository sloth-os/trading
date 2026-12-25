"""Whether the latest price of an instrument is one at which an order of now can fill.

The sources tell the last trade, and they go on telling it while there is none: before the opening, while a share is halted
for news, or when it changes hands only once an hour. What has become known since is not in that price, and nobody would
sell at it any more. An order waits for the next trade then.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final

from app.engine.types import Quote
from app.marketdata.api import TradingCalendar
from app.marketdata.types import QuoteData

__all__ = ["engine_quote", "is_offer", "silent_since"]

#: Orders fill at a trade that is at most this old.
_OFFER_LASTS: Final = timedelta(minutes=5)
#: What a delayed source tells is that much older.
_SOURCE_DELAY: Final = timedelta(minutes=15)


def silent_since(quote: QuoteData, now: datetime) -> datetime | None:
    """The time of the trade that ``quote`` tells when it is too long ago to be an offer at ``now``."""
    lasts = _OFFER_LASTS + (_SOURCE_DELAY if quote.delayed else timedelta(0))
    return quote.ts if now - quote.ts > lasts else None


def is_offer(quote: QuoteData, calendar: TradingCalendar) -> bool:
    """Whether the regular session was open when ``quote`` was observed, and its price made in that session a moment
    before."""
    session = calendar.session_at(quote.observed_at)
    return (
        quote.market_state == "regular"
        and session is not None
        and quote.ts >= session.open
        and silent_since(quote, quote.observed_at) is None
    )


def engine_quote(quote: QuoteData, calendar: TradingCalendar) -> Quote:
    """The engine's view of a quote; it is in session when it :func:`is_offer`."""
    session = calendar.session_at(quote.observed_at)
    in_session = session is not None and is_offer(quote, calendar)
    return Quote(
        ts=quote.ts,
        observed_at=quote.observed_at,
        price=quote.price,
        bid=quote.bid,
        ask=quote.ask,
        in_session=in_session,
        session_open=quote.open if in_session else None,
        session_start=session.open if in_session and session is not None else None,
    )
