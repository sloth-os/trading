"""Structural guarantees of the backtester: no look-ahead, consistent accounting, picklable results."""

from __future__ import annotations

import json
import pickle
from datetime import date
from decimal import ROUND_CEILING, Decimal

import numpy as np
import pytest
from quant_support import config, day, flat, signal_spec

from app.marketdata.synthetic import daily_bars
from app.marketdata.types import ActionData, BarData, epoch_to_date
from app.quant.backtest import run_backtest
from app.quant.runner import StrategyRunner
from app.quant.spec import BacktestConfig

START, END = date(2019, 1, 1), date(2022, 12, 31)
SIGNALS = {
    "name": "trend with a market filter",
    "universe": ["SYN-ALFA", "SYN-BYTE", "SYN-CHIP"],
    "params": {"fast": {"value": 10, "type": "int"}, "slow": {"value": 40, "type": "int"}},
    "indicators": {
        "fast_ma": "ema(close, fast)",
        "slow_ma": "sma(close, slow)",
        "market_up": {"symbol": "SYN-BANK", "expr": "close > sma(close, 50)"},
    },
    "signals": {
        "long_entry": "crossover(fast_ma, slow_ma) and market_up",
        "long_exit": "crossunder(fast_ma, slow_ma)",
        "rank_by": "roc(close, 20)",
    },
    "sizing": {"method": "risk_based", "risk_pct": 0.02, "max_positions": 3, "max_position_pct": 0.4},
    "risk": {"atr_stop_multiple": 3, "atr_period": 14, "take_profit_pct": 0.25},
    "plots": ["fast_ma", "slow_ma"],
}
ROTATION = {
    "name": "inverse volatility rotation",
    "mode": "rebalance",
    "universe": ["SYN-ALFA", "SYN-BYTE", "SYN-CHIP", "SYN-BANK"],
    "rebalance": {
        "schedule": "weekly",
        "filter": "close > sma(close, 30)",
        "rank_by": "roc(close, 30)",
        "top_n": 2,
        "weighting": "inverse_volatility",
        "vol_window": 20,
        "fallback_symbol": "SYN-FOOD",
    },
}
COSTS = {"slippage_bps": "5", "commission": {"kind": "per_share", "rate": "0.005", "minimum": "1"}}


def load(spec: dict) -> dict[str, BarData]:
    return {symbol: daily_bars(11, symbol, date(2018, 1, 1), END) for symbol in StrategyRunner(spec).data_symbols}


def tampered(bars: dict[str, BarData], after: int) -> dict[str, BarData]:
    """The same bars with every price and volume after epoch ``after`` replaced by other values."""
    rng = np.random.default_rng(5)
    out: dict[str, BarData] = {}
    for symbol, data in bars.items():
        future = data.ts > after
        scale = np.where(future, rng.uniform(0.3, 3.0, len(data)), 1.0)
        out[symbol] = BarData(
            symbol=symbol,
            ts=data.ts,
            open=data.open * scale,
            high=data.high * scale * np.where(future, 1.1, 1.0),
            low=data.low * scale * np.where(future, 0.9, 1.0),
            close=data.close * scale,
            volume=np.where(future, 1.0, data.volume),
        )
    return out


@pytest.mark.parametrize(("spec", "kind"), [(SIGNALS, "cash"), (ROTATION, "cash"), (SIGNALS, "margin")])
def test_altering_future_bars_changes_nothing_up_to_the_cut(spec, kind):
    bars = load(spec)
    config = BacktestConfig(start=START, end=END, account_kind=kind, settings=COSTS, benchmark=None)
    original = run_backtest(spec, config, bars)
    cut_index = len(original.equity) // 2
    cut = int(original.equity.ts[cut_index])
    altered = run_backtest(spec, config, tampered(bars, cut))

    assert original.metrics.trades > 5, "the scenario must actually trade"
    assert not np.array_equal(original.equity.equity, altered.equity.equity), "the tampering must matter later"
    np.testing.assert_array_equal(original.equity.equity[: cut_index + 1], altered.equity.equity[: cut_index + 1])
    np.testing.assert_array_equal(original.equity.cash[: cut_index + 1], altered.equity.cash[: cut_index + 1])
    assert [f for f in original.fills if f.ts <= cut] == [f for f in altered.fills if f.ts <= cut]

    def decisions(result):
        # Orders decided up to the cut (their later fate may differ, their content may not).
        return [(o.id, o.ts, o.symbol, o.side, o.type, o.qty, o.notional, o.tag) for o in result.orders if o.ts <= cut]

    assert decisions(original) == decisions(altered)
    assert len(decisions(original)) > 5


