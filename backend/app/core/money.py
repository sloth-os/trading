"""Exact decimal arithmetic for the ledger.

Cash, quantities, order/fill prices and cost basis are :class:`decimal.Decimal` everywhere and are stored
as canonical text (see ``app.db.types.DecimalText``). Floats are only used for market data and analytics.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_UP, Context, Decimal, InvalidOperation
from typing import Literal

#: Arithmetic context with enough precision for quantity (8 dp) × price (8 dp) products.
CTX = Context(prec=40, rounding=ROUND_HALF_EVEN)

ZERO = Decimal("0")
ONE = Decimal("1")
MONEY_QUANTUM = Decimal("0.01")
QTY_WHOLE = Decimal("1")
QTY_FRACTIONAL = Decimal("0.000001")
QTY_CRYPTO = Decimal("0.00000001")
PRICE_MAX_DP = 8


def D(value: Decimal | int | str | float) -> Decimal:
    """Convert to ``Decimal`` without binary-float artefacts (floats go through ``repr``)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):  # bool is an int; never a number in this system
        raise TypeError("bool is not a decimal value")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("non-finite float")
        return Decimal(repr(value))
    try:
        result = Decimal(value.strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError(f"not a decimal: {value!r}") from exc
    if not result.is_finite():
        raise ValueError(f"not a finite decimal: {value!r}")
    return result


def mul(a: Decimal, b: Decimal) -> Decimal:
    return CTX.multiply(a, b)


def div(a: Decimal, b: Decimal) -> Decimal:
    return CTX.divide(a, b)


def money(value: Decimal) -> Decimal:
    """Round to cents, half-even."""
    return value.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_EVEN, context=CTX)


def floor_to(value: Decimal, quantum: Decimal) -> Decimal:
    """Truncate ``value`` toward zero to a multiple of ``quantum`` (quantities are never rounded up)."""
    steps = CTX.divide(value, quantum).to_integral_value(rounding=ROUND_DOWN)
    return CTX.multiply(steps, quantum).quantize(quantum, context=CTX)


def is_multiple(value: Decimal, quantum: Decimal) -> bool:
    return floor_to(value, quantum) == value


def round_price(value: Decimal, tick: Decimal, side: Literal["buy", "sell"] | None = None) -> Decimal:
    """Round a price to ``tick``. With a ``side`` the rounding is adverse to the trader:
    buys round up, sells round down. Without a side it is half-even."""
    steps = CTX.divide(value, tick)
    if side == "buy":
        steps = steps.to_integral_value(rounding=ROUND_UP)
    elif side == "sell":
        steps = steps.to_integral_value(rounding=ROUND_DOWN)
    else:
        steps = steps.to_integral_value(rounding=ROUND_HALF_EVEN)
    return CTX.multiply(steps, tick).quantize(tick, context=CTX)


def to_text(value: Decimal) -> str:
    """Canonical plain-string form (no exponent, ``-0`` normalised to ``0``)."""
    if value == 0:
        value = abs(value)
    return format(value, "f")


def to_float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)
