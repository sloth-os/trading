"""Pure parts of the simulator: performance arithmetic, round trips, locks, the replay clock."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pytest

from app.marketdata.calendar import get_calendar
from app.marketdata.types import QuoteData
from app.sim.guard import Guard, KeyedLocks
from app.sim.leaderboard import SnapshotPoint, standing
from app.sim.offers import engine_quote
from app.sim.snapshots import compute_metrics, round_trips, session_returns, trade_stats
from app.sim.worlds import session_close

D = Decimal
ZERO = Decimal(0)
T0 = datetime(2024, 6, 3, 20, 0, tzinfo=UTC)


def test_time_weighted_returns_ignore_deposits_and_withdrawals() -> None:
    def points(*rows: tuple[str, float, float]) -> list[SnapshotPoint]:
        return [
            SnapshotPoint(T0 + timedelta(hours=n), equity, flow, kind) for n, (kind, equity, flow) in enumerate(rows)
        ]

    # Doubled by a deposit, halved by a withdrawal, both at the end of their day.
    at_the_close = points(("eod", 1000, 0), ("eod", 1100, 0), ("eod", 2200, 1100), ("eod", 1980, 0), ("eod", 990, -990))
    assert session_returns(at_the_close) == pytest.approx([0.10, 0.0, -0.10, 0.0])
    # +10 % before a deposit during the day, +10 % on the larger account after it.
    during_the_day = points(("eod", 1000, 0), ("flow", 2100, 1000), ("eod", 2310, 1000), ("eod", 2310, 0))
    assert session_returns(during_the_day) == pytest.approx([0.21, 0.0])
    assert session_returns(points(("eod", 1000, 0))).size == 0
    assert session_returns(points(("eod", 0, 0), ("eod", 500, 500))) == pytest.approx([0.0])  # no base: no return


def test_nobody_loses_more_than_everything_and_nothing_makes_up_for_it() -> None:
    """A gap can leave an account in debt. Two factors below zero would make a gain of two ruins."""
    ruined_twice = [
        SnapshotPoint(T0, 10_000.0, 0.0, "eod"),
        SnapshotPoint(T0 + timedelta(days=1), -18_500.0, 0.0, "eod"),
        SnapshotPoint(T0 + timedelta(days=1, hours=1), 10_000.0, 28_500.0, "flow"),
        SnapshotPoint(T0 + timedelta(days=2), -18_500.0, 28_500.0, "eod"),
        SnapshotPoint(T0 + timedelta(days=3), 0.0, 0.0, "eod"),
        SnapshotPoint(T0 + timedelta(days=4), 10_000.0, 10_000.0, "eod"),
        SnapshotPoint(T0 + timedelta(days=5), 11_000.0, 0.0, "eod"),
    ]
    assert session_returns(ruined_twice) == pytest.approx([-1.0, -1.0, 0.0, 0.0, 0.1])
    metrics = compute_metrics(session_returns(ruined_twice), years=0.1)
    assert (metrics.total_return, metrics.max_drawdown) == (-1.0, -1.0)


def test_metrics_of_a_known_series() -> None:
    returns = np.array([0.10, -0.20, 0.05, 0.05])
    metrics = compute_metrics(returns, years=1.0, risk_free_rate=0.0, periods_per_year=252)
    assert metrics.total_return == pytest.approx(1.1 * 0.8 * 1.05 * 1.05 - 1)
    assert metrics.cagr == pytest.approx(metrics.total_return)
    assert metrics.max_drawdown == pytest.approx(-0.20)
    assert (metrics.best_period, metrics.worst_period) == (0.10, -0.20)
    # Four sessions are no basis for a ratio, twenty are.
    assert (metrics.volatility, metrics.sharpe, metrics.sortino) == (None, None, None)
    assert compute_metrics(np.tile(returns, 5)[:19], years=1.0).sharpe is None
    returns = np.tile(returns, 5)
    metrics = compute_metrics(returns, years=1.0, risk_free_rate=0.0, periods_per_year=252)
    deviation = float(np.std(returns, ddof=1))
    assert metrics.volatility == pytest.approx(deviation * 252**0.5)
    assert metrics.sharpe == pytest.approx(float(np.mean(returns)) / deviation * 252**0.5)
    assert metrics.sortino == pytest.approx(float(np.mean(returns)) / 0.1 * 252**0.5)

    short = compute_metrics(np.array([0.01]), years=1 / 365.25)
    assert short.cagr is None and short.volatility is None and short.sharpe is None
    assert compute_metrics(returns, years=300 / 365.25).cagr is None  # less than a year is not annualized
    assert compute_metrics(returns, years=365 / 365.25).cagr is not None
    empty = compute_metrics(np.empty(0), years=0.0)
    assert (empty.periods, empty.total_return, empty.max_drawdown) == (0, 0.0, 0.0)
    flat = compute_metrics(np.zeros(20), years=1.0)
    assert flat.volatility == 0.0 and flat.sharpe is None  # no risk taken: no ratio


def test_the_leaderboard_withholds_a_sharpe_ratio_of_a_few_sessions() -> None:
    def ranked(sessions: int) -> float | None:
        growth = np.cumprod([1.0] + [1.01 if day % 3 else 0.995 for day in range(sessions)])
        points = [SnapshotPoint(T0 + timedelta(days=day), 1000 * float(value), 0) for day, value in enumerate(growth)]
        result = standing(points, None, risk_free_rate=0.0)
        assert result is not None and result.sessions == sessions and result.return_pct > 0
        return result.sharpe

    assert ranked(6) is None
    assert ranked(19) is None
    assert ranked(20) is not None


@dataclass(frozen=True)
class F:
    side: str
    qty: Decimal
    price: Decimal
    realized_pnl: Decimal = ZERO
    commission: Decimal = ZERO
    day: int = 0
    symbol: str = "AAA"

    @property
    def ts(self) -> datetime:
        return T0 + timedelta(days=self.day)


def test_round_trips_are_reconstructed_from_fills() -> None:
    fills = [
        F("buy", D(10), D(100), commission=D(1)),
        F("buy", D(10), D(110), day=1),
        F("sell", D(5), D(120), realized_pnl=D(75), day=2),
        F("sell", D(25), D(90), realized_pnl=D(-225), commission=D(5), day=4),  # closes 15, opens a short of 10
        F("buy", D(4), D(80), realized_pnl=D(40), day=5),
        F("buy", D(1), D(50), symbol="BBB", day=6),
    ]
    trips = round_trips(fills)
    long_trip, short_trip, other = trips
    assert (long_trip.direction, long_trip.qty, long_trip.entry_price, long_trip.exit_price) == (
        "long",
        D(20),
        D(105),
        D("97.5"),
    )
    assert long_trip.realized_pnl == D(-150) and long_trip.fees == D(4) and long_trip.net_pnl == D(-154)
    assert not long_trip.is_open and long_trip.holding_seconds == 4 * 86_400
    assert (short_trip.direction, short_trip.qty, short_trip.is_open, short_trip.exit_price) == (
        "short",
        D(10),
        True,
        D(80),
    )
    assert (
        short_trip.realized_pnl == D(40) and short_trip.fees == D(2) and short_trip.entry_ts == T0 + timedelta(days=4)
    )
    assert (other.symbol, other.is_open, other.exit_ts) == ("BBB", True, None)

    stats = trade_stats(trips)
    assert (stats.closed, stats.open, stats.wins, stats.losses) == (1, 2, 0, 1)
    assert stats.average_loss == -154.0 and stats.average_holding_days == 4.0
    assert trade_stats([]).win_rate is None
    # One trade is no rate: 19 closed round trips give none either, 20 do.
    assert [(item.win_rate, item.profit_factor) for item in (stats, trade_stats([long_trip] * 19))] == [
        (None, None)
    ] * 2
    enough = trade_stats([long_trip] * 20 + [short_trip])
    assert (enough.closed, enough.open, enough.win_rate, enough.profit_factor) == (20, 1, 0.0, 0.0)


async def test_keyed_locks_serialize_per_key_and_clean_up() -> None:
    locks = KeyedLocks()
    order: list[str] = []

    async def work(key: int, name: str) -> None:
        async with locks.hold(key):
            order.append(f"{name}+")
            await asyncio.sleep(0.01)
            order.append(f"{name}-")

    await asyncio.gather(work(1, "a"), work(1, "b"), work(2, "c"))
    assert order.index("a-") < order.index("b+")  # same key: one after the other
    assert order.index("c+") < order.index("a-")  # another key runs alongside
    assert len(locks) == 0 and not locks.locked(1)

    guard = Guard()
    async with guard.step(5), guard.clock(5), guard.account(9):
        assert guard.stepping(5) and not guard.stepping(6)
    assert not guard.stepping(5)


def test_replay_clock_of_round_the_clock_calendars_stops_before_the_next_open() -> None:
    xnys, always = get_calendar("XNYS"), get_calendar("24x7")
    assert session_close(xnys, date(2024, 6, 3)) == datetime(2024, 6, 3, 20, 0, tzinfo=UTC)
    assert session_close(xnys, date(2024, 11, 29)) == datetime(2024, 11, 29, 18, 0, tzinfo=UTC)  # early close
    close = session_close(always, date(2024, 6, 8))
    next_open = always.session(date(2024, 6, 9))
    assert next_open is not None and close == datetime(2024, 6, 8, 23, 59, 59, tzinfo=UTC) < next_open.open
    with pytest.raises(ValueError, match="not a session"):
        session_close(xnys, date(2024, 6, 8))


def test_engine_quote_is_in_session_only_for_prices_made_in_the_open_session() -> None:
    calendar = get_calendar("XNYS")
    at = datetime(2024, 12, 2, 14, 35, tzinfo=UTC)

    def quote(ts: datetime, observed: datetime, state: str) -> QuoteData:
        return QuoteData("AAA", ts, observed, 100.0, bid=99.9, ask=100.1, open=99.0, market_state=state)

    live = engine_quote(quote(at, at, "regular"), calendar, at)
    assert live.in_session and live.session_open == 99.0
    assert live.session_start == datetime(2024, 12, 2, 14, 30, tzinfo=UTC)
    yesterday = datetime(2024, 11, 29, 18, 0, tzinfo=UTC)
    assert not engine_quote(quote(yesterday, at, "regular"), calendar, at).in_session  # a delayed feed's old price
    late = datetime(2024, 12, 2, 22, 0, tzinfo=UTC)
    after_hours = engine_quote(quote(late, late, "post"), calendar, late)
    assert not after_hours.in_session and after_hours.session_open is None


@pytest.mark.parametrize(("delayed", "minutes"), [(False, 5), (True, 20)])
def test_the_last_trade_before_a_halt_is_no_offer(delayed: bool, minutes: int) -> None:
    """A delayed source tells of a trade a quarter of an hour later: from it an old price shows only after that time.
    It makes no difference whether the source has told it just now or a while ago."""
    calendar, at = get_calendar("XNYS"), datetime(2024, 12, 2, 16, 0, tzinfo=UTC)
    for seconds, offered in ((0, True), (1, False)):
        traded = at - timedelta(minutes=minutes, seconds=seconds)
        for observed in (at, traded + timedelta(minutes=1)):
            quote = QuoteData("AAA", traded, observed, 100.0, open=99.0, market_state="regular", delayed=delayed)
            assert engine_quote(quote, calendar, at).in_session is offered


@pytest.mark.parametrize(("delayed", "minutes"), [(False, 10), (True, 25)])
def test_the_opening_price_is_one_of_the_past_after_a_while(delayed: bool, minutes: int) -> None:
    calendar, opened = get_calendar("XNYS"), datetime(2024, 12, 2, 14, 30, tzinfo=UTC)
    for seconds, counts in ((0, True), (1, False)):
        at = opened + timedelta(minutes=minutes, seconds=seconds)
        quote = QuoteData("AAA", at, at, 100.0, open=99.0, market_state="regular", delayed=delayed)
        seen = engine_quote(quote, calendar, at)
        assert (seen.in_session, seen.session_open, seen.session_start) == (
            True,
            99.0 if counts else None,
            opened if counts else None,
        )


@pytest.mark.parametrize(
    ("fields", "offered"),
    [
        ({"bid": 99.8, "ask": 100.3}, True),
        ({}, False),
        ({"bid": 99.8}, False),
        ({"bid": 107.0, "ask": 108.0}, False),
    ],
    ids=["bid and ask", "last trade only", "bid only", "bid and ask far from it"],
)
def test_a_coin_is_offered_between_two_trades(fields: dict[str, float], offered: bool) -> None:
    calendar, midnight = get_calendar("24x7"), datetime(2024, 12, 3, tzinfo=UTC)
    traded = midnight - timedelta(minutes=10)
    source: dict[str, Any] = {"open": 90.0, "market_state": "regular", "delayed": False, **fields}
    for at in (midnight - timedelta(minutes=1), midnight + timedelta(minutes=5)):
        quote = QuoteData("CCC-USD", traded, at, 100.0, **source)
        seen = engine_quote(quote, calendar, at)
        assert (seen.in_session, seen.session_open) == (offered, None)
        # What it has told of the order book is out of date as soon as a trade would be.
        assert engine_quote(quote, calendar, at + timedelta(minutes=5)).in_session is offered
        assert not engine_quote(quote, calendar, at + timedelta(minutes=5, seconds=1)).in_session
    after_midnight = QuoteData(
        "CCC-USD", midnight + timedelta(minutes=1), midnight + timedelta(minutes=2), 100.0, **source
    )
    assert engine_quote(after_midnight, calendar, after_midnight.observed_at).session_open == 90.0
    # A share can be halted: what its source tells beside the last trade is as old as that.
    noon = datetime(2024, 12, 2, 17, 0, tzinfo=UTC)
    share = QuoteData("AAA", noon - timedelta(hours=1), noon, 100.0, **source)
    assert not engine_quote(share, get_calendar("XNYS"), noon).in_session
