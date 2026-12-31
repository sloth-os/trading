"""Trade tools: preview, place or propose, close, cancel.

Nothing a model says reaches the order book directly. Every trade call passes, in this order:

1. the **permission gate** of the context (``none``: refused; ``propose``: a trade proposal is stored for
   the user to approve; ``execute``: the order is submitted);
2. the order service's own **preview** (would the simulator accept it?);
3. the **hard risk limits** of the context (:func:`app.ai.risk.check_order`), on a fresh valuation;
4. only then the order service (``execute``) or the proposal table (``propose``).

A proposal's ``orders`` column holds a list of entries produced by :func:`order_entry` /
:func:`cancel_entry`; :func:`request_from_entry` turns a ``submit`` entry back into an order request when
the user approves.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Final, Literal

from pydantic import Field, model_validator

from app.ai.context import ToolContext, TradePermission
from app.ai.risk import RiskViolation, check_order
from app.ai.tools.base import ToolArgs, ToolDef, ToolFailure, resolve_account_id
from app.ai.tools.portfolio import account_in_world, order_row
from app.core.clock import utcnow
from app.core.errors import AppError
from app.db.models import TradeProposal
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.sim.accounts import AccountDetail
from app.sim.orders import OrderPreview

__all__ = ["TRADE_TOOLS", "cancel_entry", "order_entry", "request_from_entry"]

ZERO = Decimal("0")
_MAX_NOTE_CHARS: Final = 500
_QTY_PLACES: Final = 6
_PRICE_PLACES: Final = 4
_SOURCE_TYPES: Final = {"copilot": "chat", "agent": "agent"}

AccountId = Field(default=None, ge=1, description="Account id; null uses the account this conversation is bound to.")
Rationale = Field(min_length=3, max_length=_MAX_NOTE_CHARS, description="Why this trade, in one or two sentences.")


def _decimal(value: float | None, places: int) -> Decimal | None:
    """A model-supplied number as an exact decimal, rounded to ``places`` (binary floats such as
    172.97500000000002 would otherwise be refused as malformed prices)."""
    return None if value is None else Decimal(str(round(value, places)))


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


class OrderArgs(ToolArgs):
    account_id: int | None = AccountId
    symbol: str = Field(min_length=1, max_length=32)
    side: Literal["buy", "sell"]
    quantity: float | None = Field(default=None, gt=0, description="Units to trade. Give this or notional.")
    notional: float | None = Field(
        default=None, gt=0, description="Amount of money to trade (market orders). Give this or quantity."
    )
    order_type: Literal["market", "limit", "stop", "stop_limit", "trailing_stop"] | None = Field(
        default=None, description="Default: market."
    )
    limit_price: float | None = Field(default=None, gt=0)
    stop_price: float | None = Field(default=None, gt=0)
    trail_percent: float | None = Field(
        default=None, gt=0, lt=50, description="Trailing stop distance in percent (5 = 5%)."
    )
    time_in_force: Literal["day", "gtc"] | None = Field(default=None, description="Default: day.")

    @model_validator(mode="after")
    def _one_size(self) -> OrderArgs:
        if (self.quantity is None) == (self.notional is None):
            raise ValueError("give exactly one of quantity and notional")
        return self

    def to_request(self, ctx: ToolContext, note: str, *, reduce_only: bool = False) -> OrderRequest:
        return OrderRequest(
            symbol=self.symbol.upper(),
            side=Side(self.side),
            type=OrderType(self.order_type or "market"),
            qty=_decimal(self.quantity, _QTY_PLACES),
            notional=_decimal(self.notional, 2),
            limit_price=_decimal(self.limit_price, _PRICE_PLACES),
            stop_price=_decimal(self.stop_price, _PRICE_PLACES),
            trail_percent=None
            if self.trail_percent is None
            else Decimal(str(round(self.trail_percent, 4))) / Decimal(100),
            tif=TimeInForce(self.time_in_force or "day"),
            reduce_only=reduce_only,
            source=ctx.source,
            source_ref=ctx.source_ref[:64],
            note=note[:_MAX_NOTE_CHARS],
        )


class PlaceOrderArgs(OrderArgs):
    rationale: str = Rationale


def order_entry(request: OrderRequest) -> dict[str, Any]:
    """A ``submit`` entry of a trade proposal (decimals as strings)."""
    return {
        "action": "submit",
        "symbol": request.symbol,
        "side": request.side.value,
        "type": request.type.value,
        "qty": _text(request.qty),
        "notional": _text(request.notional),
        "limit_price": _text(request.limit_price),
        "stop_price": _text(request.stop_price),
        "trail_percent": _text(request.trail_percent),
        "tif": request.tif.value,
        "reduce_only": request.reduce_only,
    }


def cancel_entry(order_id: int, symbol: str) -> dict[str, Any]:
    """A ``cancel`` entry of a trade proposal."""
    return {"action": "cancel", "order_id": order_id, "symbol": symbol}


def request_from_entry(entry: dict[str, Any], *, source: str, source_ref: str = "", note: str = "") -> OrderRequest:
    """The order request of a stored ``submit`` entry. Raises ``ValueError`` for anything else."""
    if entry.get("action") != "submit":
        raise ValueError("not a submit entry")

    def number(name: str) -> Decimal | None:
        raw = entry.get(name)
        if raw in (None, ""):
            return None
        try:
            return Decimal(str(raw))
        except InvalidOperation:
            raise ValueError(f"{name} is not a number") from None

    return OrderRequest(
        symbol=str(entry["symbol"]),
        side=Side(entry["side"]),
        type=OrderType(entry.get("type", "market")),
        qty=number("qty"),
        notional=number("notional"),
        limit_price=number("limit_price"),
        stop_price=number("stop_price"),
        trail_percent=number("trail_percent"),
        tif=TimeInForce(entry.get("tif", "day")),
        reduce_only=bool(entry.get("reduce_only", False)),
        source=source,
        source_ref=source_ref[:64],
        note=note[:_MAX_NOTE_CHARS],
    )


def _estimate(preview: OrderPreview) -> dict[str, Any]:
    return {
        "symbol": preview.symbol,
        "reference_price": _text(preview.ref_price),
        "estimated_price": _text(preview.est_price),
        "estimated_qty": _text(preview.est_qty),
        "estimated_notional": _text(preview.est_notional),
        "estimated_commission": _text(preview.est_commission),
        "buying_power_after": _text(preview.buying_power_after),
        "executes": preview.executes,
        "warnings": preview.warnings[:5],
    }


def _require_trading(ctx: ToolContext) -> None:
    if ctx.permission is TradePermission.NONE:
        raise ToolFailure(
            "Trading is switched off for this conversation. The user can allow trade proposals in its settings.",
            code="trade_not_permitted",
        )


async def _vet(ctx: ToolContext, account_id: int | None, request: OrderRequest) -> tuple[AccountDetail, OrderPreview]:
    """Preview the order and apply the risk limits; raises when either refuses it."""
    detail = await account_in_world(ctx, account_id)
    preview = await ctx.simulator.orders.preview(ctx.user_id, detail.account.id, request)
    if not preview.accepted:
        raise ToolFailure(
            f"The simulator would reject this order: {preview.reject_reason.replace('_', ' ')}.",
            code=preview.reject_reason or "order_rejected",
            details=dict(preview.reject_details),
        )
    await check_order(ctx, detail.account.id, request, preview, detail)
    return detail, preview


async def _propose(ctx: ToolContext, account_id: int, entries: list[dict[str, Any]], rationale: str) -> int:
    async with ctx.db.write_session() as session:
        proposal = TradeProposal(
            user_id=ctx.user_id,
            account_id=account_id,
            source_type=_SOURCE_TYPES[ctx.source],
            source_id=ctx.source_ref[:64],
            orders=entries,
            rationale=rationale[:2000],
            status="pending",
            world_ts=ctx.as_of,
            expires_at=utcnow() + ctx.proposal_ttl,
        )
        session.add(proposal)
        await session.flush()
        proposal_id = proposal.id
    ctx.proposal_ids.append(proposal_id)
    return proposal_id


async def _carry_out(ctx: ToolContext, account_id: int | None, request: OrderRequest, rationale: str) -> dict[str, Any]:
    _require_trading(ctx)
    account_id = resolve_account_id(ctx, account_id)
    async with ctx.simulator.guard.decision(account_id):
        detail, preview = await _vet(ctx, account_id, request)
        # Counted before the write: when the call is interrupted or times out, the order may exist all the
        # same, and a model that repeats the call must not get around the budget.
        ctx.orders_placed += 1
        try:
            if ctx.permission is TradePermission.PROPOSE:
                proposal_id = await _propose(ctx, account_id, [order_entry(request)], rationale)
            else:
                result = await ctx.simulator.orders.submit(ctx.user_id, account_id, request)
        except AppError:
            ctx.orders_placed -= 1
            raise
    if ctx.permission is TradePermission.PROPOSE:
        return {
            "result": "proposal_created",
            "proposal_id": proposal_id,
            "account_id": detail.account.id,
            "note": "Nothing was traded. The proposal waits for the user's approval.",
            "order": order_entry(request),
            "estimate": _estimate(preview),
        }
    ctx.order_ids.append(result.order.id)
    return {
        "result": "order_submitted",
        "account_id": detail.account.id,
        "order": order_row(result.order),
        "estimate": _estimate(preview),
        "note": "Orders fill when the market next trades; check get_orders for the outcome.",
    }


async def preview_order(ctx: ToolContext, args: OrderArgs) -> dict[str, Any]:
    request = args.to_request(ctx, "")
    detail = await account_in_world(ctx, args.account_id)
    preview = await ctx.simulator.orders.preview(ctx.user_id, detail.account.id, request)
    out: dict[str, Any] = {
        "account_id": detail.account.id,
        "accepted_by_simulator": preview.accepted,
        "reject_reason": preview.reject_reason or None,
        "estimate": _estimate(preview),
        "trade_permission": ctx.permission.value,
    }
    if preview.accepted:
        try:
            await check_order(ctx, detail.account.id, request, preview, detail)
        except RiskViolation as violation:
            out["risk_check"] = {"passed": False, "limit": violation.limit, "message": violation.message}
        else:
            out["risk_check"] = {"passed": True}
    return out


async def place_order(ctx: ToolContext, args: PlaceOrderArgs) -> dict[str, Any]:
    return await _carry_out(ctx, args.account_id, args.to_request(ctx, args.rationale), args.rationale)


class ClosePositionArgs(ToolArgs):
    account_id: int | None = AccountId
    symbol: str = Field(min_length=1, max_length=32)
    rationale: str = Rationale


async def close_position(ctx: ToolContext, args: ClosePositionArgs) -> dict[str, Any]:
    _require_trading(ctx)
    detail = await account_in_world(ctx, args.account_id)
    instrument = await ctx.market.resolve(args.symbol)
    held = next((position.qty for position in detail.positions if position.symbol == instrument.symbol), ZERO)
    if held == ZERO:
        raise ToolFailure(f"There is no open position in {instrument.symbol}.", code="position_not_found")
    request = OrderRequest(
        symbol=instrument.symbol,
        side=Side.SELL if held > ZERO else Side.BUY,
        qty=abs(held),
        reduce_only=True,
        source=ctx.source,
        source_ref=ctx.source_ref[:64],
        note=args.rationale[:_MAX_NOTE_CHARS],
    )
    return await _carry_out(ctx, detail.account.id, request, args.rationale)


class CancelOrderArgs(ToolArgs):
    account_id: int | None = AccountId
    order_id: int = Field(ge=1)


async def cancel_order(ctx: ToolContext, args: CancelOrderArgs) -> dict[str, Any]:
    _require_trading(ctx)
    detail = await account_in_world(ctx, args.account_id)
    account_id = detail.account.id
    found = await ctx.simulator.orders.detail(ctx.user_id, account_id, args.order_id)
    if ctx.permission is TradePermission.PROPOSE:
        proposal_id = await _propose(
            ctx, account_id, [cancel_entry(found.order.id, found.order.symbol)], f"Cancel order {found.order.id}."
        )
        return {
            "result": "proposal_created",
            "proposal_id": proposal_id,
            "account_id": account_id,
            "note": "Nothing was canceled. The proposal waits for the user's approval.",
        }
    order = await ctx.simulator.orders.cancel(ctx.user_id, account_id, args.order_id)
    return {"result": "order_cancelled", "account_id": account_id, "order": order_row(order)}


TRADE_TOOLS: Final[tuple[ToolDef, ...]] = (
    ToolDef(
        "preview_order",
        "Estimate an order without placing it: expected price, cost, buying power afterwards, whether the "
        "simulator and the risk limits would accept it.",
        OrderArgs,
        preview_order,
        "trade",
    ),
    ToolDef(
        "place_order",
        "Place one order (or, when trades need the user's approval, create a trade proposal). Exactly one of "
        "quantity and notional. The order is checked against the account's rules and the risk limits first.",
        PlaceOrderArgs,
        place_order,
        "trade",
        effect="write",
    ),
    ToolDef(
        "close_position",
        "Flatten the whole position in one symbol with a market order (or propose it). The exits attached to its "
        "entry end with it; other open orders for the symbol stay until they are canceled.",
        ClosePositionArgs,
        close_position,
        "trade",
        effect="write",
    ),
    ToolDef(
        "cancel_order",
        "Cancel a working order (or propose the cancellation).",
        CancelOrderArgs,
        cancel_order,
        "trade",
        effect="write",
    ),
)
