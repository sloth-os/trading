"""Remarks on orders and the measured habits, against cases computed by hand."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.engine import book
from app.engine.types import AccountSettings, AccountState, Effects, InstrumentInfo, OrderRequest, Position, Side
from app.marketdata.types import InstrumentRef
from app.sim.accounts import PositionView
from app.sim.habits import Execution, Executions, Habits, habits, trading_costs, whole_trips
from app.sim.remarks import (
    Concentration,
    LosingPosition,
    ManyRoundTrips,
    RecentTrading,
    Remark,
    WinnerSold,
    largest_share,
    remarks_for,
)
from app.sim.snapshots import RoundTrip, SplitMark

D = Decimal
NOW = datetime(2024, 6, 28, 20, 0, tzinfo=UTC)
FREE = AccountSettings(slippage_bps=D(0), allow_short=True)


def days_ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


def ref(symbol: str = "AAA", asset_class: str = "equity", name: str = "") -> InstrumentRef:
    return InstrumentRef(id=1, symbol=symbol, name=name or symbol, asset_class=asset_class)


def holding(symbol: str, qty: str, cost: str, held_days: float) -> Position:
    return Position(symbol, D(qty), abs(D(qty)) * D(cost), D(0), days_ago(held_days))


# --- remarks ----------------------------------------------------------------------------------------


def remark_on(
    positions: list[Position],
    side: Side,
    qty: str,
    prices: dict[str, str],
    *,
    cash: str = "10000",
    recent: RecentTrading | None = None,
    instrument: InstrumentRef | None = None,
    **fields: Any,
) -> list[Remark]:
    """The remarks on a market order in AAA by an account with these positions and this cash."""
    state = AccountState(kind="margin", cash=D(cash), settings=FREE)
    state.positions = {item.symbol: item for item in positions}
    marks = {symbol: D(price) for symbol, price in prices.items()}
    request = OrderRequest("AAA", side, qty=D(qty), **fields)
    order = book.submit_order(state, request, InstrumentInfo("AAA"), marks["AAA"], marks, NOW, Effects())
    assert order.is_working, order.reject_reason
    return remarks_for(state, request, instrument or ref(), marks["AAA"], marks, NOW, recent)


def test_a_position_above_a_fifth_of_the_account_is_remarked_with_its_share() -> None:
    assert remark_on([], Side.BUY, "20", {"AAA": "100"}) == []
    assert remark_on([], Side.BUY, "25", {"AAA": "100"}) == [Concentration("AAA", 0.25, 0.2)]
    # 10 held at 100 and 9,000 cash are 10,000; 15 more make a quarter.
    assert remark_on([holding("AAA", "10", "100", 1)], Side.BUY, "15", {"AAA": "100"}, cash="9000") == [
        Concentration("AAA", 0.25, 0.2)
    ]
    assert remark_on([], Side.SELL, "30", {"AAA": "100"}) == [Concentration("AAA", 0.3, 0.2)]


def test_working_orders_count_towards_the_share() -> None:
    state = AccountState(kind="cash", cash=D(10_000), settings=FREE)
    marks = {"AAA": D(100)}
    for qty in ("15", "10"):
        request = OrderRequest("AAA", Side.BUY, qty=D(qty))
        book.submit_order(state, request, InstrumentInfo("AAA"), D(100), marks, NOW, Effects())
    assert remarks_for(state, request, ref(), D(100), marks, NOW, None) == [Concentration("AAA", 0.25, 0.2)]


def test_reducing_a_large_position_is_not_remarked() -> None:
    large = [holding("AAA", "80", "100", 1)]
    assert remark_on(large, Side.SELL, "10", {"AAA": "100"}, cash="2000") == []


@pytest.mark.parametrize(
    ("instrument", "threshold"),
    [
        (ref("AAPL", name="Apple Inc."), "0.20"),
        (ref("BTC-USD", "crypto", "Bitcoin / US Dollar"), "0.20"),
        (ref("SPY", "etf", "State Street SPDR S&P 500 ETF Trust"), None),
        (ref("VTI", "etf", "Vanguard Total Stock Market ETF"), None),
        (ref("SYN-MKTX", "synthetic", "Synthetic Total Market ETF"), None),
        (ref("QQQ", "etf", "Invesco QQQ Trust, Series 1"), "0.40"),
        (ref("SYN-TECX", "synthetic", "Synthetic Technology Sector ETF"), "0.40"),
        (ref("SYN-ALFA", "synthetic", "Alfa Robotics"), "0.20"),
        (ref("JPST", "etf", "JPMorgan Ultra-Short Income ETF"), "0.40"),
        (ref("SHV", "etf", "iShares Short Treasury Bond ETF"), "0.40"),
        (ref("SH", "etf", "ProShares Short S&P500"), "0.20"),
        (ref("SSO", "etf", "ProShares Ultra S&P500"), "0.20"),
        (ref("SDS", "etf", "ProShares UltraShort S&P500"), "0.20"),
        (ref("TQQQ", "etf", "ProShares UltraPro QQQ"), "0.20"),
        (ref("SOXL", "etf", "Direxion Daily Semiconductor Bull 3X Shares"), "0.20"),
    ],
)
def test_funds_are_measured_by_what_they_hold(instrument: InstrumentRef, threshold: str | None) -> None:
    assert largest_share(instrument) == (None if threshold is None else D(threshold))


def test_adding_to_a_loser_is_remarked_from_five_percent_on() -> None:
    held = [holding("AAA", "10", "100", 5)]
    assert remark_on(held, Side.BUY, "1", {"AAA": "95.01"}) == []
    assert remark_on(held, Side.BUY, "1", {"AAA": "90"}) == [LosingPosition("AAA", 0.1, D(100), D(90))]
    assert remark_on(held, Side.BUY, "1", {"AAA": "110"}) == []
    assert remark_on(held, Side.SELL, "1", {"AAA": "90"}) == []


def test_adding_to_a_losing_short_position_counts_the_other_way_round() -> None:
    short = [holding("AAA", "-10", "100", 5)]
    assert remark_on(short, Side.SELL, "1", {"AAA": "110"}) == [LosingPosition("AAA", 0.1, D(100), D(110))]
    assert remark_on(short, Side.SELL, "1", {"AAA": "90"}) == []


def test_selling_a_winner_while_a_loser_has_been_held_much_longer() -> None:
    winner = holding("AAA", "10", "100", 10)
    prices = {"AAA": "120", "BBB": "80", "CCC": "80"}
    old, older = holding("BBB", "10", "100", 30), holding("CCC", "10", "100", 45.5)
    expected = WinnerSold("AAA", 0.2, 10, "CCC", 0.2, 45)
    assert remark_on([winner, old, older], Side.SELL, "5", prices) == [expected]
    assert remark_on([winner, old, older], Side.SELL, "5", prices, reduce_only=True) == [expected]
    # Not four weeks, not three times as long, no clear loss, no clear gain, or bought instead of sold.
    assert remark_on([holding("AAA", "10", "100", 2), holding("BBB", "10", "100", 27)], Side.SELL, "5", prices) == []
    assert remark_on([holding("AAA", "10", "100", 11), old], Side.SELL, "5", prices) == []
    assert remark_on([winner, old], Side.SELL, "5", {**prices, "BBB": "96"}) == []
    assert remark_on([winner, old], Side.SELL, "5", {**prices, "AAA": "104"}) == []
    assert remark_on([winner, old], Side.BUY, "1", prices) == []


def test_many_round_trips_come_last_and_need_twenty_executions() -> None:
    often = RecentTrading(round_trips=10, executions=20, costs=D(150), at_least=False)
    trips = ManyRoundTrips(20, 10, False, D(150), 0.015)
    assert remark_on([], Side.BUY, "1", {"AAA": "100"}, recent=often) == [trips]
    held = [holding("AAA", "30", "100", 5)]
    several = remark_on(held, Side.BUY, "5", {"AAA": "80"}, cash="7600", recent=often)
    assert [item.kind for item in several] == ["concentration", "losing_position", "many_round_trips"]
    for quiet in (
        RecentTrading(round_trips=9, executions=20, costs=D(150), at_least=False),
        RecentTrading(round_trips=10, executions=19, costs=D(150), at_least=False),
        RecentTrading(round_trips=10, executions=20, costs=D(0), at_least=False),
    ):
        assert remark_on([], Side.BUY, "1", {"AAA": "100"}, recent=quiet) == []


# --- habits -----------------------------------------------------------------------------------------


def fill(
    side: str, qty: str, price: str, day: float, *, symbol: str = "AAA", pnl: str = "0", **fields: Any
) -> Execution:
    return Execution(
        symbol=symbol,
        side=side,
        qty=D(qty),
        price=D(price),
        notional=D(qty) * D(price),
        commission=fields.pop("commission", D(1)),
        realized_pnl=D(pnl),
        ts=days_ago(100 - day),
        **fields,
    )


def view(symbol: str, qty: str, value: str, pnl: str) -> PositionView:
    return PositionView(
        symbol, D(qty), D(0), D(0), D(1), D(value), D(pnl), D(0), days_ago(3)
    )  # fmt: skip


def measured(fills: list[Execution], positions: list[PositionView], splits: list[SplitMark] | None = None) -> Habits:
    executions = Executions(fills, splits or [], complete=True)
    return habits(executions, positions, AccountSettings(), equity=D(10_000), average_equity=8_000.0)


def round_trip(day: float, held: float, pnl: str, **fields: Any) -> list[Execution]:
    return [fill("buy", "1", "100", day, **fields), fill("sell", "1", "100", day + held, pnl=pnl, **fields)]


def test_below_twenty_closed_round_trips_there_are_counts_only() -> None:
    fills = [item for number in range(19) for item in round_trip(number, 0.5, "10")]
    result = measured(fills, [view("BBB", "5", "2500", "-3")])
    assert (result.closed, result.winners, result.losers, result.open_losers, result.executions) == (19, 19, 0, 1, 38)
    assert result.traded_value == D(3800) and result.costs == D(38) + D("0.38")
    assert result.largest is not None and (result.largest.symbol, result.largest.share) == ("BBB", 0.25)
    figures = ("turnover", "costs_pct", "winners_held_days", "losers_held_days", "gains_realized", "losses_realized")
    assert [getattr(result, name) for name in figures] == [None] * 6


def test_the_figures_of_twenty_five_round_trips() -> None:
    """18 winners held one day, 7 losers held 4 days, 2 open winners and 1 open loser."""
    fills = [item for number in range(18) for item in round_trip(number, 1, "10", symbol=f"W{number}")]
    fills += [item for number in range(7) for item in round_trip(number, 4, "-10", symbol=f"L{number}")]
    fills.sort(key=lambda item: item.ts)
    positions = [view("X", "1", "10", "1"), view("Y", "-1", "-30", "2"), view("Z", "1", "20", "-1")]
    result = measured(fills, positions)
    assert (result.closed, result.winners, result.losers) == (25, 18, 7)
    assert (result.winners_held_days, result.losers_held_days) == (1.0, 4.0)
    assert result.gains_realized == 18 / 20
    assert result.losses_realized is None, "8 losers are too few for a share"
    assert result.turnover == 5000 / 8000 and result.costs_pct == pytest.approx((50 + 0.5) / 8000)
    assert result.largest is not None and (result.largest.symbol, result.largest.value) == ("Y", D(30))


def test_a_round_trip_ends_with_a_gain_after_commissions() -> None:
    result = measured(round_trip(1, 1, "2") + round_trip(3, 1, "2.01") + round_trip(5, 1, "1.99"), [])
    assert (result.closed, result.winners, result.losers) == (3, 1, 1)


def test_partial_fills_and_shorts_are_one_round_trip() -> None:
    fills = [
        fill("sell", "10", "50", 1),
        fill("sell", "5", "52", 2),
        fill("buy", "8", "45", 3, pnl="45.33"),
        fill("buy", "7", "40", 9, pnl="74.67"),
    ]
    [trip] = whole_trips(Executions(fills, [], complete=True), {})
    assert (trip.direction, trip.qty, trip.holding_seconds) == ("short", D(15), 8 * 86_400)
    assert measured(fills, []).winners == 1


def test_slippage_counts_as_a_cost_except_for_limit_orders() -> None:
    settings = AccountSettings(slippage_bps=D(10), crypto_slippage_bps=D(50))
    fills = [
        fill("buy", "10", "100", 1),
        fill("buy", "10", "100", 1, slipped=False),
        fill("buy", "10", "100", 1, is_crypto=True, commission=D(0)),
    ]
    assert trading_costs(fills, settings) == D(1) + D(1) + D(1) + D(5)


# --- a history that is cut off ------------------------------------------------------------------------


def closed_trips(trips: list[RoundTrip]) -> list[tuple[str, str, Decimal]]:
    return [(trip.symbol, trip.direction, trip.qty) for trip in trips if not trip.is_open]


def test_a_round_trip_that_began_before_the_executions_read_is_left_out() -> None:
    """10 were held already. Selling 4, then 11, closes them and opens a short position of 5."""
    fills = [
        fill("sell", "4", "10", 1),
        fill("sell", "11", "10", 2, commission=D(11)),
        fill("buy", "5", "10", 3),
        fill("buy", "2", "10", 4),
    ]
    trips = whole_trips(Executions(fills, [], complete=False), {"AAA": D(2)})
    assert closed_trips(trips) == [("AAA", "short", D(5))]
    assert trips[0].fees == D(5) + D(1), "the opening part of the commission of 11, and the closing one"
    assert [trip.qty for trip in trips if trip.is_open] == [D(2)]


def test_a_split_between_the_executions_read_is_undone_to_find_the_beginning() -> None:
    """3 held before; bought 7, split 3 for 1, sold 30: flat. Then a whole round trip of 6."""
    split = SplitMark("AAA", days_ago(100 - 2), D(3), D("0.000001"))
    fills = [
        fill("buy", "7", "90", 1),
        fill("sell", "30", "30", 3),
        fill("buy", "6", "30", 4),
        fill("sell", "6", "30", 5),
    ]
    trips = whole_trips(Executions(fills, [split], complete=False), {})
    assert closed_trips(trips) == [("AAA", "long", D(6))]


def test_a_split_that_leaves_a_fraction_does_not_hide_a_round_trip() -> None:
    """10 bought and split 1 for 3 are 3.333333, all of which is sold: a round trip from its beginning."""
    split = SplitMark("AAA", days_ago(100 - 2), D(1) / D(3), D("0.000001"))
    fills = [fill("buy", "10", "30", 1), fill("sell", "3.333333", "90", 3)]
    assert len(closed_trips(whole_trips(Executions(fills, [split], complete=False), {}))) == 1


@pytest.mark.parametrize("complete", [True, False])
def test_shares_sold_that_a_split_had_taken_away_before_are_no_short_sale(complete: bool) -> None:
    """20 bought, 1 for 10 of which nobody knew, 20 sold: 18 of them were none, and their price was taken back."""
    split = SplitMark("AAA", days_ago(100 - 2), D("0.1"), D("0.000001"), beyond=D(-18), returned=D(-16200))
    fills = [
        fill("buy", "20", "90", 1),
        fill("sell", "20", "900", 3, pnl="16200"),
        fill("buy", "3", "900", 4),
        fill("sell", "3", "900", 5),
    ]
    trips = whole_trips(Executions(fills, [split], complete=complete), {})
    assert closed_trips(trips) == [("AAA", "long", D(2)), ("AAA", "long", D(3))] and len(trips) == 2
    assert trips[0].realized_pnl == 0


@pytest.mark.parametrize("seed", range(20))
def test_a_cut_history_gives_the_round_trips_that_the_whole_one_gives_from_there_on(seed: int) -> None:
    rng = random.Random(seed)
    fills, held = [], {"AAA": D(0), "BBB": D(0)}
    for number in range(120):
        symbol, side = rng.choice(["AAA", "BBB"]), rng.choice(["buy", "sell"])
        item = fill(side, str(rng.randint(1, 4)), "10", number / 2, symbol=symbol)
        held[symbol] += item.qty if side == "buy" else -item.qty
        fills.append(item)
    cut = rng.randint(1, 100)
    whole = whole_trips(Executions(fills, [], complete=True), held)
    part = whole_trips(Executions(fills[cut:], [], complete=False), held)
    # The execution at which a trip through zero began may be the first one read.
    began = [trip for trip in whole if trip.entry_ts >= fills[cut].ts]
    key = lambda trip: (trip.symbol, trip.entry_ts, trip.qty, trip.fees, trip.exit_ts)  # noqa: E731
    assert sorted(map(key, (t for t in part if not t.is_open))) == sorted(map(key, (t for t in began if not t.is_open)))
    assert sum(t.is_open for t in part) == sum(t.is_open for t in began)
