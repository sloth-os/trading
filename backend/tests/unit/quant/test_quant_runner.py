"""The strategy runner: alignment in ``prepare`` and the decision rules of ``decide``."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import numpy as np
import pytest
from quant_support import day, flat, ohlc, signal_spec, stamp

from app.engine import book
from app.engine.types import AccountSettings, AccountState, Effects, InstrumentInfo, OrderRequest, OrderType, Side
from app.quant.compiler import SpecError
from app.quant.runner import (
    Bracket,
    OrderIntent,
    PortfolioView,
    PositionView,
    StrategyRunner,
    WorkingOrderView,
    portfolio_view,
    submit_intents,
    to_order_request,
)

CASH = PortfolioView(equity=10_000.0, cash=10_000.0, buying_power=10_000.0)


def holding(symbol: str, qty: float, opened: int, *, equity: float = 10_000.0, cash: float = 5_000.0) -> PortfolioView:
    return PortfolioView(equity, cash, cash, {symbol: PositionView(qty, 100.0, stamp(opened))})


# ---------------------------------------------------------------------------------------------- prepare


def test_master_calendar_is_the_union_and_gaps_carry_the_last_close():
    bars = {"AAA": flat("AAA", [10, 11, 12, 13]), "BBB": flat("BBB", [20, 21, 23], skip=[1])}
    runner = StrategyRunner(signal_spec(universe=["AAA", "BBB"], signals={"long_entry": "close > lag(close, 1)"}))
    prepared = runner.prepare(bars)

    assert list(prepared.ts) == [stamp(0), stamp(1), stamp(2), stamp(3)]
    b = prepared.data["BBB"]
    assert list(b.has_bar) == [True, False, True, True]
    assert np.isnan(b.close[1]) and list(b.mark) == [20, 20, 21, 23]
    # BBB is evaluated on its own bars: day 2 is compared with day 0, its previous bar.
    assert list(b.rules["long_entry"]) == [False, False, True, True]
    assert list(prepared.data["AAA"].rules["long_entry"]) == [False, True, True, True]
    assert (prepared.index_on_or_after(day(2)), prepared.index_at_or_before(day(9))) == (2, 3)


def test_reference_indicator_is_aligned_by_date_and_forward_filled():
    # REF has no bar on day 2 and starts one day late; its condition is carried to AAA's dates.
    bars = {"AAA": flat("AAA", [10, 10, 10, 10, 10]), "REF": flat("REF", [5, 9, 9], first_day=1, skip=[2])}
    spec = signal_spec(
        indicators={"risk_on": {"symbol": "REF", "expr": "close > 6"}, "ref_close": {"symbol": "REF", "expr": "close"}},
        signals={"long_entry": "risk_on"},
        plots=["ref_close"],
    )
    runner = StrategyRunner(spec)
    assert (runner.symbols, runner.data_symbols) == (("AAA",), ("AAA", "REF"))
    prepared = runner.prepare(bars)

    a = prepared.data["AAA"]
    assert list(prepared.ts) == [stamp(i) for i in range(5)]  # REF adds no dates of its own
    np.testing.assert_array_equal(a.plots["ref_close"], [np.nan, 5, 5, 9, 9])
    assert list(a.rules["long_entry"]) == [False, False, False, True, True]
    # A reference symbol without any data never signals.
    empty = runner.prepare({"AAA": bars["AAA"]})
    assert not empty.data["AAA"].rules["long_entry"].any()


def test_warm_up_bars_never_signal_even_for_negated_conditions():
    # not (close > sma) would be true while the average is undefined; the warm-up mask keeps it false.
    bars = {"AAA": flat("AAA", [10, 9, 8, 7, 6, 5])}
    runner = StrategyRunner(signal_spec(signals={"long_entry": "not (close > sma(close, 3))"}))
    prepared = runner.prepare(bars)

    assert runner.warmup_bars == 2
    assert list(prepared.data["AAA"].rules["long_entry"]) == [False, False, True, True, True, True]
    assert list(prepared.data["AAA"].ready) == [False, False, True, True, True, True]


def test_unusable_specs_and_overrides_raise_spec_errors():
    with pytest.raises(SpecError) as caught:
        StrategyRunner(signal_spec(signals={"long_entry": "close >"}))
    assert caught.value.issues[0].path == "$.signals.long_entry"
    with pytest.raises(SpecError, match=r"\$\.params"):
        StrategyRunner(signal_spec(), {"nope": 1})
    with pytest.raises(SpecError, match="duplicates"):
        StrategyRunner(signal_spec(), symbols=["AAA", "AAA"])
    with pytest.raises(SpecError, match="unknown field"):
        StrategyRunner({**signal_spec(), "extra": 1})
    with pytest.raises(ValueError, match="not strictly ascending"):
        StrategyRunner(signal_spec()).prepare(
            {
                "AAA": flat("AAA", [1, 2])
                .slice(0, 2)
                .__class__(
                    symbol="AAA",
                    ts=np.array([stamp(1), stamp(0)]),
                    open=np.ones(2),
                    high=np.ones(2),
                    low=np.ones(2),
                    close=np.ones(2),
                    volume=np.ones(2),
                )
            }
        )
    overridden = StrategyRunner(signal_spec(params={"level": {"value": 99}}), {"level": 50}, symbols=["XXX", "YYY"])
    assert overridden.params == {"level": 50.0} and overridden.symbols == ("XXX", "YYY")


# ---------------------------------------------------------------------------------------- signals mode


def three_symbols(**spec_overrides):
    """AAA, BBB and CCC all signal an entry on day 1; their one-bar returns rank CCC > AAA > BBB."""
    bars = {"AAA": flat("AAA", [100, 110]), "BBB": flat("BBB", [100, 105]), "CCC": flat("CCC", [100, 120])}
    spec = signal_spec(
        universe=["AAA", "BBB", "CCC"],
        signals={"long_entry": "close > lag(close, 1)", "rank_by": "roc(close, 1)"},
        sizing={"method": "percent_equity", "value": 0.3, "max_positions": 2},
    )
    spec.update(spec_overrides)
    runner = StrategyRunner(spec)
    return runner, runner.prepare(bars)


def test_candidates_are_ranked_and_limited_by_max_positions():
    runner, prepared = three_symbols()
    decision = runner.decide(prepared, 1, CASH, {})

    assert [(i.symbol, i.side, i.notional, i.tag, i.ref_price) for i in decision.intents] == [
        ("CCC", "buy", 3000.0, "entry_long", 120.0),
        ("AAA", "buy", 3000.0, "entry_long", 110.0),
    ]
    assert decision.fired == {"CCC": ["long_entry"], "AAA": ["long_entry"]}
    assert decision.notes == ["BBB: long_entry ignored, max_positions (2) reached"]
    assert decision.state == {"halted": False, "peak_equity": 10_000.0, "last_rebalance_ts": None}
    assert runner.decide(prepared, 0, CASH, {}).intents == []  # nothing is defined on the first bar


def test_open_and_pending_positions_take_slots_and_are_not_added_to():
    runner, prepared = three_symbols()
    view = PortfolioView(
        10_000.0,
        7_000.0,
        7_000.0,
        positions={"CCC": PositionView(25.0, 120.0, stamp(1))},
        working=(WorkingOrderView("AAA", "buy", "market", False),),
    )
    decision = runner.decide(prepared, 1, view, {})
    # CCC is held (no pyramiding), AAA has a pending entry: both slots are taken.
    assert decision.intents == []
    assert decision.notes == ["BBB: long_entry ignored, max_positions (2) reached"]


def test_entries_are_cut_to_buying_power_or_skipped():
    runner, prepared = three_symbols()
    low = PortfolioView(equity=10_000.0, cash=4_000.0, buying_power=4_000.0)
    decision = runner.decide(prepared, 1, low, {})
    # First entry 3000; the second gets what is left of 4000 * 0.995 = 980, less than half of 3000.
    assert [(i.symbol, i.notional) for i in decision.intents] == [("CCC", 3000.0)]
    assert "AAA: long_entry skipped, not enough buying power" in decision.notes[0]


@pytest.mark.parametrize(
    ("sizing", "risk", "expected"),
    [
        ({"method": "fixed_notional", "value": 2500}, {}, {"notional": 2500.0}),
        ({"method": "fixed_qty", "value": 7}, {}, {"qty": 7}),
        ({"method": "percent_equity", "value": 0.5, "max_position_pct": 0.2}, {}, {"notional": 2000.0}),
        # risk 1 % of 10000 = 100 with an 8 % stop -> a position of 1250
        ({"method": "risk_based", "risk_pct": 0.01}, {"stop_loss_pct": 0.08}, {"notional": 1250.0}),
        ({"method": "fixed_qty", "value": 100}, {}, {"notional": 9950.0}),  # 12000 wanted, buying power caps
    ],
)
def test_sizing_methods(sizing, risk, expected):
    runner, prepared = three_symbols(sizing={**sizing, "max_positions": 1}, risk=risk)
    (intent,) = runner.decide(prepared, 1, CASH, {}).intents
    assert intent.symbol == "CCC"
    assert {"qty": intent.qty, "notional": intent.notional} == {"qty": None, "notional": None, **expected}


def test_atr_stop_and_brackets_are_resolved_at_decision_time():
    # True ranges 4, 6, 8 -> ATR(2) on day 2 is the Wilder average (5 + 8) / 2 = 6.5 (seeded with (4 + 6) / 2).
    rows = [(100, 102, 98, 100), (100, 104, 98, 100), (100, 104, 96, 100)]
    spec = signal_spec(
        signals={"long_entry": "close > 99", "short_entry": "close < 0"},
        sizing={"method": "risk_based", "risk_pct": 0.013, "max_positions": 1},
        risk={"atr_stop_multiple": 2, "atr_period": 2, "take_profit_pct": 0.5},
    )
    runner = StrategyRunner(spec)
    prepared = runner.prepare({"AAA": ohlc("AAA", rows)})
    assert prepared.data["AAA"].atr[2] == pytest.approx(6.5)
    assert runner.decide(prepared, 0, CASH, {}).intents == []  # the ATR is not defined yet

    (intent,) = runner.decide(prepared, 2, CASH, {}).intents
    # Stop distance 2 * 6.5 = 13 % of the close; risk 130 / 0.13 = a position of 1000.
    assert intent.bracket == Bracket(stop_loss_pct=pytest.approx(0.13), take_profit_pct=0.5)
    assert intent.notional == pytest.approx(1000.0)

    wide = StrategyRunner(
        {**spec, "risk": {"trailing_stop_pct": 0.1, "take_profit_pct": 2.0}, "sizing": {"value": 0.1}}
    )
    (intent,) = wide.decide(wide.prepare({"AAA": ohlc("AAA", rows)}), 2, CASH, {}).intents
    # A target of +200 % cannot be a fraction of the fill price for the engine: it becomes a price.
    assert intent.bracket == Bracket(take_profit_price=300.0, trailing_pct=0.1)


def test_exit_rule_time_stop_and_same_bar_conflicts():
    bars = {"AAA": flat("AAA", [100, 100, 100, 100, 80, 100])}
    spec = signal_spec(
        signals={"long_entry": "close > 99", "long_exit": "close < 90 or close > 99"}, risk={"max_holding_bars": 3}
    )
    runner = StrategyRunner(spec)
    prepared = runner.prepare(bars)

    # Entry and exit rule are both true: no entry.
    assert runner.decide(prepared, 0, CASH, {}).intents == []
    # Held since day 3; on day 4 the exit rule fires.
    decision = runner.decide(prepared, 4, holding("AAA", 50, 3), {})
    assert [(i.side, i.qty, i.reduce_only, i.tag) for i in decision.intents] == [("sell", 50, True, "exit_signal")]
    assert decision.fired == {"AAA": ["long_exit"]}

    patient = StrategyRunner({**spec, "signals": {"long_entry": "close > 99", "long_exit": "close < 50"}})
    prepared = patient.prepare(bars)
    assert patient.decide(prepared, 2, holding("AAA", 50, 1), {}).intents == []  # two bars held
    (intent,) = patient.decide(prepared, 3, holding("AAA", 50, 1), {}).intents  # three bars held
    assert (intent.tag, intent.reduce_only) == ("time_stop", True)
    # A closing order that is already working is not sent twice.
    closing = PortfolioView(
        10_000.0,
        5_000.0,
        5_000.0,
        {"AAA": PositionView(50, 100.0, stamp(1))},
        (WorkingOrderView("AAA", "sell", "market", True),),
    )
    assert patient.decide(prepared, 3, closing, {}).intents == []


def test_short_side_and_conflicting_entries():
    bars = {"AAA": flat("AAA", [100, 100, 100])}
    spec = signal_spec(signals={"short_entry": "close > 99", "short_exit": "close < 90"})
    runner = StrategyRunner(spec)
    (intent,) = runner.decide(runner.prepare(bars), 1, CASH, {}).intents
    assert (intent.side, intent.tag, intent.notional) == ("sell", "entry_short", 5000.0)
    cover = StrategyRunner({**spec, "signals": {"short_entry": "close < 0", "short_exit": "close > 99"}})
    (intent,) = cover.decide(cover.prepare(bars), 1, holding("AAA", -50, 0), {}).intents
    assert (intent.side, intent.qty, intent.reduce_only) == ("buy", 50, True)
    both = StrategyRunner({**spec, "signals": {"short_entry": "close > 99", "long_entry": "close > 99"}})
    decision = both.decide(both.prepare(bars), 1, CASH, {})
    assert decision.intents == [] and "both true" in decision.notes[0]


def test_drawdown_stop_halts_flattens_and_stays_halted():
    bars = {"AAA": flat("AAA", [100, 100, 100, 100])}
    runner = StrategyRunner(signal_spec(risk={"max_drawdown_stop_pct": 0.2}))
    prepared = runner.prepare(bars)

    state = runner.decide(prepared, 0, holding("AAA", 50, 0, equity=10_000.0), {}).state
    calm = runner.decide(prepared, 1, holding("AAA", 50, 0, equity=8_500.0), state)
    assert calm.state == {"halted": False, "peak_equity": 10_000.0, "last_rebalance_ts": None}
    hit = runner.decide(prepared, 2, holding("AAA", 50, 0, equity=8_000.0), calm.state)
    assert hit.state["halted"] is True
    assert [(i.side, i.qty, i.tag) for i in hit.intents] == [("sell", 50, "drawdown_stop")]
    assert "drawdown stop" in hit.notes[0]
    # Flat and halted: the entry rule is true but nothing happens, also after equity recovers.
    after = runner.decide(prepared, 3, PortfolioView(12_000.0, 12_000.0, 12_000.0), hit.state)
    assert after.intents == [] and after.state["halted"] is True


# -------------------------------------------------------------------------------------- rebalance mode


def rotation(**rebalance):
    block = {"schedule": "monthly", "cash_buffer": 0.0, **rebalance}
    return {"name": "rotation", "mode": "rebalance", "universe": ["AAA", "BBB", "CCC"], "rebalance": block}


def test_rebalance_runs_on_the_first_decision_and_on_each_new_period():
    # Days 29-33 of 2024 are Jan 30, Jan 31, Feb 1, Feb 2, Feb 3.
    bars = {s: flat(s, [10, 10, 10, 10, 10], first_day=29) for s in ("AAA", "BBB", "CCC")}
    runner = StrategyRunner(rotation())
    prepared = runner.prepare(bars)

    first = runner.decide(prepared, 0, CASH, {})
    assert len(first.intents) == 3 and first.state["last_rebalance_ts"] == stamp(29)
    assert runner.decide(prepared, 1, CASH, first.state).intents == []  # still January
    february = runner.decide(prepared, 2, CASH, first.state)
    assert len(february.intents) == 3 and february.state["last_rebalance_ts"] == stamp(31)
    assert runner.decide(prepared, 3, CASH, february.state).intents == []
    # A missed first bar of the period is made up on the next one.
    assert len(runner.decide(prepared, 3, CASH, first.state).intents) == 3

    weekly = StrategyRunner(rotation(schedule="weekly"))  # day 29 is a Tuesday, day 35 the next Monday
    week_bars = {s: flat(s, [10] * 8, first_day=29) for s in ("AAA", "BBB", "CCC")}
    week = weekly.prepare(week_bars)
    state = weekly.decide(week, 0, CASH, {}).state
    due = [i for i in range(1, 8) if weekly.decide(week, i, CASH, state).intents]
    assert due == [6, 7]  # from Monday on, until it has been done
    every = StrategyRunner(rotation(schedule="every_n_bars", every_n_bars=3))
    assert [bool(every.decide(week, i, CASH, state).intents) for i in range(1, 5)] == [False, False, True, True]


def test_filter_rank_slots_and_fallback_decide_the_weights():
    # One-bar returns: AAA +10 %, BBB -5 %, CCC +20 %. Two slots; BBB fails the filter.
    bars = {
        "AAA": flat("AAA", [100, 110]),
        "BBB": flat("BBB", [100, 95]),
        "CCC": flat("CCC", [100, 120]),
        "SAFE": flat("SAFE", [50, 50]),
    }
    spec = rotation(
        schedule="daily", filter="roc(close, 1) > 0", rank_by="roc(close, 1)", top_n=2, fallback_symbol="SAFE"
    )
    runner = StrategyRunner(spec)
    assert (runner.symbols, runner.traded_symbols) == (("AAA", "BBB", "CCC"), ("AAA", "BBB", "CCC", "SAFE"))
    decision = runner.decide(runner.prepare(bars), 1, CASH, {})
    # Half of equity each, scaled together to 99.5 % of the buying power (room for commissions).
    assert {i.symbol: i.notional for i in decision.intents} == {"AAA": 4975.0, "CCC": 4975.0}

    one_slot = StrategyRunner({**spec, "rebalance": {**spec["rebalance"], "top_n": 1, "max_weight": 0.7}})
    decision = one_slot.decide(one_slot.prepare(bars), 1, CASH, {})
    # CCC wins the slot but is capped at 70 %; the rest goes to the fallback.
    assert {i.symbol: i.notional for i in decision.intents} == {"CCC": 6965.0, "SAFE": 2985.0}

    picky = StrategyRunner({**spec, "rebalance": {**spec["rebalance"], "filter": "roc(close, 1) > 15"}})
    decision = picky.decide(picky.prepare(bars), 1, CASH, {})
    assert {i.symbol: i.notional for i in decision.intents} == {"CCC": 4975.0, "SAFE": 4975.0}

    lowest = StrategyRunner({**spec, "rebalance": {**spec["rebalance"], "rank_order": "asc", "filter": None}})
    decision = lowest.decide(lowest.prepare(bars), 1, CASH, {})
    assert {i.symbol for i in decision.intents} == {"BBB", "AAA"}


def test_score_and_inverse_volatility_weights():
    bars = {"AAA": flat("AAA", [100, 110]), "BBB": flat("BBB", [100, 95]), "CCC": flat("CCC", [100, 130])}
    score = StrategyRunner(rotation(schedule="daily", rank_by="roc(close, 1)", weighting="score"))
    decision = score.decide(score.prepare(bars), 1, CASH, {})
    # Positive scores 10 and 30 share the invested weight 1 : 3; the negative score gets nothing.
    assert {i.symbol: i.notional for i in decision.intents} == {"AAA": 2487.5, "CCC": 7462.5}

    # Alternating +-1 % and +-3 % returns: volatilities 1 : 3 -> weights 3 : 1.
    calm = [100 * (1.01 if i % 2 else 1 / 1.01) for i in range(12)]
    wild = [100 * (1.03 if i % 2 else 1 / 1.03) for i in range(12)]
    spec = rotation(schedule="daily", weighting="inverse_volatility", vol_window=5)
    spec["universe"] = ["AAA", "BBB"]
    inverse = StrategyRunner(spec)
    prepared = inverse.prepare({"AAA": flat("AAA", calm), "BBB": flat("BBB", wild)})
    assert inverse.warmup_bars == 5
    assert inverse.decide(prepared, 4, CASH, {}).notes == [
        "rebalance postponed: no symbol of the universe has enough history yet"
    ]
    weights = {i.symbol: i.notional / 10_000 for i in inverse.decide(prepared, 11, CASH, {}).intents}
    assert weights["AAA"] / weights["BBB"] == pytest.approx(3.0, rel=0.02)
    assert sum(weights.values()) == pytest.approx(0.995)


def test_a_holding_without_any_bar_takes_its_own_room_and_moves_nothing_else():
    """CCC is held, but no series could be read: it keeps the 40 % it is worth, and the others share the rest."""
    bars = {s: flat(s, [100, 100]) for s in ("AAA", "BBB")}
    runner = StrategyRunner(rotation())
    held = {"AAA": PositionView(30, 100.0, stamp(0)), "BBB": PositionView(30, 100.0, stamp(0))}
    portfolio = PortfolioView(10_000.0, 0.0, 0.0, {**held, "CCC": PositionView(10, 250.0, stamp(0))})
    decision = runner.decide(runner.prepare(bars), 1, portfolio, {})
    assert decision.intents == []
    assert "CCC: no bar on this date, the position is left for the next rebalance" in decision.notes


def test_the_drawdown_stop_closes_a_holding_without_any_bar_at_an_unknown_price():
    runner = StrategyRunner({**rotation(), "risk": {"max_drawdown_stop_pct": 0.1}})
    portfolio = PortfolioView(8_000.0, 0.0, 0.0, {"CCC": PositionView(10, 800.0, stamp(0))})
    decision = runner.decide(runner.prepare({"AAA": flat("AAA", [100, 100])}), 1, portfolio, {"peak_equity": 10_000.0})
    (intent,) = decision.intents
    assert (intent.symbol, intent.qty, intent.ref_price) == ("CCC", 10, 0.0)


def test_rebalance_orders_are_differences_with_sells_first_and_a_drift_trigger():
    bars = {"AAA": flat("AAA", [100, 100]), "BBB": flat("BBB", [50, 50]), "CCC": flat("CCC", [20, 20])}
    spec = rotation(schedule="daily", weighting="fixed", weights={"AAA": 0.5, "BBB": 0.5})
    runner = StrategyRunner(spec)
    prepared = runner.prepare(bars)
    view = PortfolioView(
        equity=10_000.0,
        cash=1_000.0,
        buying_power=1_000.0,
        positions={
            "AAA": PositionView(60, 100.0, stamp(0)),  # 6000, target 5000
            "BBB": PositionView(40, 50.0, stamp(0)),  # 2000, target 5000
            "CCC": PositionView(50, 20.0, stamp(0)),  # 1000, no target: sold completely
        },
    )
    decision = runner.decide(prepared, 1, view, {})
    assert [(i.symbol, i.side, i.qty, i.notional, i.reduce_only) for i in decision.intents] == [
        ("AAA", "sell", 10.0, None, True),
        ("CCC", "sell", 50, None, True),
        # 1000 cash + 2000 expected from the two sells fund the buy, less the 0.5 % headroom.
        ("BBB", "buy", None, 2985.0, False),
    ]

    banded = StrategyRunner({**spec, "rebalance": {**spec["rebalance"], "drift_threshold": 0.2}})
    near = PortfolioView(
        10_000.0, 0.0, 0.0, {"AAA": PositionView(60, 100.0, stamp(0)), "BBB": PositionView(80, 50.0, stamp(0))}
    )
    skipped = banded.decide(banded.prepare(bars), 1, near, {})
    assert skipped.intents == [] and "within the drift threshold" in skipped.notes[0]
    assert skipped.state["last_rebalance_ts"] == stamp(1)  # the period counts as handled


# ------------------------------------------------------------------------------- bridge to the engine


def test_to_order_request_maps_quantities_and_brackets():
    whole = AccountSettings(allow_fractional=False)
    instrument = InstrumentInfo("AAA")
    entry = OrderIntent(
        "AAA",
        "buy",
        notional=1234.567,
        bracket=Bracket(stop_loss_pct=0.0812345678, take_profit_price=300.0),
        tag="entry_long",
    )
    request = to_order_request(entry, instrument, whole, source="bot", source_ref="deployment:7")
    assert isinstance(request, OrderRequest)
    assert (request.side, request.type, request.notional, request.qty) == (
        Side.BUY,
        OrderType.MARKET,
        Decimal("1234.57"),
        None,
    )
    assert (request.stop_loss.pct, request.take_profit.price) == (Decimal("0.081235"), Decimal("300.0000"))
    assert (request.source, request.source_ref, request.meta, request.note) == (
        "bot",
        "deployment:7",
        {"tag": "entry_long"},
        "entry_long",
    )
    closing = OrderIntent("AAA", "sell", qty=12.9, reduce_only=True, tag="exit_signal")
    assert to_order_request(closing, instrument, whole).qty == Decimal("12")
    assert to_order_request(closing, instrument, AccountSettings()).qty == Decimal("12.900000")
    assert to_order_request(OrderIntent("AAA", "sell", qty=0.4, reduce_only=True), instrument, whole) is None
    trailing = to_order_request(
        OrderIntent("AAA", "buy", notional=100, bracket=Bracket(trailing_pct=0.1)), instrument, whole
    )
    assert trailing.trailing_stop.percent == Decimal("0.1") and trailing.stop_loss is None


def test_portfolio_view_and_submit_intents_on_an_engine_account():
    now = datetime(2024, 1, 2, tzinfo=UTC)
    instruments = {"AAA": InstrumentInfo("AAA"), "BBB": InstrumentInfo("BBB")}
    state = AccountState(kind="cash", cash=Decimal("10000.00"), settings=AccountSettings(slippage_bps=Decimal(0)))
    effects = Effects()
    entry = OrderIntent(
        "AAA", "buy", notional=9800.0, bracket=Bracket(stop_loss_pct=0.1), tag="entry_long", ref_price=100.0
    )
    submission = submit_intents(state, [entry], instruments, {}, now, effects)
    assert submission.orders[0][1].status.value == "new" and submission.skipped == []
    later = datetime(2024, 1, 3, tzinfo=UTC)
    session = {"AAA": book.Bar(later, 100, 101, 99, 100)}
    book.process_bar(state, instruments, session, {}, later, later, effects)

    marks = {"AAA": Decimal("100")}
    view = portfolio_view(state, book.valuation(state, marks))
    assert view.positions == {"AAA": PositionView(98.0, 100.0, int(later.timestamp()))}
    assert (view.equity, view.cash, view.buying_power) == (10_000.0, 200.0, 200.0)
    assert view.working == (WorkingOrderView("AAA", "sell", "stop", True, True),)

    # Rotating into BBB: the sell's expected proceeds fund the buy that follows it in the batch.
    rotate = [
        OrderIntent("AAA", "sell", qty=98.0, reduce_only=True, tag="rebalance", ref_price=100.0),
        OrderIntent("BBB", "buy", notional=9800.0, tag="rebalance", ref_price=50.0),
        OrderIntent("BBB", "buy", qty=0.0000001, tag="rebalance", ref_price=50.0),
    ]
    submission = submit_intents(state, rotate, instruments, marks, later, Effects())
    assert [order.status.value for _intent, order in submission.orders] == ["new", "new"]
    assert [reason for _intent, reason in submission.skipped] == ["the quantity rounds down to zero"]
    # The same buy alone has no such credit and is refused.
    alone = submit_intents(state, rotate[1:2], instruments, marks, later, Effects())
    assert alone.orders[0][1].reject_reason == "insufficient_buying_power"
