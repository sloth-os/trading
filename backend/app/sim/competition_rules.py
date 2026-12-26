"""What a competition allows on its accounts, and when.

This module is the one place that decides whether an order may be placed on a competition account:
:func:`refusal` by the clock, the source and the symbol, :func:`order_limit` by the price and the size of the
position. Every order passes through :class:`app.sim.orders.OrderService`, whoever submits it (the member, a bot,
an agent, an approved proposal, an API token), and that service asks here. Orders are accepted from the start of
the competition until its end by the clock of its world, whatever the background tasks have got to.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.core.errors import Forbidden
from app.core.money import ZERO, D, floor_to
from app.db.models.sim import LIVE_WORLD_ID, Account, Competition
from app.engine import book
from app.engine.types import AccountState, InstrumentInfo, Order, OrderRequest, OrderType, RejectReason, Side
from app.marketdata.symbols import is_synthetic_symbol
from app.sim.worlds import WorldView

__all__ = [
    "CompetitionRules",
    "LiveEnd",
    "OrderLimit",
    "RankBy",
    "automation_allowed",
    "automation_refused",
    "ended_live_accounts",
    "has_ended",
    "has_started",
    "order_limit",
    "outdated_at_end",
    "prices_at_end",
    "reducing_only",
    "refusal",
    "untraded_at_end",
    "with_prices_at_end",
]

#: Sources of orders that count as bots: strategy bots and scripts that trade through an API token.
_BOT_SOURCES: Final = frozenset({"bot", "api"})
_AGENT_SOURCE: Final = "agent"

#: ``return``: the return on the starting cash; ``excess_return``: that return less the one of the benchmark since
#: the member's own start.
RankBy = Literal["return", "excess_return"]

#: Entry of ``competitions.rules`` from the end of a live competition on: ``{symbol: price}``.
_AT_END: Final = "at_end"
_AT_END_BASIS: Final = "at_end_basis"
#: ``{symbol: [price, when it was made]}`` of what had not traded in the session of the end: as it was told, dividends
#: included.
_AT_END_UNTRADED: Final = "at_end_untraded"


@dataclass(frozen=True, slots=True)
class CompetitionRules:
    """The document in ``competitions.rules``."""

    #: Trading rules of every account (see :class:`app.engine.types.AccountSettings`).
    settings: Mapping[str, Any]
    #: The only symbols that may be traded; ``None`` = every symbol of the market, except generated instruments
    #: outside a generated market of the competition's own.
    symbols: tuple[str, ...] | None = None
    #: Strategy bots and orders sent with an API token.
    allow_bots: bool = True
    allow_agents: bool = True
    #: Whether one can join after the start.
    late_join: bool = False
    #: Largest position in one symbol as a fraction of the account's equity (``None``: no limit).
    max_position_pct: Decimal | None = None
    #: Shares and funds below this price cannot be bought or sold short.
    min_price: Decimal | None = None
    #: Members with fewer executed orders get no rank.
    min_trades: int = 0
    rank_by: RankBy = "return"

    def to_dict(self) -> dict[str, Any]:
        return {
            "settings": dict(self.settings),
            "symbols": None if self.symbols is None else list(self.symbols),
            "allow_bots": self.allow_bots,
            "allow_agents": self.allow_agents,
            "late_join": self.late_join,
            "max_position_pct": None if self.max_position_pct is None else str(self.max_position_pct),
            "min_price": None if self.min_price is None else str(self.min_price),
            "min_trades": self.min_trades,
            "rank_by": self.rank_by,
        }

    @classmethod
    def of(cls, competition: Competition) -> CompetitionRules:
        rules = competition.rules
        symbols: Sequence[str] | None = rules["symbols"]
        # The entries below came later: a competition without them has no such rule.
        share, price = rules.get("max_position_pct"), rules.get("min_price")
        return cls(
            settings=rules["settings"],
            symbols=None if symbols is None else tuple(symbols),
            allow_bots=rules["allow_bots"],
            allow_agents=rules["allow_agents"],
            late_join=rules["late_join"],
            max_position_pct=None if share is None else D(share),
            min_price=None if price is None else D(price),
            min_trades=rules.get("min_trades", 0),
            rank_by=rules.get("rank_by", "return"),
        )


def has_started(competition: Competition, view: WorldView) -> bool:
    """Live: from ``start_at`` on. Replay: once the clock has moved past the session before the first one."""
    if view.is_live:
        return competition.start_at is not None and view.now >= competition.start_at
    return view.last_session is not None and view.start is not None and view.last_session > view.start


def has_ended(competition: Competition, view: WorldView) -> bool:
    if competition.status == "finished":
        return True
    if view.is_live:
        return competition.end_at is not None and view.now >= competition.end_at
    return view.finished


def prices_at_end(rules: Mapping[str, Any], closing: Mapping[str, str] | None) -> dict[str, Decimal]:
    """The prices that count for a competition that has ended: those its books are closed at (``closing``), and until
    they are known the ones noted at the end of what trades on, coins for example."""
    found: Mapping[str, str] = rules.get(_AT_END, {}) if closing is None else closing
    return {symbol: Decimal(price) for symbol, price in found.items()}


def with_prices_at_end(
    rules: Mapping[str, Any],
    prices: Mapping[str, Decimal],
    basis: Mapping[str, datetime],
    untraded: Mapping[str, tuple[Decimal, datetime]],
) -> dict[str, Any]:
    """The document ``rules`` with ``prices`` noted, the first ones after the end. The later ones are none of the
    competition's, except for those that :func:`outdated_at_end` names. ``basis`` tells since when the latest split
    before the end has been in effect, by symbol, as far as it is known now; ``untraded`` is what
    :func:`untraded_at_end` gives back."""
    outdated = outdated_at_end(rules, basis)

    def kept(name: str) -> dict[str, Any]:
        return {symbol: value for symbol, value in rules.get(name, {}).items() if symbol not in outdated}

    at_end = {symbol: str(price) for symbol, price in prices.items()} | kept(_AT_END)
    known = {symbol: basis[symbol].isoformat() for symbol in at_end if symbol in basis}
    older = {symbol: [str(price), made.isoformat()] for symbol, (price, made) in untraded.items()}
    return {**rules, _AT_END: at_end, _AT_END_BASIS: known, _AT_END_UNTRADED: older | kept(_AT_END_UNTRADED)}


def untraded_at_end(rules: Mapping[str, Any]) -> tuple[dict[str, Decimal], dict[str, datetime]]:
    """Of the prices noted at the end those from before its session, with the dividends they contain, and when they were
    made: some sources tell a dividend only after the prices have been noted."""
    noted = rules.get(_AT_END_UNTRADED, {}).items()
    return (
        {symbol: Decimal(price) for symbol, (price, _) in noted},
        {symbol: datetime.fromisoformat(made) for symbol, (_, made) in noted},
    )


def outdated_at_end(rules: Mapping[str, Any], basis: Mapping[str, datetime]) -> set[str]:
    """The symbols whose noted price is perhaps that of an old share: a split before the end has come to light since."""
    known = rules.get(_AT_END_BASIS, {})
    return {
        symbol
        for symbol in rules.get(_AT_END, {})
        if known.get(symbol) != (basis[symbol].isoformat() if symbol in basis else None)
    }


def automation_allowed(competition: Competition, source: str) -> bool:
    """Whether orders of ``source`` (also the kind of an automation claim) are within the rules."""
    rules = CompetitionRules.of(competition)
    if source in _BOT_SOURCES:
        return rules.allow_bots
    return rules.allow_agents if source == _AGENT_SOURCE else True


def automation_refused() -> Forbidden:
    return Forbidden(
        "The rules of the competition do not allow this automation to trade.",
        code="competition_automation_not_allowed",
    )


def refusal(competition: Competition, view: WorldView, *, symbol: str, source: str) -> RejectReason | None:
    """Why an order of ``source`` for ``symbol`` is not accepted at ``view.now``, or ``None``."""
    if has_ended(competition, view):
        return RejectReason.COMPETITION_ENDED
    if not has_started(competition, view):
        return RejectReason.COMPETITION_NOT_STARTED
    if not automation_allowed(competition, source):
        return RejectReason.COMPETITION_AUTOMATION
    symbols = CompetitionRules.of(competition).symbols
    if symbols is None:
        # Outside a market with a secret seed, generated prices follow from the configuration of the server:
        # somebody may know the coming ones. They are traded only where the organizer lists them.
        listed = view.market_seed is not None or not is_synthetic_symbol(symbol)
    else:
        listed = symbol in symbols
    return None if listed else RejectReason.COMPETITION_SYMBOL


@dataclass(frozen=True, slots=True)
class OrderLimit:
    """What the rules leave of one symbol for one order, given the position and the working orders."""

    #: Why the order is refused, with the figures that explain it; ``None``: it is within the rules.
    refusal: RejectReason | None
    details: dict[str, str]
    #: Largest quantity an order like this may have now.
    max_qty: Decimal
    #: Largest absolute value of a position in the symbol now.
    max_value: Decimal
    #: The order only reduces the position, but could open a larger one than allowed if a protective order took
    #: the position away first. It is accepted as a reduce-only order.
    reduce_only: bool = False


@dataclass(slots=True)
class _Working:
    """The unfilled part of the working orders on one side of a symbol."""

    #: Orders that can open or enlarge a position.
    qty: Decimal = ZERO
    value: Decimal = ZERO
    highest_price: Decimal = ZERO
    #: Quantity that reduce-only orders can take off the position.
    protective: Decimal = ZERO


def _fill_price(order: Order | OrderRequest, market: Decimal) -> Decimal:
    """The highest price at which a fill has to be expected while the market stands at ``market``. Only the limit
    of a purchase caps it: a sale limited below the market, or a stop that is passed already, trades at the market."""
    if order.side is Side.BUY and order.type in (OrderType.LIMIT, OrderType.STOP_LIMIT):
        return order.limit_price if order.limit_price is not None and order.limit_price > ZERO else market
    if order.type is OrderType.TRAILING_STOP and order.side is Side.BUY:
        reference = getattr(order, "trail_ref_price", None) or market
        trail = reference * order.trail_percent if order.trail_percent is not None else order.trail_amount or ZERO
        return max(market, reference + trail)
    return max(market, order.limit_price or ZERO, order.stop_price or ZERO)


def _best_price(request: OrderRequest, market: Decimal) -> Decimal:
    """The best price the member can count on, as far as the order says so: the limit of a purchase, the stop of a
    sale, or the present price if that is lower."""
    named = request.limit_price if request.side is Side.BUY else request.stop_price
    waits = (
        (OrderType.LIMIT, OrderType.STOP_LIMIT) if request.side is Side.BUY else (OrderType.STOP, OrderType.STOP_LIMIT)
    )
    return min(market, named) if request.type in waits and named is not None and named > ZERO else market


def _working(state: AccountState, symbol: str, side: Side, market: Decimal) -> _Working:
    total = _Working()
    groups: dict[str, Decimal] = {}
    for order in state.orders.values():
        if not order.is_working or order.symbol != symbol or order.side is not side:
            continue
        price = _fill_price(order, market)
        remaining = order.remaining_qty
        value = (order.notional or ZERO) - order.filled_notional if remaining is None else remaining * price
        qty = value / price if remaining is None else remaining
        if order.reduce_only:
            # Of orders that cancel each other only one trades.
            group = order.oco_group or str(order.id)
            groups[group] = max(groups.get(group, ZERO), qty)
        elif qty > ZERO:
            total.qty += qty
            total.value += value
            total.highest_price = max(total.highest_price, price)
    total.protective = sum(groups.values(), ZERO)
    return total


def order_limit(
    rules: CompetitionRules,
    state: AccountState,
    request: OrderRequest,
    instrument: InstrumentInfo,
    ref_price: Decimal | None,
    marks: Mapping[str, Decimal],
) -> OrderLimit | None:
    """Judge ``request`` by the largest position and the lowest price; ``None`` when neither rule binds it.

    ``ref_price`` is what the order refers to, ``marks`` value the books. Below the lowest price nothing may be opened,
    not by an order either that waits for such a price. The unit price of a crypto pair says nothing about its quality,
    so that rule leaves crypto out.
    """
    if ref_price is None or ref_price <= ZERO:
        return None  # the engine rejects it
    if rules.min_price is not None and not instrument.is_crypto and _best_price(request, ref_price) < rules.min_price:
        details = {"min_price": str(rules.min_price)}
        return reducing_only(RejectReason.COMPETITION_PRICE, state, request, instrument, ref_price, **details)
    if rules.max_position_pct is None:
        return None
    prices = {instrument.symbol: ref_price, **marks}
    most = max(ZERO, book.valuation(state, prices).equity) * rules.max_position_pct
    limit = _within(most, state, request, instrument, ref_price, prices[instrument.symbol])
    if limit is None or limit.refusal is None:
        return limit
    share = {"max_position_pct": str(rules.max_position_pct), "max_value": f"{most:.2f}"}
    return replace(limit, details=limit.details | share)


def reducing_only(
    reason: RejectReason,
    state: AccountState,
    request: OrderRequest,
    instrument: InstrumentInfo,
    ref_price: Decimal | None,
    **details: str,
) -> OrderLimit | None:
    """Judge ``request`` where ``reason`` forbids to open a position in the instrument: what is held can be sold, and
    what is short bought back."""
    if ref_price is None or ref_price <= ZERO:
        return None  # the engine rejects it
    limit = _within(ZERO, state, request, instrument, ref_price, ref_price)
    if limit is None or limit.refusal is None:
        return limit
    figures = {name: text for name, text in limit.details.items() if name != "position_value"}
    return replace(limit, refusal=reason, details=figures | details)


def _within(
    most: Decimal,
    state: AccountState,
    request: OrderRequest,
    instrument: InstrumentInfo,
    ref_price: Decimal,
    mark: Decimal,
) -> OrderLimit | None:
    """Judge ``request`` where a position may be worth ``most``; ``None`` when it opens none anyway.

    ``state`` is the account as it is when the order is booked (read under its guard, so that two orders sent at
    the same moment see each other). All working orders on the same side count as filled. An order that only
    reduces the position is always within the rules; one that goes through zero is judged by the position it opens
    on the other side.
    """
    if request.qty is None and request.notional is None:
        return None  # the engine rejects it
    buy = request.side is Side.BUY
    if not buy and book.can_short(state, instrument) is not None:
        return None  # such a sale can only reduce
    symbol = instrument.symbol
    position = state.positions.get(symbol)
    held = ZERO if position is None else position.qty if buy else -position.qty
    working = _working(state, symbol, request.side, ref_price)
    price = _fill_price(request, ref_price)
    quantum = instrument.qty_quantum(state.settings)
    qty = request.qty if request.qty is not None else (request.notional or ZERO) / price
    value = qty * price if request.notional is None else request.notional

    reduce_only = False
    if held >= ZERO:
        there = held * mark + working.value
        max_qty = floor_to(max(ZERO, most - there) / price, quantum)
        resulting = there + value
        # With nothing to reduce the engine rejects a reduce-only order for its own reason.
        allowed = request.reduce_only or resulting <= most
    else:
        opposite = -held
        price = max(price, working.highest_price)
        free = max(ZERO, opposite - working.qty)
        protective = working.protective + (qty if request.reduce_only else ZERO)
        through = working.qty + (ZERO if request.reduce_only else qty) + min(opposite, protective) - opposite
        resulting = max(ZERO, through) * price
        crossing = opposite - min(opposite, working.protective) - working.qty + most / price
        max_qty = max(free, floor_to(max(ZERO, crossing), quantum))
        reduces = working.qty <= opposite if request.reduce_only else qty <= free
        allowed = reduces or resulting <= most
        reduce_only = reduces and (working.qty + qty) * price > most
    max_qty = max_qty.normalize()
    if allowed:
        return OrderLimit(None, {}, max_qty, most, reduce_only)
    figures = {
        "max_qty": format(max_qty, "f"),
        "ref_price": format(ref_price, "f"),
        "position_value": f"{resulting:.2f}",
    }
    return OrderLimit(RejectReason.COMPETITION_POSITION, figures, max_qty, most)


@dataclass(frozen=True, slots=True)
class LiveEnd:
    """The end of a live competition that is not settled yet."""

    at: datetime
    #: See :func:`prices_at_end`.
    prices: Mapping[str, Decimal]


async def ended_live_accounts(session: AsyncSession, now: datetime) -> dict[int, LiveEnd]:
    """Accounts of live competitions that have ended but are not settled yet, with the end. Their books stand
    still: nothing that happens in the market after the end may touch them."""
    accounts = (
        await session.execute(
            select(Account.id, Account.competition_id)
            .join(Competition, Competition.id == Account.competition_id)
            .where(Account.world_id == LIVE_WORLD_ID, Account.status == "active", Competition.end_at <= now)
        )
    ).all()
    if not accounts:
        return {}
    ended = select(Competition.id, Competition.end_at, Competition.rules, Competition.closing_prices).where(
        Competition.id.in_({competition_id for _, competition_id in accounts})
    )
    ends = {
        competition_id: LiveEnd(ensure_utc(end_at), prices_at_end(rules, closing))
        for competition_id, end_at, rules, closing in await session.execute(ended)
        if end_at is not None
    }
    return {account_id: ends[competition_id] for account_id, competition_id in accounts if competition_id in ends}
