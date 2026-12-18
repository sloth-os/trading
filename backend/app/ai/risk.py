"""Hard risk limits for model-originated orders.

:func:`check_order` runs in code before a trade tool submits or proposes anything. It uses a fresh
valuation of the account and the order service's own preview, never numbers supplied by the model. A
violation is raised as :class:`RiskViolation`; the tool layer returns it to the model as a structured
error so that it can adapt. The account's own rules (buying power, margin, shortability) are enforced
afterwards by the order service as for any order.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from app.ai.context import ToolContext
from app.core.errors import ValidationFailed
from app.db.models import Order
from app.engine.types import OrderRequest, Side
from app.sim.accounts import AccountDetail
from app.sim.orders import OrderPreview

__all__ = ["RiskViolation", "check_order", "headroom"]

ZERO = Decimal("0")


class RiskViolation(ValidationFailed):
    """An order breaks one of the context's risk limits. ``details["limit"]`` names it."""

    code = "risk_limit"

    def __init__(self, limit: str, message: str, **details: Any) -> None:
        super().__init__(message, details={"limit": limit, **details})
        self.limit = limit


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


def _position_qty(detail: AccountDetail, symbol: str) -> Decimal:
    for position in detail.positions:
        if position.symbol == symbol:
            return position.qty
    return ZERO


def headroom(ctx: ToolContext, detail: AccountDetail) -> dict[str, Any]:
    """What the limits still allow, for the model to plan with."""
    equity = max(detail.valuation.equity, ZERO)
    limits = ctx.risk
    return {
        "max_order_notional": _money(equity * Decimal(str(limits.max_order_pct))),
        "max_position_value": _money(equity * Decimal(str(limits.max_position_pct))),
        "max_gross_leverage": limits.max_gross_leverage,
        "orders_left_this_run": max(0, limits.max_orders_per_run - ctx.orders_placed),
        "allow_short": limits.allow_short,
        "allowed_order_types": list(limits.allowed_order_types),
        "allowed_symbols": None if limits.allowed_symbols is None else list(limits.allowed_symbols),
    }


async def _orders_today(ctx: ToolContext, account_id: int) -> int:
    day_start = datetime.combine(ctx.as_of.date(), datetime.min.time(), tzinfo=UTC)
    async with ctx.db.read_session() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(Order)
            .where(
                Order.user_id == ctx.user_id,
                Order.account_id == account_id,
                Order.source == ctx.source,
                Order.parent_order_id.is_(None),
                Order.submitted_ts >= day_start,
            )
        )
    return int(count or 0)


async def _day_start_equity(ctx: ToolContext, account_id: int) -> float | None:
    """Equity at the last end-of-day snapshot before the world's current day (else the first one)."""
    snapshots = await ctx.simulator.accounts.equity(ctx.user_id, account_id, range_="1m")
    if not snapshots:
        return None
    today = ctx.as_of.date()
    earlier = [row for row in snapshots if row.ts.date() < today]
    return float((earlier[-1] if earlier else snapshots[0]).equity)


