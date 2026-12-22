"""Trading on a paper account: orders, positions, executions, the cash ledger and round trips."""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import PageParams, Pagination, id_page, principal_with_scope, rate_limit_user, require_scope
from app.api.routers.worlds import Sim
from app.api.schemas.common import Page
from app.api.schemas.sim import (
    CanceledOut,
    ClosePositionIn,
    FillOut,
    LedgerEntryOut,
    OrderDetailOut,
    OrderEventOut,
    OrderIn,
    OrderLegOut,
    OrderOut,
    OrderPreviewOut,
    OrderReplaceIn,
    TradeOut,
)
from app.core.errors import AppError
from app.db.models import User
from app.db.models.sim import Order
from app.engine.types import BracketLeg, OrderRequest, OrderType, Side, TimeInForce, TrailSpec
from app.identity.service import Principal
from app.sim.orders import OrderReplace, OrderResult

__all__ = ["order_out", "order_request", "order_source", "router"]

router = APIRouter(prefix="/accounts/{account_id}", tags=["trading"])

LedgerKind = Literal[
    "deposit", "withdrawal", "trade", "commission", "dividend", "interest", "borrow_fee", "adjustment", "reset"
]
Symbol = Annotated[str, Query(min_length=1, max_length=32)]
#: The user's preference (``PATCH /auth/me``) for the remarks in the preview of an order; on unless it is false.
REMARKS_PREFERENCE: Final = "order_remarks"


def order_request(body: OrderIn, *, source: str) -> OrderRequest:
    """The engine request for a submitted order. ``source`` is ``user`` (browser) or ``api`` (token)."""
    bracket = body.bracket
    stop_loss = take_profit = trailing_stop = None
    if bracket is not None:
        if bracket.stop_loss is not None:
            stop_loss = BracketLeg(price=bracket.stop_loss.price, pct=bracket.stop_loss.pct)
        if bracket.take_profit is not None:
            take_profit = BracketLeg(price=bracket.take_profit.price, pct=bracket.take_profit.pct)
        if bracket.trailing_stop is not None:
            trailing_stop = TrailSpec(amount=bracket.trailing_stop.amount, percent=bracket.trailing_stop.percent)
    return OrderRequest(
        symbol=body.symbol,
        side=Side(body.side),
        type=OrderType(body.type),
        qty=body.qty,
        notional=body.notional,
        limit_price=body.limit_price,
        stop_price=body.stop_price,
        trail_amount=body.trail_amount,
        trail_percent=body.trail_percent,
        tif=TimeInForce(body.tif),
        reduce_only=body.reduce_only,
        client_order_id=body.client_order_id,
        source=source,
        note=body.note,
        stop_loss=stop_loss,
        take_profit=take_profit,
        trailing_stop=trailing_stop,
    )


def order_out(result: OrderResult) -> OrderOut:
    return _order_out(result.order, result.legs)


def _order_out(order: Order, legs: list[Order]) -> OrderOut:
    return OrderOut(
        **OrderLegOut.model_validate(order).model_dump(), legs=[OrderLegOut.model_validate(leg) for leg in legs]
    )


def order_source(principal: Principal) -> str:
    """Who trades: the user (browser), or a script with one of their API tokens."""
    return "api" if principal.method == "token" else "user"


def _offset(page: PageParams) -> int:
    position: Any = page.position
    if position is None:
        return 0
    if isinstance(position, bool) or not isinstance(position, int) or position < 0:
        raise AppError("The cursor is not valid.", code="invalid_cursor")
    return position


# --- orders -----------------------------------------------------------------------------------------


@router.post("/orders/preview", response_model=OrderPreviewOut, dependencies=[Depends(rate_limit_user("write"))])
async def preview_order(
    account_id: int, body: OrderIn, principal: Annotated[Principal, principal_with_scope("read")], sim: Sim
) -> OrderPreviewOut:
    """Validate an order and estimate its price, fee and effect on cash and buying power. Nothing is stored.

    A would-be rejection answers 200 with `accepted: false` and the simulator's `reject_reason`. On accounts of a
    competition with a largest position, `position_limit` says what it leaves. `remarks` are facts about the account
    that bear on an acceptable order; the preference `order_remarks: false` switches them off.
    """
    user = principal.user
    with_remarks = user.settings.get(REMARKS_PREFERENCE) is not False
    request = order_request(body, source=order_source(principal))
    preview = await sim.orders.preview(user.id, account_id, request, with_remarks=with_remarks)
    return OrderPreviewOut.model_validate(preview)


@router.post(
    "/orders",
    response_model=OrderOut,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"model": OrderOut, "description": "The order of an earlier request with this client_order_id."}},
    dependencies=[Depends(rate_limit_user("write"))],
)
async def submit_order(
    account_id: int,
    body: OrderIn,
    principal: Annotated[Principal, principal_with_scope("trade")],
    sim: Sim,
    response: Response,
) -> OrderOut:
    """Submit an order, optionally with bracket legs.

    Nothing fills at submission: live orders fill on the next quote, replay orders on the next bar. A
    rejected order answers 422 with the simulator's reject reason as `error.code` and is stored with
    status `rejected`. Repeating a `client_order_id` answers 200 with the original order.
    """
    result = await sim.orders.submit(principal.user.id, account_id, order_request(body, source=order_source(principal)))
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return order_out(result)


