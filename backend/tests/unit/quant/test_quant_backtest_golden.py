"""Golden backtests: small handcrafted bars whose outcome is computed by hand in the comments."""

from __future__ import annotations

import pytest
from quant_support import NO_COSTS, WHOLE_SHARES, config, day, flat, ohlc, signal_spec, stamp

from app.marketdata.types import ActionData
from app.quant.backtest import BacktestCancelled, BacktestError, run_backtest


def test_entry_fills_at_next_open_and_exit_signal_at_the_open_after():
    # Signal on the close of day 1 (11 > 10) -> buy at the open of day 2 (12): 5000 // 12 = 416 shares,
    # cost 4992, cash 5008. Exit signal on the close of day 3 (8.5 < 9) -> sold at the open of day 4 (8).
    bars = {"AAA": ohlc("AAA", [(9, 9, 9, 9), (10, 11, 10, 11), (12, 13, 12, 13), (13, 13, 8, 8.5), (8, 8, 8, 8)])}
    spec = signal_spec(signals={"long_entry": "close > 10", "long_exit": "close < 9"})
    result = run_backtest(spec, config(settings=WHOLE_SHARES), bars)

    assert list(result.equity.equity) == [10000, 10000, 5008 + 416 * 13, 5008 + 416 * 8.5, 5008 + 416 * 8]
    assert list(result.equity.cash) == [10000, 10000, 5008, 5008, 8336]
    entry, exit_ = result.orders
    assert (entry.ts, entry.side, entry.notional, entry.status, entry.avg_fill_price) == (
        stamp(1),
        "buy",
        5000.0,
        "filled",
        12.0,
    )
    assert (exit_.ts, exit_.side, exit_.qty, exit_.avg_fill_price) == (stamp(3), "sell", 416.0, 8.0)
    assert [(f.ts, f.side, f.qty, f.price) for f in result.fills] == [
        (stamp(2), "buy", 416, 12),
        (stamp(4), "sell", 416, 8),
    ]
    (trade,) = result.trades
    assert (trade.side, trade.entry_ts, trade.exit_ts, trade.bars_held, trade.exit_reason) == (
        "long",
        stamp(2),
        stamp(4),
        2,
        "signal",
    )
    assert trade.pnl == pytest.approx(416 * (8 - 12))
    assert trade.return_pct == pytest.approx(-4 / 12)
    assert result.metrics.trades == 1 and result.metrics.open_trades == 0
    assert result.metrics.total_return == pytest.approx(-0.1664)


@pytest.mark.parametrize(
    ("day2", "exit_price"),
    [((98, 99, 89, 91), 90.0), ((85, 86, 80, 82), 85.0)],
    ids=["stop touched inside the bar", "gap through the stop fills at the open"],
)
def test_stop_loss_is_placed_from_the_fill_price(day2, exit_price):
    # Entry: 5000 / 100 = 50 shares at the open of day 1; the 10 % stop sits at 90.
    bars = {"AAA": ohlc("AAA", [(100, 100, 100, 100), (100, 101, 99, 100), day2, (91, 91, 91, 91)])}
    result = run_backtest(signal_spec(risk={"stop_loss_pct": 0.1}), config(), bars)

    (trade,) = result.trades
    assert (trade.exit_reason, trade.exit_price, trade.exit_ts, trade.qty) == ("stop_loss", exit_price, stamp(2), 50)
    assert trade.pnl == pytest.approx(50 * (exit_price - 100))
    stop = next(order for order in result.orders if order.tag == "stop_loss")
    assert (stop.type, stop.stop_price, stop.parent_id, stop.status) == ("stop", 90.0, 1, "filled")
    assert result.equity.equity[-1] == pytest.approx(10000 + 50 * (exit_price - 100))


