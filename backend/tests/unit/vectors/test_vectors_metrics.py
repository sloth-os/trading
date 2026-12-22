"""Test vectors for the performance measures (docs/research/03, section 6.3), computed outside the platform.

The vectors have four returns, fewer than the platform turns into a ratio, so the ratios are computed over seven
repetitions. That changes nothing but the sample variance, which is 3/4 * 28/27 = 7/9 of that of the vector.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.quant import metrics as m
from app.sim.leaderboard import SnapshotPoint
from app.sim.snapshots import compute_metrics, session_returns

DAY = 86_400
EQUITY = [100.0, 110.0, 99.0, 108.9, 130.68]
RETURNS = [0.1, -0.1, 0.1, 0.2]
BENCHMARK = [0.05, -0.05, 0.1, 0.1]
REPEATED, REPEATED_BENCHMARK = RETURNS * 7, BENCHMARK * 7
#: Sample deviation of the repeated vector relative to that of the vector.
SPREAD = (7 / 9) ** 0.5


def test_return_and_risk() -> None:
    assert m.simple_returns(EQUITY) == pytest.approx(RETURNS)
    # Mean 3/40, sample variance 19/1200.
    assert m.volatility(REPEATED, 252) == pytest.approx(1.9974984355 * SPREAD)
    assert m.sharpe_ratio(REPEATED, 252) == pytest.approx(9.4618346947 / SPREAD)
    # One loss of 10 % among four returns: downside deviation 0.05 (divided by all four, not by the one loss).
    assert m.sortino_ratio(REPEATED, 252) == pytest.approx(23.8117617996)
    report = compute_metrics(np.asarray(REPEATED), years=2.0, periods_per_year=252)
    assert (report.volatility, report.sharpe, report.sortino) == pytest.approx(
        (1.9974984355 * SPREAD, 9.4618346947 / SPREAD, 23.8117617996)
    )


def test_growth_and_drawdown() -> None:
    two_years = [0, 1, 2, 3, int(730.5 * DAY)]
    growth = m.cagr(EQUITY, two_years)
    assert growth == pytest.approx(0.143153533)  # the square root of 1.3068, minus one
    depth, _ = m.max_drawdown(EQUITY, two_years)
    assert depth == pytest.approx(-0.1)
    assert m.calmar_ratio(growth, depth) == pytest.approx(1.43153533)
    assert m.cagr(EQUITY, [0, 1, 2, 3, 91 * DAY]) == pytest.approx(1.9270678)  # 31 % in a quarter, projected


def test_benchmark_figures() -> None:
    stats = m.benchmark_statistics(REPEATED, REPEATED_BENCHMARK, 252)
    assert stats.beta == pytest.approx(5 / 3)
    assert stats.alpha == pytest.approx(-2.1)  # (3/40 - 5/3 * 1/20) * 252
    assert stats.correlation == pytest.approx(0.9365858116)
    assert stats.tracking_error == pytest.approx(1.0246950766 * SPREAD)
    assert stats.information_ratio == pytest.approx(6.1481704596 / SPREAD)


def test_trades_and_turnover() -> None:
    stats = m.trade_statistics([100, -50, 0, 30] * 5)  # repeated, because ratios need 20 closed trades
    assert (stats.win_rate, stats.profit_factor, stats.expectancy) == (0.5, 2.6, 20)  # break-even is no win
    # 10,000 bought and 10,000 sold in one year on 10,000 of equity: 2, where a fund would publish 1.
    year = [0, int(365.25 * DAY)]
    assert m.compute_metrics(year, [10_000, 10_000], traded_notional=20_000).turnover == pytest.approx(2.0)


def test_time_weighted_return_with_a_deposit() -> None:
    """1,000 gains 10 %, 1,100 is added, 2,200 loses 10 %. The money-weighted return would be -3.92 % per period."""
    start = datetime(2024, 1, 1, tzinfo=UTC)
    rows = [("eod", 1000.0, 0.0), ("flow", 2200.0, 1100.0), ("eod", 2200.0, 1100.0), ("eod", 1980.0, 0.0)]
    points = [
        SnapshotPoint(start + timedelta(hours=n), equity, flow, kind) for n, (kind, equity, flow) in enumerate(rows)
    ]
    returns = session_returns(points)
    assert returns == pytest.approx([0.1, -0.1])
    assert compute_metrics(returns, years=0.1).total_return == pytest.approx(-0.01)