@router.get("/orders", response_model=Page[OrderOut])
async def list_orders(
    account_id: int,
    user: Annotated[User, require_scope("read")],
    sim: Sim,
    page: Pagination,
    status_: Annotated[Literal["open", "closed", "all"], Query(alias="status")] = "all",
    symbol: Symbol | None = None,
) -> Page[OrderOut]:
    """Orders, newest first. Bracket legs are listed as orders of their own (`parent_order_id`)."""
    rows, next_id = await sim.orders.list(
        user.id, account_id, status=status_, symbol=symbol, limit=page.limit, before_id=page.before_id
    )
    return id_page([_order_out(row, []) for row in rows], next_id)


@router.delete("/orders", response_model=CanceledOut)
async def cancel_all_orders(
    account_id: int,
    user: Annotated[User, require_scope("trade")],
    sim: Sim,
    symbol: Symbol | None = None,
) -> CanceledOut:
    """Cancel every open order of the account (or only those on `symbol`)."""
    return CanceledOut(canceled=await sim.orders.cancel_all(user.id, account_id, symbol=symbol))


@router.get("/orders/{order_id}", response_model=OrderDetailOut)
async def get_order(
    account_id: int, order_id: int, user: Annotated[User, require_scope("read")], sim: Sim
) -> OrderDetailOut:
    """One order with its bracket legs, its event history and its executions."""
    detail = await sim.orders.detail(user.id, account_id, order_id)
    return OrderDetailOut(
        **_order_out(detail.order, detail.legs).model_dump(),
        events=[OrderEventOut.model_validate(event) for event in detail.events],
        fills=[FillOut.model_validate(fill) for fill in detail.fills],
    )


@router.patch("/orders/{order_id}", response_model=OrderOut, dependencies=[Depends(rate_limit_user("write"))])
async def replace_order(
    account_id: int,
    order_id: int,
    body: OrderReplaceIn,
    principal: Annotated[Principal, principal_with_scope("trade")],
    sim: Sim,
) -> OrderOut:
    """Change the quantity or prices of a working order. The order keeps its id."""
    row = await sim.orders.replace(
        principal.user.id,
        account_id,
        order_id,
        OrderReplace(
            qty=body.qty,
            limit_price=body.limit_price,
            stop_price=body.stop_price,
            trail_amount=body.trail_amount,
            trail_percent=body.trail_percent,
        ),
        source=order_source(principal),
    )
    return _order_out(row, [])


@router.delete("/orders/{order_id}", response_model=OrderOut)
async def cancel_order(
    account_id: int, order_id: int, user: Annotated[User, require_scope("trade")], sim: Sim
) -> OrderOut:
    """Cancel an open order (and with it the bracket legs that wait for it)."""
    return _order_out(await sim.orders.cancel(user.id, account_id, order_id), [])


# --- positions --------------------------------------------------------------------------------------


@router.post(
    "/positions/{symbol}/close",
    response_model=OrderOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def close_position(
    account_id: int,
    symbol: str,
    principal: Annotated[Principal, principal_with_scope("trade")],
    sim: Sim,
    body: ClosePositionIn | None = None,
) -> OrderOut:
    """Flatten a position (or part of it) with a reduce-only market order.

    Closing the whole position first cancels the other open orders on the symbol.
    """
    result = await sim.orders.close_position(
        principal.user.id,
        account_id,
        symbol,
        qty=None if body is None else body.qty,
        source=order_source(principal),
        note="" if body is None else body.note,
    )
    return order_out(result)


# --- history ----------------------------------------------------------------------------------------


@router.get("/fills", response_model=Page[FillOut])
async def list_fills(
    account_id: int,
    user: Annotated[User, require_scope("read")],
    sim: Sim,
    page: Pagination,
    symbol: Symbol | None = None,
) -> Page[FillOut]:
    """Executions, newest first."""
    rows, next_id = await sim.orders.fills(
        user.id, account_id, symbol=symbol, limit=page.limit, before_id=page.before_id
    )
    return id_page([FillOut.model_validate(row) for row in rows], next_id)


@router.get("/ledger", response_model=Page[LedgerEntryOut])
async def list_ledger(
    account_id: int,
    user: Annotated[User, require_scope("read")],
    sim: Sim,
    page: Pagination,
    kind: Annotated[LedgerKind | None, Query()] = None,
) -> Page[LedgerEntryOut]:
    """The cash ledger, newest first. `balance_after` of the newest entry is the account's cash."""
    rows, next_id = await sim.orders.ledger(user.id, account_id, kind=kind, limit=page.limit, before_id=page.before_id)
    return id_page([LedgerEntryOut.model_validate(row) for row in rows], next_id)


@router.get("/trades", response_model=Page[TradeOut])
async def list_trades(
    account_id: int,
    user: Annotated[User, require_scope("read")],
    sim: Sim,
    page: Pagination,
    symbol: Symbol | None = None,
) -> Page[TradeOut]:
    """Round trips reconstructed from the executions, most recently opened first."""
    trips = await sim.orders.trades(user.id, account_id, symbol=symbol)
    offset = _offset(page)
    window = trips[offset : offset + page.limit]
    following = offset + page.limit
    return id_page([TradeOut.model_validate(trip) for trip in window], following if following < len(trips) else None)
