"""The opt-in leaderboard of the live world.

Accounts whose owner made them public are ranked by their time-weighted return over a period: one month,
three months, the year to date or since inception. The figures come from the end-of-day equity snapshots
and those taken at deposits and withdrawals (which neutralize them), so ranking never values an account or
reads a price; only the Sharpe ratio needs the present risk-free rate, the one of the account's own report.

The record of an account that was made public later begins with the first close after that: whoever opens many accounts
could otherwise show the best of them afterwards. An account must have completed :data:`MIN_SESSIONS` sessions of its
record before it is ranked, and one that stands still (:mod:`app.sim.price_kind`) is left out. A reset erases the
snapshots, so "since inception" starts over. Next to the result stands how many records the trader has begun here, with
all accounts together (:mod:`app.sim.leaderboard_rules`).

Standings are cached per period for a short time; :meth:`Leaderboard.invalidate` drops the cache when an
account joins or leaves the ranking.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import dropwhile
from typing import Any, Final

from sqlalchemy import select, true

from app.core.clock import day_start, ensure_utc, utcnow
from app.core.errors import ValidationFailed
from app.db.models import User
from app.db.models.sim import LIVE_WORLD_ID, Account, EquitySnapshot
from app.db.session import Database
from app.sim.leaderboard_rules import LEAST_BASE, records_of
from app.sim.mapping import PUBLIC_SINCE_KEY, RECORD_FROM_KEY
from app.sim.price_kind import trades_at
from app.sim.snapshots import KIND_EOD, PERFORMANCE_KINDS, compute_metrics, session_returns

__all__ = [
    "MIN_SESSIONS",
    "PERIODS",
    "AccountStanding",
    "Leaderboard",
    "LeaderboardEntry",
    "SnapshotPoint",
    "Standings",
    "period_start",
    "standing",
]

#: Completed sessions the record of an account needs to be ranked.
MIN_SESSIONS: Final = 5
#: Ranking periods: one month, three months, year to date, since inception.
PERIODS: Final = ("1m", "3m", "ytd", "all")
_PERIOD_DAYS: Final = {"1m": 31, "3m": 92}
_DAYS_PER_YEAR: Final = 365.25
_ID_CHUNK: Final = 500


@dataclass(frozen=True, slots=True)
class SnapshotPoint:
    """One snapshot: equity and external cash flow (see :mod:`app.sim.snapshots`)."""

    ts: datetime
    equity: float
    net_flow: float
    kind: str = KIND_EOD


@dataclass(frozen=True, slots=True)
class AccountStanding:
    """The performance of one account over a period."""

    return_pct: float
    #: A non-positive fraction.
    max_drawdown: float
    sharpe: float | None
    #: Completed sessions inside the period.
    sessions: int
    #: Completed sessions of the whole record.
    age_sessions: int
    since_ts: datetime


@dataclass(frozen=True, slots=True)
class LeaderboardEntry:
    rank: int
    account_id: int
    user_id: int
    account_name: str
    trader: str
    #: How many records the trader has begun on the leaderboard, with accounts that are not there any more too.
    attempts: int
    standing: AccountStanding


@dataclass(frozen=True, slots=True)
class Standings:
    period: str
    generated_at: datetime
    entries: tuple[LeaderboardEntry, ...]
    #: ``(account_id, user_id)`` of public accounts whose record is too young to be ranked, or worth too little.
    pending: tuple[tuple[int, int], ...]


def period_start(period: str, now: datetime) -> datetime | None:
    """The instant a ranking period begins (``None`` = since inception)."""
    if period not in PERIODS:
        raise ValidationFailed(
            f"period must be one of {', '.join(PERIODS)}.",
            code="invalid_period",
            details={"fields": [{"field": "period", "message": "unknown period", "type": "invalid_period"}]},
        )
    if period == "ytd":
        return day_start(now.date().replace(month=1, day=1))
    days = _PERIOD_DAYS.get(period)
    return None if days is None else now - timedelta(days=days)


def standing(
    points: Sequence[SnapshotPoint], start: datetime | None, *, risk_free_rate: float
) -> AccountStanding | None:
    """Rank figures from an account's end-of-day and flow snapshots (ascending), or ``None`` while the account is
    younger than :data:`MIN_SESSIONS`, and where it was worth less than :data:`LEAST_BASE` when the period began.

    The period's base is the last end-of-day snapshot at or before ``start`` (the first snapshot when the account is
    younger than the period), so the first return of the period is measured from the previous close.
    """
    age = sum(1 for point in points if point.kind == KIND_EOD) - 1
    if age < MIN_SESSIONS:
        return None
    base = 0
    if start is not None:
        for index, point in enumerate(points):
            if point.ts > start:
                break
            if point.kind == KIND_EOD:
                base = index
    window = points[base:]
    if window[0].equity < LEAST_BASE:
        return None
    returns = session_returns(window)
    years = max((window[-1].ts - window[0].ts).total_seconds() / 86_400 / _DAYS_PER_YEAR, 0.0)
    metrics = compute_metrics(returns, years=years, risk_free_rate=risk_free_rate)
    return AccountStanding(
        return_pct=metrics.total_return,
        max_drawdown=metrics.max_drawdown,
        sharpe=metrics.sharpe,
        sessions=len(returns),
        age_sessions=age,
        since_ts=points[0].ts,
    )


def _record(points: list[SnapshotPoint], settings: Mapping[str, Any]) -> list[SnapshotPoint]:
    """What counts of the snapshots of an account with the document ``settings``: all of them, unless it was put on the
    leaderboard later than it was opened."""
    begins = settings.get(RECORD_FROM_KEY, settings.get(PUBLIC_SINCE_KEY))
    if begins is None:
        return points
    since = datetime.fromisoformat(begins)
    return list(
        dropwhile(lambda point: point.kind != KIND_EOD or point.ts < since or point.equity < LEAST_BASE, points)
    )


class Leaderboard:
    """Computes and caches the standings of the live world's public accounts."""

    def __init__(
        self,
        db: Database,
        *,
        risk_free_rate: Callable[[], Awaitable[float]],
        clock: Callable[[], datetime] = utcnow,
        ttl_seconds: float = 60.0,
        max_accounts: int = 2000,
        mode: Callable[[], str] | None = None,
    ) -> None:
        """``mode`` tells the market data mode in effect: accounts that stand still in it are not ranked."""
        self._db = db
        self._risk_free_rate = risk_free_rate
        self._mode = mode
        self._clock = clock
        self._ttl = ttl_seconds
        self._max_accounts = max_accounts
        self._cache: dict[str, tuple[float, int, str, Standings]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._generation = 0

    def invalidate(self) -> None:
        """Forget the cached standings (an account became public or private, was reset or closed, or its user deleted)."""
        self._generation += 1
        self._cache.clear()

    async def standings(self, period: str = "all") -> Standings:
        """The ranking for ``period``, best return first. Served from the cache while it is fresh."""
        now = self._clock()
        start = period_start(period, now)
        cached = self._fresh(period)
        if cached is not None:
            return cached
        async with self._locks.setdefault(period, asyncio.Lock()):
            cached = self._fresh(period)
            if cached is not None:
                return cached
            generation, mode = self._generation, self._present_mode()
            result = await self._compute(period, start, now)
            if generation == self._generation:
                self._cache[period] = (time.monotonic() + self._ttl, generation, mode, result)
            return result

    def _present_mode(self) -> str:
        return "" if self._mode is None else self._mode()

    def _fresh(self, period: str) -> Standings | None:
        cached = self._cache.get(period)
        if cached is None or cached[0] <= time.monotonic():
            return None
        return cached[3] if cached[1:3] == (self._generation, self._present_mode()) else None

    async def _compute(self, period: str, start: datetime | None, now: datetime) -> Standings:
        risk_free_rate = await self._risk_free_rate()
        async with self._db.read_session() as session:
            rows = await session.execute(
                select(Account, User.display_name, User.username)
                .join(User, User.id == Account.user_id)
                .where(
                    Account.world_id == LIVE_WORLD_ID,
                    Account.is_public.is_(True),
                    Account.status == "active",
                    Account.competition_id.is_(None),
                    User.status == "active",
                    true() if self._mode is None else trades_at(self._mode()),
                )
                .order_by(Account.id)
                .limit(self._max_accounts)
            )
            traders: dict[int, str] = {}
            accounts: list[Account] = []
            for account, display_name, username in rows:
                accounts.append(account)
                traders[account.user_id] = display_name.strip() or username
            attempts: Counter[int] = Counter()
            for offset in range(0, len(traders), _ID_CHUNK):
                owners = list(traders)[offset : offset + _ID_CHUNK]
                begun = await session.execute(
                    select(Account.user_id, Account.settings).where(
                        Account.world_id == LIVE_WORLD_ID,
                        Account.competition_id.is_(None),
                        Account.user_id.in_(owners),
                    )
                )
                for user_id, settings in begun:
                    attempts[user_id] += records_of(settings)
            points: dict[int, list[SnapshotPoint]] = {account.id: [] for account in accounts}
            account_ids = list(points)
            for offset in range(0, len(account_ids), _ID_CHUNK):
                snapshots = await session.execute(
                    select(
                        EquitySnapshot.account_id,
                        EquitySnapshot.ts,
                        EquitySnapshot.equity,
                        EquitySnapshot.net_flow,
                        EquitySnapshot.kind,
                    )
                    .where(
                        EquitySnapshot.account_id.in_(account_ids[offset : offset + _ID_CHUNK]),
                        EquitySnapshot.kind.in_(PERFORMANCE_KINDS),
                    )
                    .order_by(EquitySnapshot.account_id, EquitySnapshot.ts)
                )
                for account_id, ts, equity, net_flow, kind in snapshots:
                    points[account_id].append(SnapshotPoint(ensure_utc(ts), float(equity), float(net_flow), kind))

        ranked: list[tuple[AccountStanding, Account]] = []
        pending: list[tuple[int, int]] = []
        for account in accounts:
            record = _record(points[account.id], account.settings)
            result = standing(record, start, risk_free_rate=risk_free_rate)
            if result is None:
                pending.append((account.id, account.user_id))
            else:
                ranked.append((result, account))
        ranked.sort(key=lambda item: (-item[0].return_pct, -item[0].max_drawdown, item[1].id))
        entries = tuple(
            LeaderboardEntry(
                rank=rank,
                account_id=account.id,
                user_id=account.user_id,
                account_name=account.name,
                trader=traders[account.user_id],
                attempts=attempts[account.user_id],
                standing=result,
            )
            for rank, (result, account) in enumerate(ranked, start=1)
        )
        return Standings(period=period, generated_at=now, entries=entries, pending=tuple(pending))
