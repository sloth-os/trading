"""Portfolio tools: the user's accounts, positions, orders, fills and performance.

Every id is resolved through the simulator's services with the context's user, exactly as the HTTP API
does, so another user's account answers "not found". Tools only see accounts of the context's world.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final, Literal

from pydantic import Field

from app.ai.context import ToolContext
from app.ai.datapack import rounded
from app.ai.risk import headroom
from app.ai.tools.base import ToolArgs, ToolDef, ToolFailure, resolve_account_id
from app.db.models import Order
from app.quant.metrics import few_trades_note, short_history_note
from app.sim.accounts import AccountDetail

__all__ = ["PORTFOLIO_TOOLS", "account_in_world", "order_row"]

ZERO = Decimal("0")
AccountId = Field(default=None, ge=1, description="Account id; null uses the account this conversation is bound to.")


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


async def account_in_world(ctx: ToolContext, requested: int | None) -> AccountDetail:
    """The addressed account, valued now. It must belong to the context's user and world."""
    account_id = resolve_account_id(ctx, requested)
    detail = await ctx.simulator.accounts.detail(ctx.user_id, account_id)
    if detail.account.world_id != ctx.world.id:
        raise ToolFailure(
            f"Account {account_id} belongs to another world than this conversation.", code="account_world_mismatch"
        )
    return detail


def order_row(order: Order) -> dict[str, Any]:
    return {
        "order_id": order.id,
        "symbol": order.symbol,
        "side": order.side,
        "type": order.type,
        "qty": _text(order.qty),
        "notional": _text(order.notional),
        "limit_price": _text(order.limit_price),
        "stop_price": _text(order.stop_price),
        "time_in_force": order.tif,
        "status": order.status,
        "filled_qty": _text(order.filled_qty),
        "avg_fill_price": _text(order.avg_fill_price),
        "reject_reason": order.reject_reason or None,
        "source": order.source,
        "submitted_ts": order.submitted_ts.isoformat(),
    }


def _summary(detail: AccountDetail) -> dict[str, Any]:
    valuation = detail.valuation
    return {
        "account_id": detail.account.id,
        "name": detail.account.name,
        "kind": detail.account.kind,
        "status": detail.account.status,
        "currency": detail.account.currency,
        "cash": _text(valuation.cash),
        "equity": _text(valuation.equity),
        "buying_power": _text(valuation.buying_power),
        "unrealized_pnl": _text(valuation.unrealized_pnl),
        "total_return": rounded(detail.total_return),
        "positions": len(detail.positions),
        "open_orders": detail.open_orders,
        "automation": None if detail.automation is None else detail.automation.kind,
        **_standstill(detail),
    }


def _standstill(detail: AccountDetail) -> dict[str, Any]:
    if detail.still is None:
        return {}
    as_of = detail.still.as_of
    return {
        "stands_still": detail.still.message,
        "valued_at": None if as_of is None else as_of.isoformat(),
    }


class ListAccountsArgs(ToolArgs):
    pass


async def list_accounts(ctx: ToolContext, args: ListAccountsArgs) -> dict[str, Any]:
    details = await ctx.simulator.accounts.list(ctx.user_id, world_id=ctx.world.id)
    if ctx.account_id is not None:
        details = [detail for detail in details if detail.account.id == ctx.account_id]
    return {"accounts": [_summary(detail) for detail in details]}


class GetAccountArgs(ToolArgs):
    account_id: int | None = AccountId


async def get_account(ctx: ToolContext, args: GetAccountArgs) -> dict[str, Any]:
    detail = await account_in_world(ctx, args.account_id)
    equity = detail.valuation.equity
    positions = [
        {
            "symbol": position.symbol,
            "qty": _text(position.qty),
            "avg_cost": _text(position.avg_cost),
            "mark": _text(position.mark),
            "market_value": _text(position.market_value),
            "weight": rounded(position.market_value / equity) if equity > ZERO else None,
            "unrealized_pnl": _text(position.unrealized_pnl),
            # Quotes still contain it, and the cash does already: without a word it would look like a loss.
            **({} if position.dividend_ahead is None else {"dividend_ahead": _text(position.dividend_ahead)}),
        }
        for position in sorted(detail.positions, key=lambda item: abs(item.market_value), reverse=True)
    ]
    orders, _next = await ctx.simulator.orders.list(ctx.user_id, detail.account.id, status="open", limit=25)
    return {
        **_summary(detail),
        "margin_call": detail.in_margin_call,
        "positions": positions,
        "open_orders": [order_row(order) for order in orders],
        "trade_permission": ctx.permission.value,
        "risk_headroom": headroom(ctx, detail),
    }


