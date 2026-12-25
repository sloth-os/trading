"""Whether the latest price of an instrument is one at which an order of now can fill.

The sources tell the last trade, and they go on telling it while there is none: before the opening, while a share is halted
for news, or when it changes hands only once an hour. What has become known since is not in that price, and nobody would
sell at it any more. An order waits for the next trade then. Coins are never halted: between two trades their
source tells the best bid and ask of the moment, and those are offers as well.

The same holds for the official opening price, at which orders fill that have waited for the open. When the first price of
the session is seen much later, because the server was off, the sources were silent or the account had to wait, whoever has
sent the order knows by then what became of it, and could have taken it back.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final

from app.engine.costs import plausible_spread, to_price
from app.engine.types import Quote
from app.marketdata.api import TradingCalendar
from app.marketdata.types import CALENDAR_24X7, QuoteData

__all__ = ["engine_quote", "is_offer"]

#: Orders fill at a trade that is at most this old.
_OFFER_LASTS: Final = timedelta(minutes=5)
#: They fill at the opening price for this long after the opening.
_OPEN_LASTS: Final = timedelta(minutes=10)
#: What a delayed source tells is that much older.
_SOURCE_DELAY: Final = timedelta(minutes=15)


def _within(moment: datetime, lasts: timedelta, quote: QuoteData, now: datetime) -> bool:
    return now - moment <= lasts + (_SOURCE_DELAY if quote.delayed else timedelta(0))


def _tells_offers(quote: QuoteData, calendar: TradingCalendar) -> bool:
    last = to_price(quote.price)
    return (
        calendar.name == CALENDAR_24X7
        and last is not None
        and plausible_spread(last, to_price(quote.bid), to_price(quote.ask)) is not None
    )


def is_offer(quote: QuoteData, calendar: TradingCalendar, now: datetime) -> bool:
    """Whether one can deal at ``quote`` at ``now``: observed in the regular session, at a price of that session that is
    not too old."""
    session = calendar.session_at(quote.observed_at)
    told = quote.observed_at if _tells_offers(quote, calendar) else quote.ts
    return (
        quote.market_state == "regular"
        and session is not None
        and (quote.ts >= session.open or calendar.name == CALENDAR_24X7)
        and _within(told, _OFFER_LASTS, quote, now)
    )


def engine_quote(quote: QuoteData, calendar: TradingCalendar, now: datetime) -> Quote:
    """The engine's view of a quote at ``now``; it is in session when it :func:`is_offer`."""
    session = calendar.session_at(quote.observed_at) if is_offer(quote, calendar, now) else None
    # A trade from before midnight tells nothing about the day that has begun for a coin.
    opened = None if session is None or quote.ts < session.open else session.open
    if opened is not None and not _within(opened, _OPEN_LASTS, quote, now):
        opened = None
    return Quote(
        ts=quote.ts,
        observed_at=quote.observed_at,
        price=quote.price,
        bid=quote.bid,
        ask=quote.ask,
        in_session=session is not None,
        session_open=None if opened is None else quote.open,
        session_start=opened,
    )
