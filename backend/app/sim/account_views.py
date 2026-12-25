"""Accounts as they are shown: any number of a user's accounts with their valuation, read with a constant number of
statements.

The books are read once, in one transaction, and that state is valued at the prices visible in its world at that
moment. A page that follows a playing world reads its accounts after every session, so this path is kept short;
mutations load an account with :func:`app.sim.mapping.load_state` instead.
"""

from __future__ import annotations

import dataclasses
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import ColumnElement, bindparam, func, select

from app.core.errors import NotFound
from app.core.money import money
from app.db.models.sim import Account, Competition, CompetitionMember, EquitySnapshot, Position, World
from app.db.models.sim import Order as OrderRow
from app.engine import book
from app.engine.types import OPEN_STATUSES, AccountSettings, AccountState, Valuation
from app.sim.access import market_for
from app.sim.competition_rules import prices_at_end
from app.sim.deps import SimDeps
from app.sim.hidden import is_hidden_account, known_accounts, world_visible
from app.sim.mapping import (
    AutomationClaim,
    PaidAhead,
    account_state,
    automation_claim,
    ex_dividend,
    paid_ahead,
    still_contained,
)
from app.sim.price_kind import Standstill, standstill
from app.sim.worlds import WorldView, build_view

__all__ = ["AccountDetail", "PositionView", "account_details", "one_account", "position_views", "user_accounts"]

# Made once: to build a statement takes longer than to run it.
_ACCOUNTS: Final = (
    select(
        Account,
        World,
        Competition.end_at,
        Competition.rules,
        Competition.closing_prices,
        CompetitionMember.withdrawn_at,
    )
    .join(World, World.id == Account.world_id)
    .outerjoin(Competition, Competition.id == Account.competition_id)
    .outerjoin(CompetitionMember, CompetitionMember.account_id == Account.id)
    .order_by(Account.id)
)
_POSITIONS: Final = (
    select(Position)
    .where(Position.account_id.in_(bindparam("accounts", expanding=True)))
    .order_by(Position.account_id, Position.instrument_id)
)
_OPEN_ORDERS: Final = (
    select(OrderRow)
    .where(
        OrderRow.account_id.in_(bindparam("accounts", expanding=True)),
        OrderRow.status.in_([status.value for status in OPEN_STATUSES]),
    )
    .order_by(OrderRow.id)
)


@dataclass(frozen=True, slots=True)
class PositionView:
    symbol: str
    #: Signed: positive long, negative short.
    qty: Decimal
    cost_basis: Decimal
    avg_cost: Decimal
    #: Valuation price; ``None`` when no price is visible (the position is then valued at cost).
    mark: Decimal | None
    market_value: Decimal
    unrealized_pnl: Decimal
    realized_pnl: Decimal
    opened_ts: datetime
    #: A dividend that is on the balance (negative for a short position) while quotes still contain it, until the share
    #: trades without it; ``mark`` does not. ``None`` when there is none.
    dividend_ahead: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AccountDetail:
    account: Account
    world: WorldView
    #: Cash, equity, buying power, reservations and margin requirements from the engine.
    valuation: Valuation
    positions: list[PositionView]
    settings: AccountSettings
    automation: AutomationClaim | None
    open_orders: int
    #: Set while the account stands still; the valuation is then the last stored one.
    still: Standstill | None = None

    @property
    def net_pnl(self) -> Decimal:
        """Everything gained or lost since inception: equity minus the money paid in."""
        return self.valuation.equity - self.account.net_deposits

    @property
    def total_return(self) -> float | None:
        """Simple return on the money paid in (the time-weighted figure is in the performance report)."""
        paid_in = self.account.net_deposits
        return None if paid_in <= 0 else float(self.net_pnl / paid_in)

    @property
    def in_margin_call(self) -> bool:
        return self.account.margin_call_since_ts is not None


@dataclass(frozen=True, slots=True)
class _Books:
    """One account as it was read."""

    account: Account
    world: WorldView
    state: AccountState
    #: Prices of the latest snapshot, for the time in which the account stands still and after its competition.
    stored_marks: dict[str, Decimal]
    #: When the account's competition ends, and the prices that count from then on.
    end_at: datetime | None
    at_end: dict[str, Decimal]


def position_views(
    state: AccountState, marks: dict[str, Decimal], ahead: Mapping[str, PaidAhead] | None = None
) -> list[PositionView]:
    """The positions at ``marks``, which are without the dividends that were booked ``ahead`` of their session."""
    views: list[PositionView] = []
    for position in sorted(state.positions.values(), key=lambda item: item.symbol):
        mark = marks.get(position.symbol)
        dividend = (ahead or {}).get(position.symbol)
        price = mark if mark is not None and mark > 0 else position.avg_cost
        value = money(abs(position.qty) * price)
        signed_value = value if position.qty > 0 else -value
        unrealized = value - position.cost_basis if position.qty > 0 else position.cost_basis - value
        views.append(
            PositionView(
                symbol=position.symbol,
                qty=position.qty,
                cost_basis=position.cost_basis,
                avg_cost=position.avg_cost,
                mark=mark if mark is not None and mark > 0 else None,
                market_value=signed_value,
                unrealized_pnl=unrealized,
                realized_pnl=position.realized_pnl,
                opened_ts=position.opened_ts,
                dividend_ahead=None if dividend is None else dividend.amount,
            )
        )
    return views