def test_take_profit_fills_at_its_limit():
    # 50 shares from 100; the 10 % target is a limit at 110, reached on day 2 (high 112).
    bars = {"AAA": ohlc("AAA", [(100, 100, 100, 100), (100, 101, 99, 100), (105, 112, 104, 111), (111, 111, 111, 111)])}
    result = run_backtest(signal_spec(risk={"take_profit_pct": 0.1, "stop_loss_pct": 0.2}), config(), bars)

    (trade,) = result.trades
    assert (trade.exit_reason, trade.exit_price, trade.pnl) == ("take_profit", 110.0, 500.0)
    # The stop-loss sibling is cancelled when the target fills.
    stop = next(order for order in result.orders if order.tag == "stop_loss")
    assert (stop.status, stop.reason) == ("canceled", "oco")
    assert list(result.equity.cash) == [10000, 5000, 10500, 10500]


def test_trailing_stop_follows_the_high_and_then_sells():
    # Entry at 100 on day 1 (high 101). Day 2 makes a high of 120 without touching 90.9, so the stop
    # trails to 108. Day 3 trades down to 107: sold at 108.
    rows = [(100, 100, 100, 100), (100, 101, 99, 100), (105, 120, 104, 118), (117, 118, 107, 109), (109, 109, 109, 109)]
    result = run_backtest(signal_spec(risk={"trailing_stop_pct": 0.1}), config(), {"AAA": ohlc("AAA", rows)})

    (trade,) = result.trades
    assert (trade.exit_reason, trade.exit_price, trade.exit_ts) == ("trailing_stop", 108.0, stamp(3))
    assert trade.pnl == pytest.approx(50 * 8)


def test_time_stop_closes_after_max_holding_bars():
    # Bought at the open of day 1; after two bars in the position (close of day 2) the exit is sent
    # and fills at the open of day 3.
    bars = {"AAA": flat("AAA", [100, 102, 104, 106, 108, 110])}
    result = run_backtest(signal_spec(risk={"max_holding_bars": 2}), config(), bars)

    (trade,) = result.trades
    assert (trade.exit_reason, trade.entry_ts, trade.exit_ts, trade.bars_held) == ("time_stop", stamp(1), stamp(3), 2)
    assert (trade.entry_price, trade.exit_price) == (102.0, 106.0)


def test_commission_and_slippage_are_charged_on_both_sides():
    # 10 bps slippage and 10 bps commission, whole shares.
    # Buy at 100 * 1.001 = 100.10: 5000 // 100.10 = 49 shares, cost 4904.90, commission 4.90.
    # Sell at 110 * 0.999 = 109.89: proceeds 5384.61, commission 5.38.
    settings = {"slippage_bps": "10", "allow_fractional": False, "commission": {"kind": "percent", "rate": "0.001"}}
    bars = {"AAA": flat("AAA", [100, 100, 120, 110, 110])}
    spec = signal_spec(signals={"long_entry": "close > 99 and close < 101", "long_exit": "close > 115"})
    result = run_backtest(spec, config(settings=settings), bars)

    assert [(f.qty, f.price, f.commission) for f in result.fills] == [(49, 100.1, 4.9), (49, 109.89, 5.38)]
    assert result.equity.cash[1] == pytest.approx(10000 - 4904.90 - 4.90)
    assert result.equity.cash[-1] == pytest.approx(10000 - 4904.90 - 4.90 + 5384.61 - 5.38)
    (trade,) = result.trades
    assert trade.pnl == pytest.approx(5384.61 - 4904.90 - 4.90 - 5.38)
    assert trade.commission == pytest.approx(10.28)
    assert result.metrics.fees == pytest.approx(10.28)
    assert result.per_symbol[0].fees == pytest.approx(10.28)


