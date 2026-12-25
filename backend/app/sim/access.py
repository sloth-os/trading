"""How the services reach one account: tenant check, world view, prices, and the mutation protocol.

An account that stands still (:mod:`app.sim.price_kind`) is shown at the prices of its latest snapshot and refuses
every mutation but those that end it.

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
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.models.sim import LIVE_WORLD_ID, Account, Competition, CompetitionMember, EquitySnapshot, Position, World
from app.db.models.sim import Order as OrderRow
from app.engine.types import OPEN_STATUSES
from app.sim.competition_rules import prices_at_end
from app.sim.deps import SimDeps
from app.sim.events import publish_persisted
from app.sim.hidden import account_visible, is_hidden_account
from app.sim.mapping import Held, PaidAhead, Persisted, ex_dividend, paid_ahead
from app.sim.market_view import WorldMarket
from app.sim.price_kind import Standstill, standstill
from app.sim.worlds import WorldView, build_view

__all__ = [
    "AccountContext",
    "account_row",
    "announce",
    "deliver_notices",
    "last_valued",
    "market_for",
    "mutation",
    "open_account",
    "publish_change",
    "stored_marks",
    "world_view",
]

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
    #: The same prices as the market shows them, a dividend that is on the balance already included. Orders refer to these.
    quoted: dict[str, Decimal] = field(default_factory=dict)
    #: When those of ``marks`` that come from a quote were made.
    made: dict[str, datetime] = field(default_factory=dict)
    #: The competition the account takes part in; its rules decide which orders are accepted.
    competition: Competition | None = None
    #: Set while the account stands still; ``marks`` are then the prices of its latest snapshot.
    still: Standstill | None = None
    #: The market data mode in which the prices of this context were read.
    mode: str = ""
    #: Dividends on the balance that prices may still contain, and the positions they were paid on.
    paid: dict[str, PaidAhead] = field(default_factory=dict)
    paid_on: Mapping[str, Held] = field(default_factory=dict)
    #: Average daily volumes for the liquidity guard, of the symbols that ``prepare`` has asked for.
    volumes: dict[str, float | None] = field(default_factory=dict)

    @property
    def guarded(self) -> bool:
        """Whether the liquidity guard applied to the account at the time of reading."""
        return bool((self.account.settings or {}).get("liquidity_guard"))

    async def read_volumes(self, symbols: Iterable[str]) -> None:
        for symbol in symbols:
            self.volumes[symbol] = await self.market.avg_daily_volume(symbol)

    def price(self, marks: dict[str, Decimal], made: Mapping[str, datetime]) -> None:
        """Value the account at the latest prices ``marks``, ``made`` at these times."""
        self.quoted |= marks
        self.made |= made
        self._value(marks)

    def paid_since(self, paid: dict[str, PaidAhead], paid_on: Mapping[str, Held]) -> None:
        """Take over the note about dividends as it is now: a close booked since the prices were read has written it."""
        renewed = {symbol for symbol in self.paid.keys() | paid.keys() if self.paid.get(symbol) != paid.get(symbol)}
        self.paid, self.paid_on = paid, paid_on
        self._value({symbol: self.quoted[symbol] for symbol in renewed & self.quoted.keys()})

    def _value(self, prices: Mapping[str, Decimal]) -> None:
        end_at = None if self.competition is None else self.competition.end_at
        on_books = self.world.on_books(self.account.id, prices, end_at)
        self.marks |= ex_dividend(on_books, self.paid_on, self.paid, self.made)


def market_for(deps: SimDeps, view: WorldView, *, at_once: bool = False) -> WorldMarket:
    benchmark = deps.settings().benchmark_symbol
    return WorldMarket(deps.market_data, view, benchmark_symbol=benchmark, at_once=at_once)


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


async def stored_marks(session: AsyncSession, account_ids: Iterable[int]) -> dict[str, Decimal]:
    """The prices at which the positions of accounts that stand still were last valued."""
    rows = await session.execute(
        select(Position.symbol, Position.last_price)
        .where(Position.account_id.in_(list(account_ids)), Position.last_price.is_not(None))
        .order_by(Position.updated_at)
    )
    return {symbol: price for symbol, price in rows if price is not None}


async def last_valued(session: AsyncSession, account_ids: Iterable[int]) -> datetime | None:
    latest: datetime | None = await session.scalar(
        select(func.max(EquitySnapshot.ts)).where(EquitySnapshot.account_id.in_(list(account_ids)))
    )
    return latest


async def _dividends_ahead(session: AsyncSession, account: Account) -> tuple[dict[str, PaidAhead], dict[str, Position]]:
    """The dividends that are on the balance ahead of their ex-date, and the positions they were paid on."""
    paid = paid_ahead(account.settings)
    if not paid:
        return paid, {}
    held = select(Position).where(Position.account_id == account.id, Position.symbol.in_(paid))
    return paid, {row.symbol: row for row in await session.scalars(held)}


async def open_account(
    deps: SimDeps,
    user_id: int | None,
    account_id: int,
    *,
    extra_symbols: Iterable[str] = (),
    with_marks: bool = True,
    at_once: bool = True,
) -> AccountContext:
    """Read the account, its world and the prices of its holdings (no lock, no write), as its pages show them.
    Without ``at_once`` the prices are good enough to settle the account at (see :class:`WorldMarket`)."""
    async with deps.db.read_session() as session:
        account = await account_row(session, user_id, account_id)
        view = await world_view(deps, session, account.world_id)
        symbols = await account_symbols(session, account_id)
        paid, paid_on = await _dividends_ahead(session, account)
        competition, left = None, False
        if account.competition_id is not None:
            competition = await session.get(Competition, account.competition_id)
            withdrawn = select(CompetitionMember.withdrawn_at).where(CompetitionMember.account_id == account_id)
            left = await session.scalar(withdrawn) is not None
    # Whoever is bound to a kind of prices has to know which one there is.
    mode = deps.market_data.mode if account.price_kind is None else await deps.market_data.ready()
    # A competition has closed its books for good: nothing that happens in the market touches them any more.
    settled = competition is not None and account.status == "closed"
    still = None if settled else standstill(account.price_kind, mode)
    market = market_for(deps, view, at_once=at_once)
    context = AccountContext(
        account=account,
        world=view,
        market=market,
        symbols=symbols,
        competition=competition,
        still=still,
        mode=mode,
        paid=paid,
        paid_on=paid_on,
    )
    wanted = symbols | set(extra_symbols)
    if still is not None or settled:
        async with deps.db.read_session() as session:
            context.marks = await stored_marks(session, [account_id])
            if still is not None:
                context.still = dataclasses.replace(still, as_of=await last_valued(session, [account_id]))
    elif with_marks and wanted:
        context.price(*await market.marks_and_times(wanted))
        if account.price_kind is not None and deps.market_data.mode != mode:
            # The prices changed their kind while they were read.
            return await open_account(
                deps, user_id, account_id, extra_symbols=extra_symbols, with_marks=with_marks, at_once=at_once
            )
    if with_marks and competition is not None and not left:
        # The books of an ended competition are closed at these prices; the market goes on without them.
        at_end = prices_at_end(competition.rules, competition.closing_prices)
        context.marks |= {symbol: price for symbol, price in at_end.items() if symbol in wanted}
    return context


@contextlib.asynccontextmanager
async def mutation(
    deps: SimDeps,
    user_id: int | None,
    account_id: int,
    *,
    prepare: Callable[[AccountContext], Awaitable[None]] | None = None,
    while_still: bool = False,
    at_once: bool = True,
) -> AsyncIterator[AccountContext]:
    """Hold what an account mutation needs and yield the freshly read context.

    ``prepare`` runs after the context was read and before the account guard is taken: the place for
    further market data reads (a new order's instrument and reference price). It runs again when a split was booked on
    the account since then: what was read are prices of other shares. Inside the block the
    caller opens one write transaction, re-loads the account with :func:`app.sim.mapping.load_state`
    and persists the engine's effects.

    An account that stands still refuses with ``Conflict(code="price_kind_mismatch")`` unless ``while_still``: that
    is for what ends the account, its automation or its present life and needs no price. ``at_once``: see
    :func:`open_account`.
    """
    async with deps.db.read_session() as session:
        world_id = (await account_row(session, user_id, account_id)).world_id
    async with contextlib.AsyncExitStack() as stack:
        if world_id != LIVE_WORLD_ID:
            await stack.enter_async_context(deps.guard.clock(world_id))

        async def read() -> AccountContext:
            context = await open_account(deps, user_id, account_id, at_once=at_once)
            if context.still is not None and not while_still:
                raise context.still.refusal()
            if prepare is not None:
                await prepare(context)
            return context

        context = await read()
        async with deps.guard.account(account_id):
            while context.world.is_live:
                # Time has passed since the context was read: a quote fetched meanwhile was observed before
                # this mutation and must not count as newer than it.
                async with deps.db.read_session() as session:
                    world = await world_view(deps, session, world_id)
                    account = await account_row(session, user_id, account_id)
                    paid, paid_on = await _dividends_ahead(session, account)
                if world.basis(account_id, context.quoted) == context.world.basis(account_id, context.quoted):
                    context.world = world
                    context.paid_since(paid, paid_on)
                    break
                context = await read()
            yield context


async def announce(deps: SimDeps, persisted: Persisted) -> None:
    """After the commit: publish the events of a mutation and deliver the engine's notices."""
    publish_change(deps, persisted)
    await deliver_notices(deps, persisted)


def publish_change(deps: SimDeps, persisted: Persisted) -> None:
    if not persisted.empty and not is_hidden_account(persisted.account_id):
        publish_persisted(deps.bus, persisted)


async def deliver_notices(deps: SimDeps, persisted: Persisted) -> None:
    if deps.notify is None or is_hidden_account(persisted.account_id):
        return
    for kind, text in persisted.notices:
        title = _NOTICE_TITLES.get(kind, kind.replace("_", " "))
        try:
            async with deps.db.read_session() as session:
                account = await account_row(session, persisted.user_id, persisted.account_id)
            await deps.notify(persisted.user_id, kind, f"{title}: {account.name}", text, persisted.account_id)
        except Exception:
            log.exception("could not deliver the %s notice of account %s", kind, persisted.account_id)