async def _read(deps: SimDeps, conditions: Sequence[ColumnElement[bool]]) -> list[_Books]:
    """The accounts that meet ``conditions`` and may be known here, oldest first."""
    async with deps.db.read_session() as session:
        rows = [
            row
            for row in await session.execute(_ACCOUNTS.where(*conditions))
            if is_hidden_account(row.Account.id) or world_visible(row.World)
        ]
        if not rows:
            return []
        ids = {"accounts": [row.Account.id for row in rows]}
        positions: defaultdict[int, list[Position]] = defaultdict(list)
        for position in await session.scalars(_POSITIONS, ids):
            positions[position.account_id].append(position)
        orders: defaultdict[int, list[OrderRow]] = defaultdict(list)
        for order in await session.scalars(_OPEN_ORDERS, ids):
            orders[order.account_id].append(order)
    now = deps.clock()
    worlds = {row.World.id: row.World for row in rows}
    views = {world_id: build_view(world, deps.market_data, now) for world_id, world in worlds.items()}
    return [
        _Books(
            account=account,
            world=views[account.world_id],
            state=account_state(account, positions[account.id], orders[account.id]),
            stored_marks={row.symbol: row.last_price for row in positions[account.id] if row.last_price is not None},
            end_at=end_at,
            at_end={} if withdrawn_at is not None else prices_at_end(rules or {}, closing),
        )
        for account, _world, end_at, rules, closing, withdrawn_at in rows
    ]


async def _last_valued(deps: SimDeps, account_ids: Iterable[int]) -> dict[int, datetime]:
    """When each account was last valued; accounts that never were are missing."""
    async with deps.db.read_session() as session:
        rows = await session.execute(
            select(EquitySnapshot.account_id, func.max(EquitySnapshot.ts))
            .where(EquitySnapshot.account_id.in_(list(account_ids)))
            .group_by(EquitySnapshot.account_id)
        )
        return {account_id: latest for account_id, latest in rows if latest is not None}


async def account_details(deps: SimDeps, *conditions: ColumnElement[bool]) -> list[AccountDetail]:
    """The accounts that meet ``conditions`` with their valuation, oldest first. The caller names the user.

    The prices of a world are asked for once, for all its accounts together. An account that stands still is valued
    at the prices of its latest snapshot.
    """
    while True:
        splits_told = deps.market_data.splits_told
        books = await _read(deps, conditions)
        bound = any(item.account.price_kind is not None for item in books)
        # Whoever is bound to a kind of prices has to know which one there is.
        mode = await deps.market_data.ready() if bound else deps.market_data.mode
        # A competition has closed its books for good: nothing that happens in the market touches them any more.
        settled = {
            item.account.id
            for item in books
            if item.account.competition_id is not None and item.account.status == "closed"
        }
        still = {
            item.account.id: reason
            for item in books
            if item.account.id not in settled and (reason := standstill(item.account.price_kind, mode)) is not None
        }
        worlds: dict[int, WorldView] = {}
        wanted: defaultdict[int, set[str]] = defaultdict(set)
        for item in books:
            if item.account.id not in still.keys() | settled and item.state.positions:
                worlds[item.world.id] = item.world
                wanted[item.world.id] |= item.state.positions.keys()
        marks = {
            world_id: await market_for(deps, view, at_once=True).marks_and_times(wanted[world_id])
            for world_id, view in worlds.items()
        }
        # The prices may have changed their kind while they were read, or count new shares of a split just told.
        if not marks or (splits_told == deps.market_data.splits_told and not (bound and deps.market_data.mode != mode)):
            break
    if still:
        valued = await _last_valued(deps, still)
        still = {key: dataclasses.replace(reason, as_of=valued.get(key)) for key, reason in still.items()}

    def detail(item: _Books) -> AccountDetail:
        prices, ahead = item.stored_marks, dict[str, PaidAhead]()
        if item.account.id not in still.keys() | settled:
            latest, made = marks.get(item.world.id, ({}, {}))
            ahead = still_contained(paid_ahead(item.account.settings), made)
            on_books = item.world.on_books(item.account.id, latest, item.end_at)
            prices = ex_dividend(on_books, item.state.positions, ahead, made)
        if item.at_end:
            # The books of an ended competition are closed at its prices; the market goes on without them.
            prices, ahead = prices | item.at_end, {}
        return _detail(item, prices, ahead, still.get(item.account.id))

    return [detail(item) for item in books]


def _detail(
    item: _Books, marks: dict[str, Decimal], ahead: Mapping[str, PaidAhead], still: Standstill | None
) -> AccountDetail:
    state = item.state
    return AccountDetail(
        account=item.account,
        world=item.world,
        valuation=book.valuation(state, marks),
        positions=position_views(state, marks, ahead),
        settings=state.settings,
        automation=automation_claim(item.account.settings),
        open_orders=len(state.orders),
        still=still,
    )


async def one_account(deps: SimDeps, user_id: int | None, account_id: int) -> AccountDetail:
    """One account of ``user_id`` (``None`` = the system); 404 for everybody else's."""
    conditions = [Account.id == account_id]
    if user_id is not None:
        conditions.append(Account.user_id == user_id)
    details = await account_details(deps, *conditions)
    if not details:
        raise NotFound("Account not found.", code="account_not_found")
    return details[0]


async def user_accounts(
    deps: SimDeps, user_id: int, *, world_id: int | None, include_closed: bool
) -> list[AccountDetail]:
    """The accounts of ``user_id``, those in hidden worlds excepted."""
    conditions = [Account.user_id == user_id, known_accounts()]
    if world_id is not None:
        conditions.append(Account.world_id == world_id)
    if not include_closed:
        conditions.append(Account.status == "active")
    return await account_details(deps, *conditions)
