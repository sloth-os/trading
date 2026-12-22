"""Properties that hold for every price path: causal functions, reconciled money, metrics from first principles."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from quant_support import day, ohlc, stamp

from app.engine.types import AccountSettings
from app.marketdata.types import BarData, epoch_to_date
from app.quant.backtest import run_backtest
from app.quant.expr import CATALOG, EvalContext, ParamKind, evaluate, parse_expression
from app.quant.results import BacktestResult
from app.quant.spec import BacktestConfig

ARGUMENTS = {
    ParamKind.SERIES: ("close", "open"),
    ParamKind.NUMERIC: ("close", "open", "high"),
    ParamKind.ANY: ("close", "low"),
    ParamKind.BOOL: ("close > open",),
    ParamKind.INT: ("3", "5", "4"),
    ParamKind.NUMBER: ("1.5",),
}


def call(name: str) -> str:
    """A call of the function with typical arguments."""
    used: dict[ParamKind, int] = {}
    arguments = []
    for param in CATALOG[name].params:
        choices = ARGUMENTS[param.kind]
        arguments.append(choices[used.get(param.kind, 0) % len(choices)])
        used[param.kind] = used.get(param.kind, 0) + 1
    return f"{name}({', '.join(arguments)})"


def random_bars(symbol: str, seed: int, count: int, *, gaps: float = 0.0, jump: float = 0.03) -> BarData:
    """A random walk of OHLC bars on consecutive days, a share ``gaps`` of them missing."""
    rng = np.random.default_rng(seed)
    close = np.maximum(50 * np.exp(np.cumsum(rng.normal(0, jump, count))), 0.5)
    opened = close * np.exp(rng.normal(0, jump / 2, count))
    high = np.maximum(opened, close) * (1 + rng.uniform(0, jump, count))
    low = np.minimum(opened, close) * (1 - rng.uniform(0, jump, count))
    rows = [tuple(float(round(v, 2)) for v in row) for row in zip(opened, high, low, close, strict=True)]
    data = ohlc(symbol, rows)  # type: ignore[arg-type]
    keep = rng.uniform(size=count) >= gaps
    keep[0] = True
    return BarData(symbol, **{f: getattr(data, f)[keep] for f in ("ts", "open", "high", "low", "close", "volume")})


@pytest.mark.parametrize("name", sorted(CATALOG))
def test_no_function_sees_later_bars(name: str) -> None:
    node = parse_expression(call(name))
    for seed in range(3):
        bars = random_bars("AAA", seed, 80)
        full = np.asarray(evaluate(node, EvalContext.from_bars(bars)), dtype=np.float64)
        for cut in (1, 7, 33, 60):
            early = np.asarray(evaluate(node, EvalContext.from_bars(bars.slice(0, cut))), dtype=np.float64)
            np.testing.assert_allclose(early, full[:cut], rtol=1e-9, atol=1e-9, equal_nan=True)


def scenario(draw: st.DrawFn) -> tuple[dict[str, Any], BacktestConfig, dict[str, BarData]]:
    seed = draw(st.integers(0, 10_000))
    kind = draw(st.sampled_from(["cash", "margin"]))
    bars = {s: random_bars(s, seed + n, 90, gaps=0.1, jump=0.05) for n, s in enumerate(("AAA", "BBB", "CCC"))}
    signals = {"long_entry": "close > sma(close, 5)", "long_exit": "close < sma(close, 5)"}
    if kind == "margin":
        signals |= {"short_entry": "close < sma(close, 8)", "short_exit": "close > sma(close, 8)"}
    risk = draw(
        st.sampled_from(
            [{}, {"stop_loss_pct": 0.04}, {"stop_loss_pct": 0.05, "take_profit_pct": 0.06}, {"max_holding_bars": 4}]
        )
    )
    spec: dict[str, Any] = {"name": "random", "universe": list(bars), "risk": risk, "signals": signals}
    spec["sizing"] = {"method": "percent_equity", "value": 0.4, "max_positions": draw(st.integers(1, 3))}
    if draw(st.booleans()):
        del spec["signals"], spec["sizing"], spec["risk"]
        spec |= {
            "mode": "rebalance",
            "rebalance": {"schedule": "every_n_bars", "every_n_bars": 4, "rank_by": "roc(close, 5)", "top_n": 2},
        }
    account = {
        "slippage_bps": draw(st.sampled_from(["0", "7.5"])),
        "commission": draw(st.sampled_from([{"kind": "none"}, {"kind": "percent", "rate": "0.001"}])),
        "allow_short": kind == "margin",
        "borrow_rate_apr": "0.1",
    }
    config = BacktestConfig(
        start=day(10), initial_capital="25000", account_kind=kind, benchmark=None, settings=account, risk_free_rate=0.02
    )
    return spec, config, bars


def check_money(result: BacktestResult, bars: dict[str, BarData], slippage: float) -> None:
    metrics = result.metrics
    # The money: what the trades earned, the financing and the marks explain the whole change of equity.
    earned = sum(trade.pnl for trade in result.trades)
    cents = 0.02 * (len(result.fills) + 1)
    assert metrics.end_equity - 25_000 == pytest.approx(earned + metrics.financing, abs=cents)
    assert metrics.fees == pytest.approx(sum(fill.commission for fill in result.fills), abs=0.01)
    # Every fill is a price of that day's range, worsened by the slippage, on a day the symbol traded.
    for fill in result.fills:
        data = bars[fill.symbol]
        index = int(np.searchsorted(data.ts, fill.ts))
        assert data.ts[index] == fill.ts
        assert data.low[index] * (1 - slippage) - 0.01 <= fill.price <= data.high[index] * (1 + slippage) + 0.01
    placed = {order.id: order for order in result.orders}
    assert all(placed[fill.order_id].ts <= fill.ts for fill in result.fills)


def check_ratios(result: BacktestResult) -> None:
    metrics, equity = result.metrics, np.asarray(result.equity.equity)
    returns = np.diff(equity) / equity[:-1]
    excess = returns - 0.02 / metrics.periods_per_year
    assert metrics.periods_per_year == 365  # bars on weekends
    if np.std(returns, ddof=1) > 1e-9:
        assert metrics.sharpe == pytest.approx(np.mean(excess) / np.std(returns, ddof=1) * math.sqrt(365))
        assert metrics.volatility == pytest.approx(np.std(returns, ddof=1) * math.sqrt(365))
        assert metrics.sortino == pytest.approx(
            np.mean(excess) / math.sqrt(np.mean(np.minimum(excess, 0) ** 2)) * math.sqrt(365)
        )
    days = (epoch_to_date(int(result.equity.ts[-1])) - epoch_to_date(int(result.equity.ts[0]))).days
    assert metrics.cagr == pytest.approx((equity[-1] / equity[0]) ** (365.25 / days) - 1)
    declines = [equity[i] / max(equity[: i + 1]) - 1 for i in range(len(equity))]
    assert abs(metrics.max_drawdown) == pytest.approx(-min(declines))
    closed = [trade.pnl for trade in result.trades if not trade.open]
    assert metrics.trades == len(closed)
    if closed:
        rate = sum(pnl > 0 for pnl in closed) / len(closed) if len(closed) >= 20 else None
        assert metrics.win_rate == pytest.approx(rate)
        assert metrics.expectancy == pytest.approx(sum(closed) / len(closed))


@settings(max_examples=40, deadline=None, derandomize=True, suppress_health_check=[HealthCheck.too_slow])
@given(st.data())
def test_random_backtests_reconcile(data: st.DataObject) -> None:
    spec, config, bars = data.draw(st.composite(scenario)())
    result = run_backtest(spec, config, bars)
    assert AccountSettings.from_dict(config.settings).allow_short == (config.account_kind == "margin")
    assert int(result.equity.ts[0]) >= stamp(10)
    check_money(result, bars, float(config.settings["slippage_bps"]) / 10_000)
    check_ratios(result)
    if config.account_kind == "cash":
        assert min(result.equity.cash) >= 0