def test_dividend_is_paid_to_positions_held_before_the_ex_date():
    # 50 shares are bought at the open of day 1. A dividend with ex-date day 1 is not received (the
    # shares were not held at the previous close); the one with ex-date day 3 pays 50 * 1.50 = 75.
    bars = {"AAA": flat("AAA", [100, 100, 100, 100, 100])}
    actions = [
        ActionData("AAA", day(1), "dividend", 2.0),
        ActionData("AAA", day(3), "dividend", 1.5),
        ActionData("AAA", day(3), "split", 2.0),  # bars are split-adjusted: ignored
        ActionData("ZZZ", day(3), "dividend", 9.0),  # not a traded symbol
    ]
    result = run_backtest(signal_spec(), config(), bars, actions=actions)

    assert list(result.equity.cash) == [10000, 5000, 5000, 5075, 5075]
    assert list(result.equity.equity) == [10000, 10000, 10000, 10075, 10075]
    assert result.metrics.dividends == 75
    assert (result.per_symbol[0].dividends, result.per_symbol[0].pnl) == (75, 75)
    # The position is still open at the end: marked, not closed.
    (trade,) = result.trades
    assert (trade.open, trade.exit_reason, trade.exit_price, trade.pnl) == (True, "end_of_test", 100.0, 0.0)
    assert result.metrics.trades == 0 and result.metrics.open_trades == 1


def test_short_sale_on_a_margin_account_with_borrow_fees():
    # Borrow fee 36 % a year = 0.1 % of the short market value per calendar day (actual/360).
    # Short 50 at 100 on day 1: cash 15000. Fees at the closes: 5.00 (5000), 4.50 (4500), 4.20 (4200).
    # Exit signal on day 3 (close 84 < 85): covered at the open of day 4 (82) for 4100.
    settings = {**NO_COSTS, "allow_short": True, "borrow_rate_apr": "0.36"}
    rows = [(100, 100, 100, 100), (100, 100, 100, 100), (95, 96, 89, 90), (84, 85, 80, 84), (82, 82, 82, 82)]
    spec = signal_spec(signals={"short_entry": "close > 99 and close < 101", "short_exit": "close < 85"})
    result = run_backtest(spec, config(account_kind="margin", settings=settings), {"AAA": ohlc("AAA", rows)})

    assert list(result.equity.cash) == pytest.approx([10000, 14995, 14990.5, 14986.3, 10886.3])
    assert list(result.equity.equity) == pytest.approx([10000, 9995, 10490.5, 10786.3, 10886.3])
    (trade,) = result.trades
    assert (trade.side, trade.entry_price, trade.exit_price, trade.pnl, trade.exit_reason) == (
        "short",
        100.0,
        82.0,
        900.0,
        "signal",
    )
    assert result.metrics.financing == pytest.approx(-13.70)
    assert result.equity.exposure[1] == pytest.approx(5000 / 9995)


@pytest.mark.parametrize("kind", ["cash", "margin"])
def test_short_entry_is_refused_where_short_selling_is_not_allowed(kind):
    bars = {"AAA": flat("AAA", [100, 100, 100])}
    spec = signal_spec(signals={"short_entry": "close > 99", "short_exit": "close < 85"})
    result = run_backtest(spec, config(account_kind=kind), bars)

    assert {order.status for order in result.orders} == {"rejected"}
    assert {order.reason for order in result.orders} == {"insufficient_position"}
    assert (
        "2 orders were refused: short selling was not allowed in this test. "
        "It takes a margin account with “Allow short selling” switched on."
    ) in result.warnings
    assert not any("insufficient_position" in warning for warning in result.warnings)
    assert list(result.equity.equity) == [10000, 10000, 10000]


def test_entries_that_are_too_small_are_named_in_the_remarks():
    bars = {"AAA": flat("AAA", [100, 100, 100, 100])}
    spec = signal_spec(sizing={"method": "fixed_notional", "value": 60, "max_positions": 1})
    result = run_backtest(spec, config(settings=WHOLE_SHARES), bars)
    assert result.fills == () and {order.status for order in result.orders} == {"canceled"}
    assert (
        "3 orders did not fill: the amount was too small for the smallest quantity the account may trade."
    ) in result.warnings

    # One share is affordable at the close of 9000, none at the open of 11000.
    bars = {"AAA": flat("AAA", [9000, 11000, 11000])}
    spec = signal_spec(signals={"long_entry": "close < 10000"}, sizing={"method": "fixed_qty", "value": 1})
    result = run_backtest(spec, config(settings=WHOLE_SHARES), bars)
    assert result.fills == ()
    assert "1 order did not fill: the account could not pay for the smallest quantity it may trade." in result.warnings


