"""How the services reach one account: tenant check, world view, prices, and the mutation protocol.

Every user-facing account mutation follows the same steps:

1. read the account (another user's account answers 404) and its world;
2. load the prices the engine needs — I/O that happens *before* the account guard is taken;
3. take the guard, run ONE short write transaction (load, engine call, persist), commit;
4. publish events and notices.

In a replay world steps 2 and 3 run under the world's clock lock, so the world cannot move between
reading prices and committing.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.models.sim import LIVE_WORLD_ID, Account, Competition, Position, World
from app.db.models.sim import Order as OrderRow
from app.engine.types import OPEN_STATUSES
from app.sim.deps import SimDeps
from app.sim.events import publish_persisted
from app.sim.hidden import account_visible, is_hidden_account
from app.sim.mapping import Persisted
from app.sim.market_view import WorldMarket
from app.sim.worlds import WorldView, build_view

__all__ = ["AccountContext", "account_row", "announce", "market_for", "mutation", "open_account", "world_view"]

log = logging.getLogger(__name__)

_OPEN_STATUS_VALUES = tuple(status.value for status in OPEN_STATUSES)
_NOTICE_TITLES = {
    "margin_call": "Margin call",
    "liquidation": "Forced liquidation",
    "blown_up": "Account deficit written off",
}


@dataclass(slots=True)
class AccountContext:
    """An account together with the market it trades in, read before a mutation or for a view."""

    account: Account
    world: WorldView
    market: WorldMarket
    #: Symbols of the positions and open orders at the time of reading.
    symbols: set[str] = field(default_factory=set)
    #: Valuation prices of those symbols (and of any extra symbols asked for).
    marks: dict[str, Decimal] = field(default_factory=dict)
    #: The competition the account takes part in; its rules decide which orders are accepted.
    competition: Competition | None = None


def market_for(deps: SimDeps, view: WorldView) -> WorldMarket:
    return WorldMarket(deps.market_data, view, benchmark_symbol=deps.settings().benchmark_symbol)


async def account_row(session: AsyncSession, user_id: int | None, account_id: int) -> Account:
    """The account if it belongs to ``user_id`` (``None`` = the system); 404 otherwise."""
    account = await session.get(Account, account_id)
    if (
        account is None
        or (user_id is not None and account.user_id != user_id)
        or not await account_visible(session, account_id, account.world_id)
    ):
        raise NotFound("Account not found.", code="account_not_found")
    return account


async def world_view(deps: SimDeps, session: AsyncSession, world_id: int) -> WorldView:
    world = await session.get(World, world_id)
    if world is None:
        raise NotFound("World not found.", code="world_not_found")
    return build_view(world, deps.market_data, deps.clock())


async def account_symbols(session: AsyncSession, account_id: int) -> set[str]:
    held = await session.scalars(select(Position.symbol).where(Position.account_id == account_id))
    working = await session.scalars(
        select(OrderRow.symbol)
        .where(OrderRow.account_id == account_id, OrderRow.status.in_(_OPEN_STATUS_VALUES))
        .distinct()
    )
    return set(held) | set(working)


async def open_account(
    deps: SimDeps,
    user_id: int | None,
    account_id: int,
    *,
    extra_symbols: Iterable[str] = (),
    with_marks: bool = True,
) -> AccountContext:
    """Read the account, its world and the prices of its holdings (no lock, no write)."""
    async with deps.db.read_session() as session:
        account = await account_row(session, user_id, account_id)
        view = await world_view(deps, session, account.world_id)
        symbols = await account_symbols(session, account_id)
        competition = None if account.competition_id is None else await session.get(Competition, account.competition_id)
    market = market_for(deps, view)
    marks: dict[str, Decimal] = {}
    wanted = symbols | set(extra_symbols)
    if with_marks and wanted:
        marks = await market.marks(wanted)
    if with_marks and competition is not None and competition.closing_prices is not None:
        # The books of the competition are closed at these prices; the market goes on without them.
        marks |= {symbol: Decimal(price) for symbol, price in competition.closing_prices.items() if symbol in wanted}
    return AccountContext(
        account=account, world=view, market=market, symbols=symbols, marks=marks, competition=competition
    )


@contextlib.asynccontextmanager
async def mutation(
    deps: SimDeps,
    user_id: int | None,
    account_id: int,
    *,
    prepare: Callable[[AccountContext], Awaitable[None]] | None = None,
) -> AsyncIterator[AccountContext]:
    """Hold what an account mutation needs and yield the freshly read context.

    ``prepare`` runs after the context was read and before the account guard is taken: the place for
    further market data reads (a new order's instrument and reference price). Inside the block the
    caller opens one write transaction, re-loads the account with :func:`app.sim.mapping.load_state`
    and persists the engine's effects.
    """
    async with deps.db.read_session() as session:
        world_id = (await account_row(session, user_id, account_id)).world_id
    async with contextlib.AsyncExitStack() as stack:
        if world_id != LIVE_WORLD_ID:
            await stack.enter_async_context(deps.guard.clock(world_id))
        context = await open_account(deps, user_id, account_id)
        if prepare is not None:
            await prepare(context)
        async with deps.guard.account(account_id):
            if context.world.is_live:
                # Time has passed since the context was read: a quote fetched meanwhile was observed before
                # this mutation and must not count as newer than it.
                now = deps.clock()
                last_session = context.market.calendar.last_completed_session(now)
                context.world = dataclasses.replace(context.world, now=now, last_session=last_session)
            yield context


async def announce(deps: SimDeps, persisted: Persisted) -> None:
    """After the commit: publish the events of a mutation and deliver the engine's notices."""
    if persisted.empty or is_hidden_account(persisted.account_id):
        return
    publish_persisted(deps.bus, persisted)
    if deps.notify is None:
        return
    for kind, text in persisted.notices:
        title = _NOTICE_TITLES.get(kind, kind.replace("_", " "))
        try:
            async with deps.db.read_session() as session:
                account = await account_row(session, persisted.user_id, persisted.account_id)
            await deps.notify(persisted.user_id, kind, f"{title}: {account.name}", text, persisted.account_id)
        except Exception:
            log.exception("could not deliver the %s notice of account %s", kind, persisted.account_id)
