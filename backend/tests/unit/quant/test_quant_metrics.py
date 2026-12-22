"""Metrics against values computed by hand (the arithmetic is in the comments)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from app.quant import metrics as m
from app.quant.results import SymbolSummary

DAY = 86_400
EQUITY = [100.0, 110.0, 99.0, 108.9]  # returns: +10 %, -10 %, +10 %
TS = [0, 100 * DAY, 200 * DAY, int(730.5 * DAY)]  # exactly two years of 365.25 days


def test_return_and_risk_ratios():
    returns = m.simple_returns(EQUITY)
    assert list(returns) == pytest.approx([0.1, -0.1, 0.1])
    assert m.total_return(EQUITY) == pytest.approx(0.089)
    assert m.cagr(EQUITY, TS) == pytest.approx(math.sqrt(1.089) - 1)
    # Seven times the same three returns, because a ratio needs at least 20 of them.
    returns = np.tile(returns, 7)
    # mean = 0.1 / 3; sample variance = 7 * (2 * 0.0667^2 + 0.1333^2) / 20 = 0.0093333 -> std = 0.0966092
    assert m.volatility(returns, 252) == pytest.approx(0.0966092 * math.sqrt(252), rel=1e-5)
    assert m.sharpe_ratio(returns, 252) == pytest.approx(0.033333 / 0.0966092 * math.sqrt(252), rel=1e-4)
    # With rf = 2.52 % a year the per-bar excess mean is 0.033333 - 0.0001.
    assert m.sharpe_ratio(returns, 252, 0.0252) == pytest.approx(0.033233 / 0.0966092 * math.sqrt(252), rel=1e-4)
    # Downside deviation = sqrt((0 + 0.01 + 0) / 3) = 0.057735
    assert m.sortino_ratio(returns, 252) == pytest.approx(0.033333 / 0.057735 * math.sqrt(252), rel=1e-4)


def test_ratios_need_twenty_returns():
    rng = np.random.default_rng(11)
    returns, bench = rng.normal(0.001, 0.01, 20), rng.normal(0.0, 0.01, 20)
    ratios = (
        lambda n: m.volatility(returns[:n], 252),
        lambda n: m.sharpe_ratio(returns[:n], 252),
        lambda n: m.sortino_ratio(returns[:n], 252),
        lambda n: m.probabilistic_sharpe_ratio(returns[:n]),
        lambda n: m.deflated_sharpe_ratio(returns[:n], 10, 0.01),
        lambda n: m.benchmark_statistics(returns[:n], bench[:n], 252).beta,
        lambda n: m.benchmark_statistics(returns[:n], bench[:n], 252).information_ratio,
    )
    assert all(ratio(19) is None for ratio in ratios)
    assert all(ratio(20) is not None for ratio in ratios)

    def block(count: int) -> m.Metrics:
        equity = 100 * np.cumprod(np.concatenate(([1.0], 1 + returns[:count])))
        index = 100 * np.cumprod(np.concatenate(([1.0], 1 + bench[:count])))
        return m.compute_metrics([day * DAY for day in range(count + 1)], equity, benchmark=index)

    withheld = ("volatility", "sharpe", "sortino", "calmar", "psr", "beta", "alpha", "correlation", "tracking_error")
    short, enough = block(19), block(20)
    assert [getattr(short, name) for name in withheld] == [None] * len(withheld)
    assert None not in [getattr(enough, name) for name in withheld]
    # What needs no distribution is still reported: a return, a decline, counts.
    assert short.total_return is not None and short.benchmark_return is not None and short.max_drawdown < 0


def test_drawdown_depth_and_time_under_water():
    assert list(m.drawdown_series(EQUITY)) == pytest.approx([0, 0, -0.1, -0.01])
    depth, days = m.max_drawdown(EQUITY, TS)
    # Under water from the peak on day 100 to the end (day 730.5) without recovering.
    assert (depth, days) == (pytest.approx(-0.1), 630)
    assert m.calmar_ratio(0.05, depth) == pytest.approx(0.5)
    # A dip that recovers: peak on day 1, new high on day 4.
    assert m.max_drawdown([100, 120, 90, 110, 125, 130], [d * DAY for d in range(6)]) == (pytest.approx(-0.25), 3)
    assert m.max_drawdown([100, 101, 102], [0, DAY, 4 * DAY]) == (0.0, 0)


def test_undefined_metrics_are_none_not_nan():
    flat = [100.0] * 30
    assert m.sharpe_ratio(m.simple_returns(flat), 252) is None
    assert m.sortino_ratio([0.01, 0.02] * 10, 252) is None  # no downside
    assert m.cagr([100.0], [0]) is None
    assert m.calmar_ratio(0.1, 0.0) is None
    assert m.probabilistic_sharpe_ratio([0.01, 0.02]) is None
    assert m.trade_statistics([]).win_rate is None
    assert m.trade_statistics([5.0, 7.0] * 10).profit_factor is None  # no losing trade
    assert m.compute_metrics([], []).bars == 0


def test_trade_statistics():
    # Five times the same four trades, because a ratio needs at least 20 of them.
    stats = m.trade_statistics(
        [100, -50, 30, -20] * 5, returns=[0.10, -0.05, 0.03, -0.02] * 5, bars_held=[5, 3, 8, 4] * 5
    )
    assert stats.count == 20
    assert stats.win_rate == 0.5
    assert (stats.avg_win, stats.avg_loss) == (65, -35)
    assert stats.payoff_ratio == pytest.approx(65 / 35)
    assert stats.profit_factor == pytest.approx(130 / 70)
    assert stats.expectancy == 15
    assert stats.avg_bars_held == 5
    assert (stats.best_trade, stats.worst_trade) == (0.10, -0.05)


def test_ratios_of_trades_need_twenty_trades():
    pnl = [100.0, -50.0] * 10
    short, enough = m.trade_statistics(pnl[:19]), m.trade_statistics(pnl)
    assert (short.win_rate, short.payoff_ratio, short.profit_factor) == (None, None, None)
    assert (enough.win_rate, enough.payoff_ratio, enough.profit_factor) == (0.5, 2.0, 2.0)
    # Counts, sums and averages need no distribution.
    assert short.count == 19 and short.avg_win == 100 and short.avg_loss == -50 and short.expectancy is not None
    assert [SymbolSummary("A", trades=n, wins=5).to_dict()["win_rate"] for n in (19, 20)] == [None, 0.25]
    assert m.few_trades_note(20) is None and "Only 1 closed trade:" in (m.few_trades_note(1) or "")


def test_probabilistic_sharpe_ratio_by_hand():
    returns = [0.01, -0.01, 0.02, 0.0, 0.01] * 4
    # population moments: variance 1.04e-4, third -2.88e-7, fourth 2.1152e-8
    # mean 0.006; sample variance 1.04e-4 * 20 / 19 -> std 0.0104630 -> SR 0.573451 per bar
    # skew = -0.271547, kurtosis = 1.955621
    # denominator^2 = 1 + 0.271547 * 0.573451 + (0.955621 / 4) * 0.328846 = 1.234282
    # z = 0.573451 * sqrt(19) / 1.110982 = 2.249914 -> Phi(z) = 0.987773
    moments = m.sharpe_moments(returns)
    assert moments is not None
    assert (moments.sharpe, moments.count) == (pytest.approx(0.573451, rel=1e-5), 20)
    assert moments.skew == pytest.approx(-0.271547, rel=1e-4)
    assert moments.kurtosis == pytest.approx(1.955621, rel=1e-5)
    assert m.probabilistic_sharpe_ratio(returns) == pytest.approx(0.987773, abs=2e-5)
    # Against a higher hurdle the probability falls; against the observed Sharpe it is exactly one half.
    assert m.probabilistic_sharpe_ratio(returns, 0.573451) == pytest.approx(0.5, abs=1e-5)
    assert m.probabilistic_sharpe_ratio(returns, 1.0) < 0.3


def test_deflated_sharpe_ratio_penalizes_the_number_of_trials():
    rng = np.random.default_rng(3)
    returns = rng.normal(0.001, 0.01, 750)
    assert m.expected_max_sharpe(1, 0.01) == 0.0
    # 100 trials, variance 0.0004: sqrt(V) * ((1 - g) * z(0.99) + g * z(1 - 1 / (100 e)))
    #   = 0.02 * (0.422784 * 2.3263 + 0.577216 * 2.6802) = 0.050612   (z values from a normal table)
    assert m.expected_max_sharpe(100, 0.0004) == pytest.approx(0.050612, rel=1e-4)
    plain = m.probabilistic_sharpe_ratio(returns)
    few = m.deflated_sharpe_ratio(returns, 5, 0.0004)
    many = m.deflated_sharpe_ratio(returns, 500, 0.0004)
    assert plain is not None and few is not None and many is not None
    assert plain > few > many


def test_benchmark_statistics():
    bench = np.tile([0.01, -0.02, 0.015, 0.0, -0.005, 0.02, 0.01, -0.01], 3)
    strategy = 2.0 * bench + 0.001  # beta 2, one tenth of a percent of alpha per bar
    stats = m.benchmark_statistics(strategy, bench, 252)
    assert stats.beta == pytest.approx(2.0)
    assert stats.alpha == pytest.approx(0.252)
    assert stats.correlation == pytest.approx(1.0)
    active = strategy - bench
    assert stats.tracking_error == pytest.approx(np.std(active, ddof=1) * math.sqrt(252))
    assert stats.information_ratio == pytest.approx(np.mean(active) / np.std(active, ddof=1) * math.sqrt(252))
    assert m.benchmark_statistics([0.01, 0.02], [0.01, 0.02], 252).beta is None


def test_monthly_returns_table_and_calendar_inference():
    # Month ends: Jan 110 (+10 % from the first bar), Feb 99 (-10 %), Mar 108.9 (+10 %) -> year +8.9 %.
    days = [0, 30, 31, 58, 59, 89]  # Jan 1, Jan 31, Feb 1, Feb 28, Mar 1, Mar 31 of 1970
    equity = [100, 110, 105, 99, 100, 108.9]
    (row,) = m.monthly_returns([d * DAY for d in days], equity)
    assert row["year"] == 1970
    assert row["months"][:3] == pytest.approx([0.1, -0.1, 0.1])
    assert row["months"][3:] == [None] * 9
    assert row["total"] == pytest.approx(0.089)

    weekdays = [d * DAY for d in range(4, 100) if (d + 3) % 7 < 5]  # day 4 = Monday 1970-01-05
    assert m.periods_per_year(weekdays) == 252
    assert m.periods_per_year([d * DAY for d in range(100)]) == 365


def test_compute_metrics_assembles_everything():
    ts = [d * DAY for d in range(0, 366, 73)]  # six bars over one year
    equity = [1000, 1100, 1045, 1150, 1100, 1210]
    bench = [math.nan, 100, 104, 108, 104, 110]
    result = m.compute_metrics(
        ts,
        equity,
        exposure=[0, 1, 1, 0.5, 0.5, 0],
        benchmark=bench,
        trade_pnl=[100, -55, 105, -50, 110],
        trade_returns=[0.1, -0.05, 0.1, -0.04, 0.1],
        trade_bars=[1, 1, 1, 1, 1],
        open_trades=1,
        traded_notional=11050.0,
        fees=3.0,
        periods=252,
    )
    assert (result.bars, result.trades, result.open_trades) == (6, 5, 1)
    assert result.total_return == pytest.approx(0.21)
    assert result.years == pytest.approx(365 / 365.25)
    assert result.exposure == pytest.approx(0.5)
    # Turnover: traded notional / average equity / years = 11050 / 1100.83 / 0.99932
    assert result.turnover == pytest.approx(11050 / (sum(equity) / 6) / (365 / 365.25))
    # The benchmark starts on the second bar: 110 / 100 - 1 against 1210 / 1100 - 1.
    assert result.benchmark_return == pytest.approx(0.10)
    assert result.excess_return == pytest.approx(0.0)
    assert result.max_drawdown == pytest.approx(-0.05)
    assert result.win_rate is None and result.fees == 3.0
    assert all(not isinstance(v, float) or math.isfinite(v) for v in result.to_dict().values())