def test_fixed_weight_rebalance_restores_the_weights():
    # 60/40 with a 2 % cash buffer, rebalanced every 2 bars, fractional shares.
    # Day 0 decision: buy 5880 of AAA and 3920 of BBB -> day 1: 58.8 AAA at 100, 78.4 BBB at 50, cash 200.
    # Day 2 close: AAA 120 -> equity 200 + 7056 + 3920 = 11176; targets 6571.488 and 4380.992.
    # Day 3 open: sell 484.512 / 120 = 4.0376 AAA (+484.51), buy 460.99 of BBB = 9.2198 shares.
    bars = {"AAA": flat("AAA", [100, 100, 120, 120, 120]), "BBB": flat("BBB", [50, 50, 50, 50, 50])}
    spec = {
        "name": "sixty forty",
        "mode": "rebalance",
        "universe": ["AAA", "BBB"],
        "rebalance": {
            "schedule": "every_n_bars",
            "every_n_bars": 2,
            "weighting": "fixed",
            "weights": {"AAA": 0.6, "BBB": 0.4},
            "cash_buffer": 0.02,
        },
    }
    result = run_backtest(spec, config(), bars)

    assert [(o.ts, o.symbol, o.side, o.status) for o in result.orders] == [
        (stamp(0), "AAA", "buy", "filled"),
        (stamp(0), "BBB", "buy", "filled"),
        (stamp(2), "AAA", "sell", "filled"),  # sells are submitted before buys
        (stamp(2), "BBB", "buy", "filled"),
    ]
    assert [(f.symbol, f.qty, f.price) for f in result.fills] == [
        ("AAA", 58.8, 100),
        ("BBB", 78.4, 50),
        ("AAA", 4.0376, 120),
        ("BBB", 9.2198, 50),
    ]
    assert list(result.equity.cash) == pytest.approx([10000, 200, 200, 223.52, 223.52])
    assert result.equity.equity[2] == pytest.approx(11176)
    held_aaa, held_bbb = (58.8 - 4.0376) * 120, (78.4 + 9.2198) * 50
    assert held_aaa / result.equity.equity[3] == pytest.approx(0.588, abs=1e-4)
    assert held_bbb / result.equity.equity[3] == pytest.approx(0.392, abs=1e-4)
    assert result.trades[0].exit_reason == "rebalance"


def test_cash_account_rotates_fully_at_one_open():
    # Top-1 momentum rotation, 2 % cash buffer. Day 1 decision: AAA leads -> day 2: 9800 / 110 = 89.090909
    # shares, cash 200. Day 3 decision: BBB leads; equity 200 + 8909.09 = 9109.09, target 8926.91.
    # Day 4 open: AAA sold for 8909.09, then 8926.91 / 55 = 162.307454 BBB are bought: cash 182.18.
    bars = {"AAA": flat("AAA", [100, 110, 110, 100, 100, 100]), "BBB": flat("BBB", [50, 50, 50, 55, 55, 55])}
    spec = {
        "name": "rotation",
        "mode": "rebalance",
        "universe": ["AAA", "BBB"],
        "rebalance": {
            "schedule": "every_n_bars",
            "every_n_bars": 2,
            "rank_by": "roc(close, 1)",
            "top_n": 1,
            "weighting": "equal",
            "cash_buffer": 0.02,
        },
    }
    result = run_backtest(spec, config(start=1), bars)

    assert all(order.status == "filled" for order in result.orders)
    assert [(f.ts, f.symbol, f.side, f.qty) for f in result.fills] == [
        (stamp(2), "AAA", "buy", 89.090909),
        (stamp(4), "AAA", "sell", 89.090909),
        (stamp(4), "BBB", "buy", 162.307454),
    ]
    assert list(result.equity.cash) == pytest.approx([10000, 200, 200, 182.18, 182.18])
    assert result.equity.equity[-1] == pytest.approx(182.18 + 162.307454 * 55, abs=0.01)
    assert result.final_state["last_rebalance_ts"] == stamp(3)


