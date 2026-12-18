"""The shipped strategy templates: each one validates and runs on synthetic market data."""

from __future__ import annotations

import json
from datetime import date

import numpy as np
import pytest

from app.marketdata.synthetic import daily_bars
from app.marketdata.types import BarData
from app.quant.backtest import run_backtest
from app.quant.optimize import OptimizationError, parameter_grid
from app.quant.results import EXIT_REASONS
from app.quant.runner import StrategyRunner
from app.quant.spec import BacktestConfig, StrategySpec
from app.quant.templates import TEMPLATES, Template, get_template, template_catalog
from app.quant.validate import validate_spec

KEYS = [
    "sma_crossover",
    "rsi_mean_reversion",
    "bollinger_reversion",
    "donchian_breakout",
    "macd_trend",
    "dual_momentum",
    "sixty_forty",
    "low_volatility_rotation",
]
HISTORY_START, START, END = date(2017, 1, 1), date(2018, 6, 1), date(2022, 12, 31)
CONFIG = BacktestConfig(start=START, end=END, benchmark=None)
BY_KEY = pytest.mark.parametrize("template", TEMPLATES, ids=[template.key for template in TEMPLATES])


def synthetic(symbols: tuple[str, ...]) -> dict[str, BarData]:
    return {symbol: daily_bars(5, symbol, HISTORY_START, END) for symbol in symbols}


def test_the_eight_templates_of_the_design_are_shipped():
    assert [template.key for template in TEMPLATES] == KEYS
    assert {template.category for template in TEMPLATES} == {
        "trend",
        "mean_reversion",
        "breakout",
        "rotation",
        "allocation",
    }
    assert {template.spec.mode for template in TEMPLATES} == {"signals", "rebalance"}
    for template in TEMPLATES:
        assert template.title == template.spec.name and len(template.summary) > 60 and template.spec.description


def test_get_template_and_the_catalog():
    assert get_template("macd_trend") is TEMPLATES[4]
    with pytest.raises(KeyError, match="unknown template 'nope'; available: sma_crossover, "):
        get_template("nope")

    catalog = template_catalog()
    assert [entry["key"] for entry in catalog] == KEYS
    assert set(catalog[0]) == {"key", "title", "category", "summary", "spec"}
    # The catalog is plain JSON and every spec in it loads back into the same document.
    restored = json.loads(json.dumps(catalog))
    for entry, template in zip(restored, TEMPLATES, strict=True):
        assert StrategySpec.model_validate(entry["spec"]) == template.spec


@BY_KEY
def test_template_validates_without_issues(template: Template):
    assert validate_spec(template.spec) == []
    assert validate_spec(template.spec.model_dump(mode="json")) == []
    known = set(StrategyRunner(template.spec).data_symbols)
    assert validate_spec(template.spec, known_symbols=known) == []


@BY_KEY
def test_template_parameters_have_usable_search_ranges(template: Template):
    spec = template.spec
    for name, param in spec.params.items():
        assert param.min is not None and param.max is not None and param.step, name
        assert param.min <= param.value <= param.max, name
        assert param.description, name
    if not spec.params:
        with pytest.raises(OptimizationError, match="nothing to optimize"):
            parameter_grid(spec)
        return
    grid = parameter_grid(spec)
    assert set(grid) == set(spec.params)
    for name, values in grid.items():
        assert len(values) >= 3 and spec.params[name].value in values, name


@BY_KEY
def test_template_backtests_on_synthetic_data(template: Template):
    runner = StrategyRunner(template.spec)
    bars = synthetic(runner.data_symbols)
    result = run_backtest(template.spec, CONFIG, bars)

    assert (result.name, result.mode, result.symbols) == (template.title, template.spec.mode, runner.symbols)
    assert result.start >= START and result.end <= END
    curve = result.equity
    assert len(curve.ts) == result.metrics.bars > 1000
    assert bool(np.all(np.isfinite(curve.equity))) and float(curve.equity.min()) > 0
    assert curve.equity[0] == pytest.approx(100_000.0, rel=0.02)
    assert bool(np.all((curve.exposure >= 0) & (curve.exposure <= 1.0 + 1e-9)))  # a cash account is never leveraged

    # The strategy actually trades, and only its own symbols, never before the start of the window.
    assert result.fills_total > 0 and result.metrics.trades > 0
    first_bar = int(curve.ts[0])
    assert {fill.symbol for fill in result.fills} <= set(runner.traded_symbols)
    assert all(fill.ts > first_bar for fill in result.fills)  # decided at a close, filled at a later open
    assert {trade.exit_reason for trade in result.trades} <= set(EXIT_REASONS)
    for name in template.spec.plots:
        assert all(name in series.indicators for series in result.series.values())

    document = result.to_dict()
    assert set(document) >= {
        "metrics",
        "equity",
        "trades",
        "orders",
        "fills",
        "per_symbol",
        "monthly_returns",
        "series",
    }
    assert len(json.dumps(document)) < 600_000


@BY_KEY
def test_template_runs_are_reproducible(template: Template):
    bars = synthetic(StrategyRunner(template.spec).data_symbols)
    first = run_backtest(template.spec, CONFIG, bars)
    again = run_backtest(template.spec, CONFIG, bars)
    assert first.to_dict() == again.to_dict()


def test_signal_templates_run_on_any_universe():
    universe = ["SYN-ALFA", "SYN-BANK", "SYN-FOOD"]
    config = CONFIG.model_copy(update={"symbols": universe})
    bars = synthetic(tuple(universe))
    for template in TEMPLATES:
        if template.spec.mode != "signals":
            continue
        result = run_backtest(template.spec, config, bars)
        assert result.symbols == tuple(universe) and result.fills_total > 0, template.key


def test_rotation_templates_use_their_fallback_and_respect_their_caps():
    momentum = get_template("dual_momentum")
    result = run_backtest(momentum.spec, CONFIG, synthetic(StrategyRunner(momentum.spec).data_symbols))
    # One slot: at most one position besides orders in transit, and the bond fallback is used at times.
    held = {trade.symbol for trade in result.trades}
    assert "SHY" in held and held <= {"SPY", "EFA", "EEM", "SHY"}

    balanced = get_template("sixty_forty")
    result = run_backtest(balanced.spec, CONFIG, synthetic(("SPY", "TLT")))
    first_buys = {fill.symbol: fill.qty * fill.price for fill in result.fills[:2]}
    total = sum(first_buys.values())
    assert first_buys["SPY"] / total == pytest.approx(0.6, abs=0.01)
    assert first_buys["TLT"] / total == pytest.approx(0.4, abs=0.01)
    assert total == pytest.approx(99_000.0, rel=0.01)  # 1 % cash buffer
