"""The standings of a competition: every member's return on the same starting cash, beside it the difference to the
benchmark since the member's own start.

Members see each other's display name, result, drawdown and number of trades, never a position or an order. The
equity of a member is the equity of the account, valued like everywhere else. The final standings are computed the
same way from the closing prices of the competition and then stored.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Literal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.db.models.identity import User
from app.db.models.sim import Account, Competition, CompetitionMember, EquitySnapshot, Fill, Order, Position
from app.db.session import Database
from app.engine import book
from app.engine.types import AccountState
from app.engine.types import Position as EnginePosition
from app.sim.competition_rules import CompetitionRules, RankBy
from app.sim.mapping import PaidAhead, account_settings, ex_dividend, paid_ahead
from app.sim.snapshots import KIND_EOD, KIND_INTRADAY
from app.sim.worlds import WorldView

__all__ = [
    "MemberBooks",
    "Standing",
    "delete_old_valuations",
    "equity_line",
    "member_books",
    "rank",
    "ranked_by",
    "valued_within_the_day",
]

#: Points of one equity line.
_LINE_POINTS: Final = 250
#: Live windows up to this length take in the valuations within the day.
_INTRADAY_WINDOW: Final = timedelta(days=14)
#: How long the valuations every few minutes are kept: an account shows those of a week, a competition of its window.
_VALUATIONS_KEPT: Final = timedelta(days=30)
#: Rows deleted in one transaction: between two of them others can write.
_BATCH: Final = 500


@dataclass(frozen=True, slots=True)
class Standing:
    user_id: int
    account_id: int
    #: The display name (in final standings: at the end of the competition).
    name: str
    #: Equal results share a rank; ``None`` for a member who withdrew or has executed too few orders.
    rank: int | None
    equity: Decimal
    return_pct: float
    #: Largest fall from a peak on the equity line, a non-positive fraction.
    max_drawdown: float
    #: Orders that were executed at least in part. The platform's own, the sales of a margin call, do not count.
    trades: int
    withdrawn: bool
    #: Return of the benchmark since the member's own start; ``None`` when unknown, and after a withdrawal.
    benchmark_return: float | None = None
    #: Executed orders that are missing for a rank.
    trades_missing: int = 0

    @property
    def excess_return(self) -> float | None:
        return None if self.benchmark_return is None else self.return_pct - self.benchmark_return

    @property
    def unranked(self) -> Literal["withdrawn", "too_few_trades"] | None:
        if self.withdrawn:
            return "withdrawn"
        return "too_few_trades" if self.trades_missing else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "account_id": self.account_id,
            "name": self.name,
            "rank": self.rank,
            "equity": str(self.equity),
            "return_pct": self.return_pct,
            "max_drawdown": self.max_drawdown,
            "trades": self.trades,
            "withdrawn": self.withdrawn,
            "benchmark_return": self.benchmark_return,
            "trades_missing": self.trades_missing,
        }

    @staticmethod
    def from_dict(raw: Mapping[str, Any]) -> Standing:
        return Standing(**{**raw, "equity": Decimal(raw["equity"])})


@dataclass(slots=True)
class MemberBooks:
    """What the standings need of one member, read in one go for all of them."""

    member: CompetitionMember
    name: str
    state: AccountState
    #: The prices of the account's own last valuation.
    last_prices: dict[str, Decimal] = field(default_factory=dict)
    paid_ahead: dict[str, PaidAhead] = field(default_factory=dict)
    trades: int = 0
    #: The deepest fall from a peak and the highest value among the valuations of the equity line.
    low: float = 0.0
    peak: float = 0.0
    #: World time at which the account was opened.
    opened_ts: datetime | None = None


def valued_within_the_day(competition: Competition) -> bool:
    """Whether the equity lines and the drawdown of a competition take in the valuations every few minutes: those of
    a short window on the live market do, or a competition of one day would have nothing but its end."""
    start_at, end_at = competition.start_at, competition.end_at
    return start_at is not None and end_at is not None and end_at - start_at <= _INTRADAY_WINDOW


async def delete_old_valuations(db: Database, now: datetime) -> int:
    """Delete the valuations within the day that nothing shows any more; closes and cash movements stay for good.
    So do those of a short competition: without them the line of one that lasted a day would be two points."""
    before = now - _VALUATIONS_KEPT
    async with db.read_session() as session:
        short = [item.id for item in await session.scalars(select(Competition)) if valued_within_the_day(item)]
        in_short = select(CompetitionMember.account_id).where(CompetitionMember.competition_id.in_(short))
        accounts = await session.scalars(
            select(EquitySnapshot.account_id)
            .where(EquitySnapshot.kind == KIND_INTRADAY, EquitySnapshot.ts < before)
            .where(EquitySnapshot.account_id.not_in(in_short))
            .distinct()
        )
        account_ids = sorted(accounts)
    deleted = 0
    for account_id in account_ids:
        of_account = EquitySnapshot.account_id == account_id
        async with db.read_session() as session:
            newest = await session.scalar(select(func.max(EquitySnapshot.ts)).where(of_account))
        # The newest stays: it says when an account that stands still was last valued.
        limit = before if newest is None else min(before, newest)
        rows = (of_account, EquitySnapshot.kind == KIND_INTRADAY, EquitySnapshot.ts < limit)
        while True:
            async with db.write_session() as session:
                times = (
                    await session.scalars(
                        select(EquitySnapshot.ts).where(*rows).order_by(EquitySnapshot.ts).limit(_BATCH)
                    )
                ).all()
                if times:
                    await session.execute(delete(EquitySnapshot).where(*rows, EquitySnapshot.ts <= times[-1]))
            deleted += len(times)
            if len(times) < _BATCH:
                break
            await asyncio.sleep(0.05)
    return deleted


def _kinds(intraday: bool) -> tuple[str, ...]:
    return (KIND_EOD, KIND_INTRADAY) if intraday else (KIND_EOD,)


async def member_books(session: AsyncSession, competition: Competition) -> list[MemberBooks]:
    """The members in the order in which they joined."""
    competition_id = competition.id
    rows = await session.execute(
        select(CompetitionMember, Account, User.display_name, User.username)
        .join(Account, Account.id == CompetitionMember.account_id)
        .join(User, User.id == CompetitionMember.user_id)
        .where(CompetitionMember.competition_id == competition_id)
        .order_by(CompetitionMember.joined_at, CompetitionMember.account_id)
    )
    books = {
        account.id: MemberBooks(
            member=member,
            name=display_name.strip() or username,
            state=AccountState(kind=account.kind, cash=account.cash, settings=account_settings(account.settings)),
            paid_ahead=paid_ahead(account.settings),
        )
        for member, account, display_name, username in rows
    }
    of_competition = select(CompetitionMember.account_id).where(CompetitionMember.competition_id == competition_id)
    for row in await session.scalars(select(Position).where(Position.account_id.in_(of_competition))):
        books[row.account_id].state.positions[row.symbol] = EnginePosition(
            row.symbol, row.qty, row.cost_basis, row.realized_pnl, row.opened_ts
        )
        if row.last_price is not None:
            books[row.account_id].last_prices[row.symbol] = row.last_price
    trades = await session.execute(
        select(Fill.account_id, func.count(Fill.order_id.distinct()))
        .join(Order, Order.id == Fill.order_id)
        .where(Fill.account_id.in_(of_competition), Order.source != "system")
        .group_by(Fill.account_id)
    )
    for account_id, count in trades:
        books[account_id].trades = count
    running = (
        select(
            EquitySnapshot.account_id,
            EquitySnapshot.ts,
            EquitySnapshot.equity,
            func.max(EquitySnapshot.equity)
            .over(partition_by=EquitySnapshot.account_id, order_by=EquitySnapshot.ts)
            .label("peak"),
        )
        .where(
            EquitySnapshot.account_id.in_(of_competition),
            EquitySnapshot.kind.in_(_kinds(valued_within_the_day(competition))),
        )
        .subquery()
    )
    falls = await session.execute(
        select(
            running.c.account_id,
            func.min(running.c.equity / running.c.peak),
            func.max(running.c.peak),
            func.min(running.c.ts),
        ).group_by(running.c.account_id)
    )
    for account_id, lowest, peak, opened_ts in falls:
        books[account_id].low, books[account_id].peak = float(lowest) - 1.0, float(peak)
        books[account_id].opened_ts = opened_ts
    return list(books.values())


def ranked_by(rules: CompetitionRules, standings: Sequence[Standing]) -> RankBy:
    """What the standings are ordered by. The difference to the benchmark needs the figure of every member who has a
    rank; as long as one is missing, the return decides."""
    known = all(item.unranked is not None or item.benchmark_return is not None for item in standings)
    return "excess_return" if rules.rank_by == "excess_return" and known else "return"


def rank(
    competition: Competition,
    books: Sequence[MemberBooks],
    marks: dict[str, Decimal],
    benchmark: Mapping[int, float],
    *,
    made: Mapping[str, datetime] | None = None,
    world: WorldView | None = None,
    still: bool = False,
) -> list[Standing]:
    """The standings at ``marks``: the best first, then the members with too few executed orders, then those who
    withdrew. ``benchmark`` is the return of the benchmark since the own start by account. ``made`` tells when prices of
    the present in ``world`` were made; those of the end need no time. While the accounts stand ``still``, what is not
    in ``marks`` counts at the price of the account's own last valuation, as on its page."""
    rules = CompetitionRules.of(competition)
    starting_cash = float(competition.starting_cash)
    rows: list[Standing] = []
    for item in books:
        left_with = item.member.withdrawn_equity
        prices = {**item.last_prices, **marks} if still else marks
        if made is not None and world is not None:
            on_books = world.on_books(item.member.account_id, marks, competition.end_at)
            prices = ex_dividend(on_books, item.state.positions, item.paid_ahead, made)
        equity = book.valuation(item.state, prices).equity if left_with is None else left_with
        value, withdrawn = float(equity), item.member.withdrawn_at is not None
        rows.append(
            Standing(
                user_id=item.member.user_id,
                account_id=item.member.account_id,
                name=item.name,
                rank=None,
                equity=equity,
                return_pct=value / starting_cash - 1.0,
                max_drawdown=min(item.low, value / max(item.peak, value, starting_cash) - 1.0),
                trades=item.trades,
                withdrawn=withdrawn,
                benchmark_return=None if withdrawn else benchmark.get(item.member.account_id),
                trades_missing=0 if withdrawn else max(0, rules.min_trades - item.trades),
            )
        )
    by_difference = ranked_by(rules, rows) == "excess_return"

    def score(row: Standing) -> Decimal:
        if by_difference and row.excess_return is not None:
            return Decimal(repr(round(row.excess_return, 10)))
        return row.equity

    order = {None: 0, "too_few_trades": 1, "withdrawn": 2}
    rows.sort(key=lambda row: (order[row.unranked], -score(row), row.name, row.account_id))
    standings: list[Standing] = []
    place = 0
    for index, row in enumerate(rows, start=1):
        if row.unranked is None:
            if not standings or score(standings[-1]) != score(row):
                place = index
            row = replace(row, rank=place)
        standings.append(row)
    return standings


async def equity_line(
    session: AsyncSession, account_id: int, *, intraday: bool, until: datetime
) -> list[tuple[datetime, float]]:
    """The account's equity over time, thinned to a size that a chart can show."""
    rows = await session.execute(
        select(EquitySnapshot.ts, EquitySnapshot.equity)
        .where(
            EquitySnapshot.account_id == account_id,
            EquitySnapshot.kind.in_(_kinds(intraday)),
            EquitySnapshot.ts <= until,
        )
        .order_by(EquitySnapshot.ts)
    )
    points = [(ensure_utc(ts), float(equity)) for ts, equity in rows]
    if len(points) <= _LINE_POINTS:
        return points
    step = (len(points) - 1) / (_LINE_POINTS - 1)
    return [points[round(index * step)] for index in range(_LINE_POINTS)]
