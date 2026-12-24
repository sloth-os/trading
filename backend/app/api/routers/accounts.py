"""Paper accounts: creation, valuation, funding, reset, positions and analytics."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import rate_limit_user, require_scope
from app.api.routers.leaderboard import Board
from app.api.routers.worlds import Sim
from app.api.schemas.common import Page
from app.api.schemas.sim import (
    AccountCreateIn,
    AccountDetailOut,
    AccountOut,
    AccountUpdateIn,
    AutomationOut,
    BenchmarkOut,
    CashIn,
    EquityCurveOut,
    EquityPointOut,
    HabitsOut,
    LargestPositionOut,
    MetricsOut,
    PerformanceOut,
    PositionOut,
    ResetIn,
    StandstillOut,
    TradeStatsOut,
)
from app.db.models import User
from app.sim.accounts import AccountCreate, AccountDetail, AccountUpdate
from app.sim.habits import MIN_OBSERVATIONS
from app.sim.price_kind import Standstill

__all__ = ["account_detail_out", "account_out", "router", "standstill_out"]

router = APIRouter(prefix="/accounts", tags=["accounts"])

EquityRange = Literal["1d", "1w", "1m", "3m", "6m", "ytd", "1y", "all"]


def standstill_out(still: Standstill | None) -> StandstillOut | None:
    if still is None:
        return None
    return StandstillOut(kind=still.kind, current=still.current, as_of_ts=still.as_of, message=still.message)


def account_out(detail: AccountDetail) -> AccountOut:
    account, valuation = detail.account, detail.valuation
    automation = detail.automation
    return AccountOut(
        id=account.id,
        world_id=account.world_id,
        world_kind="live" if detail.world.is_live else "replay",
        world_now_ts=detail.world.now,
        name=account.name,
        kind=account.kind,
        currency=account.currency,
        status=account.status,
        is_public=account.is_public,
        competition_id=account.competition_id,
        starting_cash=account.starting_cash,
        net_deposits=account.net_deposits,
        cash=valuation.cash,
        equity=valuation.equity,
        buying_power=valuation.buying_power,
        reserved=valuation.reserved,
        long_value=valuation.long_value,
        short_value=valuation.short_value,
        unrealized_pnl=valuation.unrealized_pnl,
        realized_pnl=account.realized_pnl,
        fees_paid=account.fees_paid,
        dividends=account.dividends,
        financing=account.financing,
        net_pnl=detail.net_pnl,
        total_return=detail.total_return,
        initial_requirement=valuation.initial_requirement,
        maintenance_requirement=valuation.maintenance_requirement,
        margin_call=valuation.margin_call or detail.in_margin_call,
        margin_call_since_ts=account.margin_call_since_ts,
        stale_symbols=list(valuation.stale_symbols),
        open_orders=detail.open_orders,
        positions_count=len(detail.positions),
        reset_count=account.reset_count,
        blown_up_count=account.blown_up_count,
        settings=detail.settings.to_dict(),
        automation=None if automation is None else AutomationOut(kind=automation.kind, ref_id=str(automation.ref_id)),
        price_kind=account.price_kind,
        standstill=standstill_out(detail.still),
        created_at=account.created_at,
    )


def account_detail_out(detail: AccountDetail) -> AccountDetailOut:
    return AccountDetailOut(
        **account_out(detail).model_dump(),
        positions=[PositionOut.model_validate(position) for position in detail.positions],
    )


@router.get("", response_model=Page[AccountOut])
async def list_accounts(
    user: Annotated[User, require_scope("read")],
    sim: Sim,
    world_id: Annotated[int | None, Query(description="Only accounts of this world.")] = None,
    include_closed: Annotated[bool, Query()] = False,
) -> Page[AccountOut]:
    """The caller's accounts with their current valuation, oldest first."""
    details = await sim.accounts.list(user.id, world_id=world_id, include_closed=include_closed)
    return Page[AccountOut](items=[account_out(detail) for detail in details])


