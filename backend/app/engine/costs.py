"""Price conversion, slippage and commission rules."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_EVEN, Decimal

from app.core.money import CTX, ZERO, D, money, mul, round_price
from app.engine.types import CommissionModel, Side

_TICK_4 = Decimal("0.0001")
_TICK_6 = Decimal("0.000001")
_TICK_8 = Decimal("0.00000001")
_BPS = Decimal("10000")
_ONE_CENT = Decimal("0.01")
_ONE = Decimal("1")


def price_tick(price: Decimal) -> Decimal:
    """Granularity of engine prices: 4 decimals from 1.00 up, finer below.

    Finer than exchange ticks on purpose: split-adjusted history has sub-cent prices.
    """
    if price >= _ONE:
        return _TICK_4
    if price >= _ONE_CENT:
        return _TICK_6
    return _TICK_8


def to_price(value: float | int | Decimal | None) -> Decimal | None:
    """Convert a market-data number to an engine price; ``None`` for missing or non-positive values."""
    if value is None:
        return None
    if not isinstance(value, Decimal):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        value = D(value)
    if value <= 0:
        return None
    return value.quantize(price_tick(value), rounding=ROUND_HALF_EVEN, context=CTX)


def apply_slippage(price: Decimal, side: Side, bps: Decimal) -> Decimal:
    """Move ``price`` against the trader by ``bps`` and round adversely to the price tick."""
    if bps <= 0:
        return price
    factor = _ONE + bps / _BPS if side is Side.BUY else _ONE - bps / _BPS
    moved = mul(price, factor)
    return round_price(moved, price_tick(moved), side.value)


def commission_for(model: CommissionModel, qty: Decimal, price: Decimal, notional: Decimal) -> Decimal:
    """Commission in money units for one fill."""
    if model.kind == "none":
        return Decimal("0.00")
    if model.kind == "flat":
        return money(model.rate)
    if model.kind == "percent":
        return money(max(mul(notional, model.rate), model.minimum))
    if model.kind == "per_share":
        fee = max(mul(qty, model.rate), model.minimum)
        if model.max_pct is not None:
            fee = min(fee, mul(notional, model.max_pct))
        return money(fee)
    raise ValueError(f"unknown commission model: {model.kind}")


def reference_spread(
    price: Decimal, bid: Decimal | None, ask: Decimal | None, spread_bps: Decimal
) -> tuple[Decimal, Decimal]:
    """Return a usable ``(bid, ask)`` pair.

    A source's bid/ask is used only when it is plausible (positive, not crossed, within 5 % of the last
    price); otherwise both sides are the last price widened by the configured half-spread.
    """
    if bid is not None and ask is not None and ZERO < bid <= ask:
        limit = mul(price, Decimal("0.05"))
        if abs(ask - price) <= limit and abs(price - bid) <= limit:
            return bid, ask
    if spread_bps > 0:
        half = spread_bps / _BPS
        low = mul(price, _ONE - half)
        high = mul(price, _ONE + half)
        return round_price(low, price_tick(low), "sell"), round_price(high, price_tick(high), "buy")
    return price, price