def test_truncating_the_data_gives_the_same_prefix():
    bars = load(SIGNALS)
    full = run_backtest(SIGNALS, BacktestConfig(start=START, end=END, benchmark=None), bars)
    half = date(2020, 12, 31)
    shorter = {symbol: data.window(None, half) for symbol, data in bars.items()}
    partial = run_backtest(SIGNALS, BacktestConfig(start=START, benchmark=None), shorter)

    count = len(partial.equity)
    np.testing.assert_array_equal(full.equity.equity[:count], partial.equity.equity)
    last = int(partial.equity.ts[-1])
    assert [f for f in full.fills if f.ts <= last] == list(partial.fills)


@pytest.mark.parametrize(("spec", "kind"), [(SIGNALS, "cash"), (ROTATION, "cash"), (ROTATION, "margin")])
def test_equity_is_cash_plus_marked_positions_on_every_bar(spec, kind):
    bars = load(spec)
    config = BacktestConfig(start=START, end=END, account_kind=kind, settings=COSTS, benchmark=None)
    result = run_backtest(spec, config, bars)
    assert result.fills_total == len(result.fills) > 10

    # Rebuild cash and holdings from the fill log alone.
    cash = float(result.initial_capital)
    held: dict[str, float] = {}
    fills = iter(result.fills)
    pending = next(fills, None)
    for index, ts in enumerate(result.equity.ts):
        while pending is not None and pending.ts <= ts:
            signed = pending.qty if pending.side == "buy" else -pending.qty
            # A purchase is rounded up to the cent, a sale down: against the trader both ways.
            cost = Decimal(str(signed)) * Decimal(str(pending.price))
            cash -= float(cost.quantize(Decimal("0.01"), rounding=ROUND_CEILING)) + pending.commission
            held[pending.symbol] = held.get(pending.symbol, 0.0) + signed
            pending = next(fills, None)
        today = epoch_to_date(int(ts))
        marks = {s: float(bars[s].close[bars[s].index_at_or_before(today)]) for s in held}
        positions = sum(qty * marks[symbol] for symbol, qty in held.items())
        tolerance = 0.005 * (len(held) + 1) + 1e-6
        assert result.equity.cash[index] == pytest.approx(cash, abs=0.02)
        assert result.equity.equity[index] == pytest.approx(result.equity.cash[index] + positions, abs=tolerance)
        gross = sum(abs(qty) * marks[symbol] for symbol, qty in held.items())
        assert result.equity.exposure[index] == pytest.approx(gross / result.equity.equity[index], abs=1e-4)
    assert pending is None
    assert result.equity.drawdown.min() == pytest.approx(result.metrics.max_drawdown)
    assert result.metrics.end_equity == result.equity.equity[-1]


def test_benchmark_is_buy_and_hold_with_reinvested_dividends():
    bars = {"AAA": flat("AAA", [100, 100, 100, 100])}
    benchmark = flat("BMK", [50, 55, 55, 66])
    # Day 2 pays 5.50 per share on a price of 55: reinvested, it lifts the index by 10 %.
    actions = [ActionData("BMK", day(2), "dividend", 5.5)]
    result = run_backtest(signal_spec(), config(benchmark="BMK"), bars, benchmark=benchmark, actions=actions)

    assert list(result.equity.benchmark) == pytest.approx([10000, 11000, 12100, 14520])
    assert result.metrics.benchmark_return == pytest.approx(0.452)
    assert result.metrics.excess_return == pytest.approx(0.0 - 0.452)
    missing = run_backtest(signal_spec(), config(benchmark="BMK"), bars)
    assert missing.equity.benchmark is None
    assert any("No data for the benchmark BMK" in warning for warning in missing.warnings)


def test_result_is_picklable_and_serializes_to_compact_json():
    bars = load(SIGNALS)
    benchmark = bars["SYN-BANK"]
    config = BacktestConfig(start=START, end=END, benchmark="SYN-BANK")
    result = run_backtest(SIGNALS, config, bars, benchmark=benchmark)

    clone = pickle.loads(pickle.dumps(result))
    assert clone.to_dict() == result.to_dict()
    document = result.to_dict()
    text = json.dumps(document, allow_nan=False)
    assert len(text) < 600_000
    assert set(document) >= {
        "metrics",
        "equity",
        "trades",
        "orders",
        "fills",
        "per_symbol",
        "monthly_returns",
        "series",
        "warnings",
    }
    assert set(document["equity"]) == {"t", "equity", "cash", "exposure", "drawdown", "benchmark"}
    series = document["series"]["SYN-ALFA"]
    assert set(series["indicators"]) == {"fast_ma", "slow_ma"}
    assert len(series["t"]) == len(series["close"]) == len(series["indicators"]["fast_ma"]) <= 1001
    assert series["t"][-1] == document["equity"]["t"][-1]
    assert {marker["tag"] for marker in series["markers"]} <= {
        "entry_long",
        "exit_signal",
        "stop_loss",
        "take_profit",
    }
    assert document["monthly_returns"][0]["year"] == 2019 and len(document["monthly_returns"][0]["months"]) == 12
    assert document["warnings"][-1].startswith("A hand-picked universe")
    assert document["metrics"]["beta"] is not None and document["metrics"]["psr"] is not None