class GetOrdersArgs(ToolArgs):
    account_id: int | None = AccountId
    status: Literal["open", "closed", "all"] | None = Field(default=None, description="Default: all.")
    symbol: str | None = Field(default=None, max_length=32)
    limit: int | None = Field(default=None, ge=1, le=50, description="Newest first (default 20).")


async def get_orders(ctx: ToolContext, args: GetOrdersArgs) -> dict[str, Any]:
    detail = await account_in_world(ctx, args.account_id)
    orders, _next = await ctx.simulator.orders.list(
        ctx.user_id,
        detail.account.id,
        status=args.status or "all",
        symbol=args.symbol.upper() if args.symbol else None,
        limit=args.limit or 20,
    )
    return {"account_id": detail.account.id, "orders": [order_row(order) for order in orders]}


class GetTradeHistoryArgs(ToolArgs):
    account_id: int | None = AccountId
    symbol: str | None = Field(default=None, max_length=32)
    limit: int | None = Field(default=None, ge=1, le=50, description="Newest first (default 20).")


async def get_trade_history(ctx: ToolContext, args: GetTradeHistoryArgs) -> dict[str, Any]:
    detail = await account_in_world(ctx, args.account_id)
    fills, _next = await ctx.simulator.orders.fills(
        ctx.user_id, detail.account.id, symbol=args.symbol.upper() if args.symbol else None, limit=args.limit or 20
    )
    return {
        "account_id": detail.account.id,
        "fills": [
            {
                "ts": fill.ts.isoformat(),
                "order_id": fill.order_id,
                "symbol": fill.symbol,
                "side": fill.side,
                "qty": _text(fill.qty),
                "price": _text(fill.price),
                "commission": _text(fill.commission),
                "realized_pnl": _text(fill.realized_pnl),
            }
            for fill in fills
        ],
    }


class GetPerformanceArgs(ToolArgs):
    account_id: int | None = AccountId


async def get_performance(ctx: ToolContext, args: GetPerformanceArgs) -> dict[str, Any]:
    detail = await account_in_world(ctx, args.account_id)
    report = await ctx.simulator.accounts.performance(ctx.user_id, detail.account.id)
    metrics, trades, benchmark = report.metrics, report.trades, report.benchmark
    return {
        "account_id": detail.account.id,
        "start": report.start.isoformat() if report.start else None,
        "end": report.end.isoformat() if report.end else None,
        "start_equity": rounded(report.start_equity, 2),
        "end_equity": rounded(report.end_equity, 2),
        "net_deposits_since_start": rounded(report.net_flow, 2),
        "periods": metrics.periods,
        "total_return": rounded(metrics.total_return),
        "cagr": rounded(metrics.cagr),
        "volatility": rounded(metrics.volatility),
        "sharpe": rounded(metrics.sharpe),
        "sortino": rounded(metrics.sortino),
        "max_drawdown": rounded(metrics.max_drawdown),
        "note": short_history_note(metrics.periods),
        "trades": {
            "closed": trades.closed,
            "open": trades.open,
            "win_rate": rounded(trades.win_rate),
            "profit_factor": rounded(trades.profit_factor),
            "average_holding_days": rounded(trades.average_holding_days, 1),
            "note": few_trades_note(trades.closed),
        },
        "benchmark": None
        if benchmark is None
        else {
            "symbol": benchmark.symbol,
            "total_return": rounded(benchmark.metrics.total_return),
            "excess_return": rounded(benchmark.excess_return),
            "beta": rounded(benchmark.beta),
            "correlation": rounded(benchmark.correlation),
        },
    }


PORTFOLIO_TOOLS: Final[tuple[ToolDef, ...]] = (
    ToolDef(
        "list_accounts",
        "The user's paper trading accounts in this world with cash, equity and buying power.",
        ListAccountsArgs,
        list_accounts,
        "account",
    ),
    ToolDef(
        "get_account",
        "One account in detail: cash, equity, buying power, positions with weights and P&L, open orders and the "
        "remaining risk headroom for new orders. `dividend_ahead` of a position is a dividend that is in the cash "
        "already (negative: charged) while quotes still contain it, until the share trades without it. `mark` and the "
        "P&L are without it.",
        GetAccountArgs,
        get_account,
        "account",
    ),
    ToolDef(
        "get_orders",
        "Orders of an account, newest first, optionally filtered by status or symbol.",
        GetOrdersArgs,
        get_orders,
        "account",
    ),
    ToolDef(
        "get_trade_history",
        "Recent fills (executions) of an account, newest first.",
        GetTradeHistoryArgs,
        get_trade_history,
        "account",
    ),
    ToolDef(
        "get_performance",
        "Time-weighted performance of an account: return, volatility, Sharpe, drawdown, trade statistics and the "
        "comparison with the benchmark. Ratios are null for a history too short to support them; note says why.",
        GetPerformanceArgs,
        get_performance,
        "account",
    ),
)