def test_warm_up_bars_feed_indicators_but_are_never_traded():
    # sma(close, 3) needs three bars. The rule is true from day 2 on, but the test starts on day 4:
    # the first order is decided on day 4 and fills on day 5.
    bars = {"AAA": flat("AAA", [100, 101, 102, 103, 104, 105, 106])}
    spec = signal_spec(signals={"long_entry": "close > sma(close, 3)"})
    result = run_backtest(spec, config(start=4), bars)

    assert (result.start, result.end, len(result.equity)) == (day(4), day(6), 3)
    assert [(o.ts, o.status) for o in result.orders] == [(stamp(4), "filled")]
    assert [(f.ts, f.price) for f in result.fills] == [(stamp(5), 105.0)]
    # Without history before the start the same rule cannot fire before day 2 + warm-up.
    cold = run_backtest(spec, config(start=0), bars)
    assert cold.orders[0].ts == stamp(2)


def test_symbol_without_a_bar_cannot_trade_on_that_date():
    # BBB has no bar on day 2. AAA defines the calendar; BBB's order from day 1 expires unfilled and
    # the entry is repeated on day 3, when BBB trades again.
    bars = {"AAA": flat("AAA", [10, 10, 10, 10, 10, 10]), "BBB": flat("BBB", [100, 100, 100, 100, 100], skip=[2])}
    spec = signal_spec(universe=["AAA", "BBB"])
    result = run_backtest(spec, config(start=1), bars)

    statuses = [(o.ts, o.symbol, o.status) for o in result.orders]
    assert statuses == [(stamp(1), "BBB", "expired"), (stamp(3), "BBB", "filled")]
    assert [(f.ts, f.symbol) for f in result.fills] == [(stamp(4), "BBB")]


def test_drawdown_stop_flattens_and_halts():
    # 50 shares from 100. On day 2 the close of 70 puts equity at 8500, 15 % below the peak: the
    # position is sold at the next open and the strategy never trades again, although the entry rule
    # is true again on days 4 and 5.
    bars = {"AAA": flat("AAA", [100, 100, 70, 70, 100, 100, 100])}
    result = run_backtest(signal_spec(risk={"max_drawdown_stop_pct": 0.1}), config(), bars)

    (trade,) = result.trades
    assert (trade.exit_reason, trade.exit_ts, trade.pnl) == ("drawdown_stop", stamp(3), -1500.0)
    assert len(result.orders) == 2
    assert result.final_state["halted"] is True
    assert any("drawdown stop" in warning.lower() for warning in result.warnings)


def test_window_errors_and_cancellation():
    bars = {"AAA": flat("AAA", [100, 100, 100])}
    with pytest.raises(BacktestError, match="no bars between"):
        run_backtest(signal_spec(), config(start=30), bars)
    with pytest.raises(BacktestError, match="no market data"):
        run_backtest(signal_spec(), config(), {})
    with pytest.raises(BacktestCancelled):
        run_backtest(signal_spec(), config(), bars, should_cancel=lambda: True)
    seen: list[float] = []
    run_backtest(signal_spec(), config(), bars, progress=seen.append)
    assert seen[-1] == 1.0 and seen == sorted(seen)


# ------------------------------------------------------------------------- order of events, calendars


@pytest.mark.parametrize(
    ("day4", "resting_level"),
    [((103, 120, 102, 102), "take-profit at 112.2"), ((103, 104, 90, 102), "stop-loss at 96.9")],
)
def test_an_exit_at_the_open_comes_before_the_levels_inside_the_bar(day4, resting_level):
    # The exit rule fires at the close of day 3, so the position is sold at the open of day 4 (103). What the
    # bar does afterwards (it reaches a bracket level) can no longer concern it.
    rows = [(100, 100, 100, 100), (100, 101, 100, 101), (102, 103, 101, 102), (102, 104, 101, 103), day4]
    spec = signal_spec(
        signals={"long_entry": "close == 101", "long_exit": "close == 103"},
        risk={"stop_loss_pct": 0.05, "take_profit_pct": 0.1},
    )
    (trade,) = run_backtest(spec, config(), {"AAA": ohlc("AAA", rows)}).trades
    assert (trade.entry_price, trade.exit_price, trade.exit_reason) == (102.0, 103.0, "signal"), resting_level