@router.post(
    "",
    response_model=AccountDetailOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def create_account(
    body: AccountCreateIn, user: Annotated[User, require_scope("trade")], sim: Sim, board: Board
) -> AccountDetailOut:
    """Open a paper account in the live world or in one of the caller's replay worlds."""
    detail = await sim.accounts.create(
        user.id,
        AccountCreate(
            name=body.name,
            world_id=body.world_id,
            kind=body.kind,
            starting_cash=body.starting_cash,
            settings=body.settings,
            is_public=body.is_public,
        ),
    )
    if detail.account.is_public:
        board.invalidate()
    return account_detail_out(detail)


@router.get("/{account_id}", response_model=AccountDetailOut)
async def get_account(account_id: int, user: Annotated[User, require_scope("read")], sim: Sim) -> AccountDetailOut:
    """Cash, equity, buying power, margin state, profit and loss, and the open positions."""
    return account_detail_out(await sim.accounts.detail(user.id, account_id))


@router.patch("/{account_id}", response_model=AccountDetailOut)
async def update_account(
    account_id: int, body: AccountUpdateIn, user: Annotated[User, require_scope("trade")], sim: Sim, board: Board
) -> AccountDetailOut:
    """Rename the account, change its trading rules, or opt in to / out of the public leaderboard."""
    detail = await sim.accounts.update(
        user.id, account_id, AccountUpdate(name=body.name, settings=body.settings, is_public=body.is_public)
    )
    if body.is_public is not None or body.name is not None:
        board.invalidate()
    return account_detail_out(detail)


@router.delete("/{account_id}", response_model=AccountDetailOut)
async def close_account(
    account_id: int, user: Annotated[User, require_scope("trade")], sim: Sim, board: Board
) -> AccountDetailOut:
    """Close the account: open orders are cancelled and the books are frozen (history stays readable)."""
    detail = await sim.accounts.close(user.id, account_id)
    board.invalidate()
    return account_detail_out(detail)


@router.post("/{account_id}/reset", response_model=AccountDetailOut, dependencies=[Depends(rate_limit_user("write"))])
async def reset_account(
    account_id: int,
    user: Annotated[User, require_scope("trade")],
    sim: Sim,
    board: Board,
    body: ResetIn | None = None,
) -> AccountDetailOut:
    """Start over: orders, fills, positions, ledger and equity history are erased; the reset is counted."""
    detail = await sim.accounts.reset(user.id, account_id, starting_cash=None if body is None else body.starting_cash)
    if detail.account.is_public:
        board.invalidate()
    return account_detail_out(detail)


@router.post("/{account_id}/cash", response_model=AccountDetailOut, dependencies=[Depends(rate_limit_user("write"))])
async def move_account_cash(
    account_id: int, body: CashIn, user: Annotated[User, require_scope("trade")], sim: Sim
) -> AccountDetailOut:
    """Deposit or withdraw virtual cash. Time-weighted performance is not affected by either.

    A public account that holds shares is paid only while the exchanges are open and its shares have prices of the
    session (409 `market_closed`).
    """
    if body.action == "deposit":
        detail = await sim.accounts.deposit(user.id, account_id, body.amount, body.memo)
    else:
        detail = await sim.accounts.withdraw(user.id, account_id, body.amount, body.memo)
    return account_detail_out(detail)


@router.get("/{account_id}/positions", response_model=list[PositionOut])
async def list_positions(account_id: int, user: Annotated[User, require_scope("read")], sim: Sim) -> list[PositionOut]:
    """Open positions marked at the latest price visible in the account's world."""
    return [PositionOut.model_validate(position) for position in await sim.accounts.positions(user.id, account_id)]


@router.get("/{account_id}/equity", response_model=EquityCurveOut)
async def get_equity_curve(
    account_id: int,
    user: Annotated[User, require_scope("read")],
    sim: Sim,
    range_: Annotated[EquityRange, Query(alias="range")] = "all",
) -> EquityCurveOut:
    """The equity curve, oldest first: end-of-day points, plus intraday ones for `1d` and `1w`."""
    rows = await sim.accounts.equity(user.id, account_id, range_=range_)
    return EquityCurveOut(
        account_id=account_id, range=range_, points=[EquityPointOut.model_validate(row) for row in rows]
    )


@router.get("/{account_id}/habits", response_model=HabitsOut, dependencies=[Depends(rate_limit_user("expensive"))])
async def get_habits(account_id: int, user: Annotated[User, require_scope("read")], sim: Sim) -> HabitsOut:
    """How the account trades: largest position, turnover and costs, holding times of winners and losers, and the share
    of each that was realized. From the newest 5,000 executions; for the owner only."""
    found = await sim.accounts.habits(user.id, account_id)
    return HabitsOut(
        account_id=account_id,
        minimum=MIN_OBSERVATIONS,
        since_ts=found.since,
        largest=None if found.largest is None else LargestPositionOut.model_validate(found.largest),
        **{
            name: getattr(found, name)
            for name in HabitsOut.model_fields
            if name not in {"account_id", "minimum", "since_ts", "largest"}
        },
    )


@router.get(
    "/{account_id}/performance",
    response_model=PerformanceOut,
    dependencies=[Depends(rate_limit_user("expensive"))],
)
async def get_performance(account_id: int, user: Annotated[User, require_scope("read")], sim: Sim) -> PerformanceOut:
    """Time-weighted return, risk metrics and trade statistics with the world's benchmark alongside."""
    report = await sim.accounts.performance(user.id, account_id)
    benchmark = report.benchmark
    return PerformanceOut(
        account_id=account_id,
        start_ts=report.start,
        end_ts=report.end,
        start_equity=report.start_equity,
        end_equity=report.end_equity,
        net_flow=report.net_flow,
        metrics=MetricsOut.model_validate(report.metrics),
        trades=TradeStatsOut.model_validate(report.trades),
        benchmark=None
        if benchmark is None
        else BenchmarkOut(
            symbol=benchmark.symbol,
            metrics=MetricsOut.model_validate(benchmark.metrics),
            excess_return=benchmark.excess_return,
            beta=benchmark.beta,
            correlation=benchmark.correlation,
            curve=benchmark.curve,
        ),
        timestamps=report.timestamps,
        curve=report.curve,
    )
