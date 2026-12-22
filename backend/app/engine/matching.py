"""Order matching against a bar or a quote.

These functions decide *whether and at what price* an order trades. They do not touch account state.
The rules are specified in ``docs/design/03-simulator.md`` §3; where a bar cannot tell what really
happened, the outcome that is worse for the trader is chosen.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.core.money import ONE, mul, round_price
from app.engine.costs import apply_slippage, price_tick, reference_spread, to_price
from app.engine.types import Bar, Order, OrderType, Quote, Side, TimeInForce


@dataclass(frozen=True, slots=True)
class Match:
    #: Execution price, or ``None`` when the order does not trade now.
    fill_price: Decimal | None = None
    #: A stop / trailing stop / stop-limit was triggered by this data point.
    triggered: bool = False
    #: The fill happened at the very start of the bar (everything else in the bar came later).
    at_open: bool = False
    #: Immediate-or-cancel / fill-or-kill order that could not trade: cancel it.
    cancel: bool = False
    #: New trailing reference price (ratchet), when it moved.
    new_trail_ref: Decimal | None = None
    reason: str = ""


NO_MATCH = Match()


def trailing_stop_level(order: Order) -> Decimal | None:
    """Current stop level of a trailing stop, from its reference price."""
    ref = order.trail_ref_price
    if ref is None:
        return None
    if order.trail_amount is not None:
        level = ref - order.trail_amount if order.side is Side.SELL else ref + order.trail_amount
    elif order.trail_percent is not None:
        factor = ONE - order.trail_percent if order.side is Side.SELL else ONE + order.trail_percent
        level = mul(ref, factor)
    else:
        return None
    if level <= 0:
        return None
    return round_price(level, price_tick(level))


def _is_ioc(order: Order) -> bool:
    return order.tif in (TimeInForce.IOC, TimeInForce.FOK)


# --------------------------------------------------------------------------------------------------
# Bars
# --------------------------------------------------------------------------------------------------


def match_bar(
    order: Order,
    bar: Bar,
    *,
    slippage_bps: Decimal,
    limit_fill: str = "touch",
    entry_price: Decimal | None = None,
    favorable_ok: bool = True,
) -> Match:
    """Match a working order against one bar.

    ``entry_price`` is given when ``order`` is a bracket child evaluated on the bar in which its parent
    filled: the child only sees the part of the bar after the entry, so the entry price takes the place
    of the open. ``favorable_ok`` is false when the parent filled *inside* the bar: moves in the
    trader's favour (take-profit fills, trailing ratchets) cannot be assumed to have happened after
    the entry and are ignored for this bar.
    """
    o, h, low, c = to_price(bar.open), to_price(bar.high), to_price(bar.low), to_price(bar.close)
    if o is None or h is None or low is None or c is None:
        return NO_MATCH
    h = max(h, o, c)
    low = min(low, o, c)
    child = entry_price is not None
    if entry_price is not None:
        o = min(max(entry_price, low), h)  # slippage may put the entry outside the bar; no leg trades there
    buy = order.side is Side.BUY
    kind = order.type

    if kind is OrderType.MARKET:
        return Match(apply_slippage(o, order.side, slippage_bps), at_open=True, reason="market_open")

    if kind is OrderType.LIMIT or (kind is OrderType.STOP_LIMIT and order.triggered):
        if child and not favorable_ok:
            return NO_MATCH
        return _limit_on_bar(order, o, h, low, limit_fill)

    if kind is OrderType.STOP:
        stop = order.stop_price
        if stop is None:
            return NO_MATCH
        if (buy and o >= stop) or (not buy and o <= stop):
            return Match(apply_slippage(o, order.side, slippage_bps), triggered=True, at_open=True, reason="stop_gap")
        if (buy and h >= stop) or (not buy and low <= stop):
            return Match(apply_slippage(stop, order.side, slippage_bps), triggered=True, reason="stop")
        return NO_MATCH

    if kind is OrderType.STOP_LIMIT:
        stop, limit = order.stop_price, order.limit_price
        if stop is None or limit is None:
            return NO_MATCH
        if (buy and o >= stop) or (not buy and o <= stop):
            # Triggered at the open: the rest of the bar is available to the limit order.
            inner = _limit_on_bar(order, o, h, low, limit_fill)
            return Match(
                inner.fill_price, triggered=True, at_open=inner.at_open, cancel=inner.cancel, reason="stop_limit_gap"
            )
        if (buy and h >= stop) or (not buy and low <= stop):
            # Triggered inside the bar at the stop price. If that price is within the limit the order
            # is marketable at once; otherwise it rests as a limit order from the next bar on.
            within = stop <= limit if buy else stop >= limit
            if not within:
                return Match(None, triggered=True, reason="stop_limit_triggered")
            slipped = apply_slippage(stop, order.side, slippage_bps)
            price = min(slipped, limit) if buy else max(slipped, limit)
            return Match(price, triggered=True, reason="stop_limit")
        return NO_MATCH

    if kind is OrderType.TRAILING_STOP:
        level = trailing_stop_level(order)
        ref = order.trail_ref_price
        if level is None or ref is None:
            return NO_MATCH
        if (buy and o >= level) or (not buy and o <= level):
            return Match(
                apply_slippage(o, order.side, slippage_bps), triggered=True, at_open=True, reason="trailing_gap"
            )
        if (buy and h >= level) or (not buy and low <= level):
            return Match(apply_slippage(level, order.side, slippage_bps), triggered=True, reason="trailing_stop")
        if child and not favorable_ok:
            return NO_MATCH
        new_ref = min(ref, low) if buy else max(ref, h)
        return Match(None, new_trail_ref=new_ref if new_ref != ref else None)

    return NO_MATCH


def _limit_on_bar(order: Order, o: Decimal, h: Decimal, low: Decimal, limit_fill: str) -> Match:
    limit = order.limit_price
    if limit is None:
        return NO_MATCH
    buy = order.side is Side.BUY
    through = limit_fill == "through"
    if (buy and o < limit) or (not buy and o > limit) or (o == limit and not through):
        # Marketable at the open: price improvement, never worse than the limit.
        return Match(o, at_open=True, reason="limit_gap")
    if _is_ioc(order):
        return Match(None, cancel=True, reason="not_marketable")
    if buy:
        reached = low < limit if through else low <= limit
    else:
        reached = h > limit if through else h >= limit
    return Match(limit, reason="limit") if reached else NO_MATCH


# --------------------------------------------------------------------------------------------------
# Quotes
# --------------------------------------------------------------------------------------------------


def match_quote(order: Order, quote: Quote, *, slippage_bps: Decimal, spread_bps: Decimal) -> Match:
    """Match a working order against one quote.

    Eligibility (the quote was observed after the order was accepted, the session is open) is the
    caller's responsibility.
    """
    last = to_price(quote.price)
    if last is None:
        return NO_MATCH
    bid, ask = reference_spread(last, to_price(quote.bid), to_price(quote.ask), spread_bps)
    buy = order.side is Side.BUY
    touch = ask if buy else bid
    kind = order.type

    if kind is OrderType.MARKET:
        return Match(apply_slippage(touch, order.side, slippage_bps), at_open=True, reason="market")

    if kind is OrderType.LIMIT or (kind is OrderType.STOP_LIMIT and order.triggered):
        return _limit_on_quote(order, touch)

    if kind is OrderType.STOP:
        stop = order.stop_price
        if stop is None:
            return NO_MATCH
        if (buy and last >= stop) or (not buy and last <= stop):
            return Match(apply_slippage(touch, order.side, slippage_bps), triggered=True, at_open=True, reason="stop")
        return NO_MATCH

    if kind is OrderType.STOP_LIMIT:
        stop = order.stop_price
        if stop is None:
            return NO_MATCH
        if (buy and last >= stop) or (not buy and last <= stop):
            inner = _limit_on_quote(order, touch)
            return Match(inner.fill_price, triggered=True, at_open=True, cancel=inner.cancel, reason="stop_limit")
        return NO_MATCH

    if kind is OrderType.TRAILING_STOP:
        level = trailing_stop_level(order)
        ref = order.trail_ref_price
        if level is None or ref is None:
            return NO_MATCH
        if (buy and last >= level) or (not buy and last <= level):
            return Match(
                apply_slippage(touch, order.side, slippage_bps), triggered=True, at_open=True, reason="trailing_stop"
            )
        new_ref = min(ref, last) if buy else max(ref, last)
        return Match(None, new_trail_ref=new_ref if new_ref != ref else None)

    return NO_MATCH


def _limit_on_quote(order: Order, touch: Decimal) -> Match:
    limit = order.limit_price
    if limit is None:
        return NO_MATCH
    buy = order.side is Side.BUY
    if (buy and touch <= limit) or (not buy and touch >= limit):
        return Match(touch, at_open=True, reason="limit")
    if _is_ioc(order):
        return Match(None, cancel=True, reason="not_marketable")
    return NO_MATCH