def weekdays(symbol, closes):
    """Bars on the weekdays from Monday 2024-01-01."""
    weekend = [d for d in range(len(closes) * 2) if d % 7 >= 5]
    return flat(symbol, closes, skip=weekend[: (len(closes) - 1) // 5 * 2])


def test_an_exchange_order_waits_over_the_weekend_of_a_24x7_instrument():
    # The stock's Friday decisions (days 4 and 11) meet weekend bars that only the coin has.
    stock = weekdays("AAA", [100.0] * 4 + [101.0] + [102.0] * 4 + [103.0] + [104.0] * 5)
    coin = flat("BTC-USD", [50.0] * 21)
    spec = signal_spec(universe=["AAA", "BTC-USD"], signals={"long_entry": "close == 101", "long_exit": "close == 103"})
    result = run_backtest(spec, config(), {"AAA": stock, "BTC-USD": coin})
    assert [(o.ts, o.status) for o in result.orders] == [(stamp(4), "filled"), (stamp(11), "filled")]
    assert [f.ts for f in result.fills] == [stamp(7), stamp(14)]
    (trade,) = result.trades
    assert trade.bars_held == 5  # the stock's own bars

    timed = signal_spec(universe=["AAA", "BTC-USD"], signals={"long_entry": "close == 101"})
    timed["risk"] = {"max_holding_bars": 3}
    (trade,) = run_backtest(timed, config(), {"AAA": stock, "BTC-USD": coin}).trades
    assert (trade.entry_ts, trade.exit_ts, trade.exit_reason) == (stamp(7), stamp(10), "time_stop")


@pytest.mark.parametrize("schedule", ["daily", "weekly", "monthly"])
def test_a_rebalance_never_sells_a_stock_because_its_market_is_closed(schedule):
    # 2024-06-01 and 2024-09-01 are weekend days: a monthly rebalance falls on them for the coin.
    bars = {"AAA": weekdays("AAA", [100.0] * 200), "BTC-USD": flat("BTC-USD", [50.0] * 278)}
    spec = {
        "name": "mix",
        "mode": "rebalance",
        "universe": ["AAA", "BTC-USD"],
        "rebalance": {"schedule": schedule, "weighting": "equal"},
    }
    result = run_backtest(spec, config(), bars)
    assert [(o.symbol, o.side, o.status) for o in result.orders] == [
        ("AAA", "buy", "filled"),
        ("BTC-USD", "buy", "filled"),
    ]


@pytest.mark.parametrize("kind", ["cash", "margin"])
def test_a_rotation_over_a_weekend_buys_with_the_proceeds_of_its_sale(kind):
    # The monthly rotation from the stock to the coin is decided on Friday 2024-03-01 (day 60). The stock can be
    # sold on Monday only; the coin, which trades on Saturday, is paid for by that sale.
    coin = flat("BTC-USD", [50.0] * 50 + [200.0] * 40)
    spec = {
        "name": "rotation",
        "mode": "rebalance",
        "universe": ["AAA", "BTC-USD"],
        "rebalance": {"schedule": "monthly", "rank_by": "close", "top_n": 1},
    }
    result = run_backtest(spec, config(account_kind=kind), {"AAA": weekdays("AAA", [100.0] * 64), "BTC-USD": coin})
    assert [(o.symbol, o.side, o.ts, o.status) for o in result.orders[1:]] == [
        ("AAA", "sell", stamp(60), "filled"),
        ("BTC-USD", "buy", stamp(60), "filled"),
    ]
    assert [f.ts for f in result.fills[1:]] == [stamp(63), stamp(63)]
    assert max(result.equity.exposure) <= 1.0


def test_a_rebalance_goes_on_after_the_data_of_the_only_stock_has_ended():
    # The stock stops trading on day 11; more than a week later its silence is no holiday any more.
    bars = {"AAA": weekdays("AAA", [100.0] * 10), "BTC-USD": flat("BTC-USD", [50.0 + (d % 9) for d in range(60)])}
    spec = {
        "name": "mix",
        "mode": "rebalance",
        "universe": ["AAA", "BTC-USD"],
        "rebalance": {"schedule": "daily", "weighting": "equal"},
    }
    result = run_backtest(spec, config(), bars)
    late = {o.ts for o in result.orders if o.symbol == "BTC-USD" and o.ts > stamp(19)}
    assert len(late) > 20
    assert not any(o.symbol == "AAA" and o.ts > stamp(11) for o in result.orders)


def test_financing_is_charged_for_the_nights_a_position_is_held():
    # Short from the open of Monday (day 7) to the open of Friday (day 11): four nights. The weekend before
    # and the weekend after are not financed.
    closes = [100.0] * 4 + [101.0] + [100.0] * 3 + [103.0] + [100.0] * 6
    spec = signal_spec(signals={"short_entry": "close == 101", "short_exit": "close == 103"})
    settings = {"slippage_bps": "0", "allow_short": True, "borrow_rate_apr": "0.36"}
    result = run_backtest(spec, config(account_kind="margin", settings=settings), {"AAA": weekdays("AAA", closes)})
    assert [f.ts for f in result.fills] == [stamp(7), stamp(11)]
    shares = result.fills[0].qty
    nights = [100.0, 100.0, 100.0, 103.0]
    assert result.metrics.financing == pytest.approx(-sum(shares * close * 0.001 for close in nights), abs=0.03)


@pytest.mark.parametrize("kind", ["cash", "margin"])
@pytest.mark.parametrize("weighting", ["equal", "score"])
def test_a_holding_without_a_bar_on_the_rebalance_date_is_left_alone(kind, weighting):
    # BBB is halted on day 4 (the exchange is open: AAA trades), which is a rebalance date.
    bars = {"AAA": flat("AAA", [100.0] * 13), "BBB": flat("BBB", [50.0] * 12, skip=[4])}
    spec = {
        "name": "pair",
        "mode": "rebalance",
        "universe": ["AAA", "BBB"],
        "rebalance": {
            "schedule": "every_n_bars",
            "every_n_bars": 4,
            "weighting": weighting,
            "rank_by": "close * 0 + 1",
        },
    }
    result = run_backtest(spec, config(account_kind=kind), bars)
    assert [(o.symbol, o.side) for o in result.orders] == [("AAA", "buy"), ("BBB", "buy")]


def test_a_halted_holding_and_its_successor_do_not_add_up_to_more_than_the_target():
    # BBB leads and holds the whole account when it is halted on the rebalance date of day 4. AAA leads now, but
    # BBB cannot be sold: a margin account must not borrow to hold both.
    bars = {"AAA": flat("AAA", [100.0] * 13), "BBB": flat("BBB", [200.0] * 12, skip=[4])}
    spec = {
        "name": "leader",
        "mode": "rebalance",
        "universe": ["AAA", "BBB"],
        "rebalance": {"schedule": "every_n_bars", "every_n_bars": 4, "rank_by": "close", "top_n": 1},
    }
    result = run_backtest(spec, config(account_kind="margin", end=day(7)), bars)
    assert [(o.symbol, o.side) for o in result.orders] == [("BBB", "buy")]
    assert max(result.equity.exposure) <= 1.0 and min(result.equity.cash) >= 0


@pytest.mark.parametrize(("bars", "projected"), [(365, True), (366, False)])
def test_a_test_of_less_than_a_year_says_that_its_cagr_is_a_projection(bars, projected):
    result = run_backtest(signal_spec(), config(), {"AAA": flat("AAA", [100] * bars)})
    assert any("less than a year" in warning for warning in result.warnings) is projected