async def check_order(
    ctx: ToolContext, account_id: int, request: OrderRequest, preview: OrderPreview, detail: AccountDetail
) -> None:
    """Raise :class:`RiskViolation` when ``request`` breaks a limit of ``ctx.risk``.

    ``preview`` is the order service's estimate for this request and ``detail`` a fresh valuation of the
    account. Orders that only reduce an existing position pass the size, loss and drawdown limits (so
    an automation can always de-risk) but still count against the order budgets.
    """
    limits = ctx.risk
    symbol = preview.symbol
    if limits.allowed_symbols is not None and symbol not in limits.allowed_symbols:
        raise RiskViolation(
            "allowed_symbols", f"{symbol} is outside the allowed universe.", allowed=list(limits.allowed_symbols)
        )
    if request.type.value not in limits.allowed_order_types:
        raise RiskViolation(
            "allowed_order_types",
            f"Order type {request.type.value} is not allowed.",
            allowed=list(limits.allowed_order_types),
        )
    if ctx.orders_placed >= limits.max_orders_per_run:
        raise RiskViolation(
            "max_orders_per_run",
            f"The limit of {limits.max_orders_per_run} orders per run is reached.",
            maximum=limits.max_orders_per_run,
        )
    if await _orders_today(ctx, account_id) + len(ctx.proposal_ids) >= limits.max_orders_per_day:
        raise RiskViolation(
            "max_orders_per_day",
            f"The limit of {limits.max_orders_per_day} orders per day is reached.",
            maximum=limits.max_orders_per_day,
        )

    price = preview.est_price or preview.ref_price
    quantity = preview.est_qty
    if price is None or quantity is None or price <= ZERO:
        raise RiskViolation("no_price", f"No price is available for {symbol}, so the order size cannot be checked.")
    current = _position_qty(detail, symbol)
    resulting = current + quantity if request.side is Side.BUY else current - quantity
    if resulting < ZERO and not limits.allow_short:
        raise RiskViolation(
            "allow_short",
            "Short selling is not allowed: a sale may not exceed the position held.",
            position=str(current),
            order_qty=str(quantity),
        )
    reducing = abs(resulting) < abs(current) and (resulting == ZERO or (resulting > ZERO) == (current > ZERO))
    if reducing:
        return

    valuation = detail.valuation
    equity = valuation.equity
    if equity <= ZERO:
        raise RiskViolation("equity", "The account has no equity left to trade with.")
    if ctx.peak_equity is not None and ctx.peak_equity > 0:
        floor = Decimal(str(ctx.peak_equity)) * (Decimal(1) - Decimal(str(limits.max_drawdown_pct)))
        if equity <= floor:
            ctx.halted_reason = "max_drawdown"
            raise RiskViolation(
                "max_drawdown_pct",
                "The drawdown stop is hit: equity has fallen "
                f"{limits.max_drawdown_pct:.0%} or more from its peak. Only reducing orders are allowed.",
                equity=_money(equity),
                peak_equity=_money(Decimal(str(ctx.peak_equity))),
            )
    start_equity = await _day_start_equity(ctx, account_id)
    if start_equity and start_equity > 0:
        change = float(equity) / start_equity - 1.0
        if change <= -limits.daily_loss_limit_pct:
            raise RiskViolation(
                "daily_loss_limit_pct",
                f"Today's loss limit of {limits.daily_loss_limit_pct:.0%} is hit. Only reducing orders are "
                "allowed until the next session.",
                change_pct=round(change, 4),
            )
    order_notional = quantity * price
    max_order = equity * Decimal(str(limits.max_order_pct))
    if order_notional > max_order:
        raise RiskViolation(
            "max_order_pct",
            f"The order is worth about {_money(order_notional)}; one order may be at most {_money(max_order)} "
            f"({limits.max_order_pct:.0%} of equity).",
            order_notional=_money(order_notional),
            maximum=_money(max_order),
        )
    position_value = abs(resulting) * price
    max_position = equity * Decimal(str(limits.max_position_pct))
    if position_value > max_position:
        raise RiskViolation(
            "max_position_pct",
            f"The position in {symbol} would be worth about {_money(position_value)}; the limit is "
            f"{_money(max_position)} ({limits.max_position_pct:.0%} of equity).",
            position_value=_money(position_value),
            maximum=_money(max_position),
        )
    gross = valuation.long_value + valuation.short_value - abs(current) * price + position_value
    leverage = float(gross / equity)
    if leverage > limits.max_gross_leverage + 1e-9:
        raise RiskViolation(
            "max_gross_leverage",
            f"Gross exposure would be {leverage:.2f} times equity; the limit is {limits.max_gross_leverage:.2f}.",
            leverage=round(leverage, 4),
            maximum=limits.max_gross_leverage,
        )
