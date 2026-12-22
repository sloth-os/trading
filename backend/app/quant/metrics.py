"""Performance metrics (design ``04-quant.md`` §5) as pure functions over arrays.

Conventions: ``equity`` is one value per bar including the starting bar; returns are simple per-bar
returns ``E[t] / E[t-1] - 1``; ``periods`` is the number of bars per year (252 for exchange sessions, 365
for 24x7 instruments); standard deviations are sample deviations. A metric that is undefined for the data
(too few bars, zero variance, no losing trade) is ``None``, never ``NaN`` or infinity.

Statistics of the *distribution* of returns (volatility, Sharpe, Sortino, Calmar, the comparison with a
benchmark, the confidence figures) need at least :data:`MIN_RATIO_RETURNS` returns: a handful of days
produces large figures that mean nothing. The rule is applied in the functions below, so it holds for
backtests, optimizations, windows of a walk-forward analysis, accounts, the leaderboard and AI tools alike.
Likewise win rate, payoff ratio and profit factor need :data:`MIN_RATIO_TRADES` closed trades; the counts, sums
and averages of the trades are always given.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from statistics import NormalDist
from typing import Any, Final

import numpy as np
from numpy.typing import ArrayLike, NDArray

FloatArray = NDArray[np.float64]

SECONDS_PER_DAY = 86_400
DAYS_PER_YEAR = 365.25
#: Fewer daily returns than this give no volatility, no ratio and no comparison with a benchmark.
MIN_RATIO_RETURNS: Final = 20
#: Fewer closed trades than this give no win rate, payoff ratio or profit factor.
MIN_RATIO_TRADES: Final = 20
_EULER_GAMMA = 0.5772156649015329
_NORMAL = NormalDist()


def _floats(values: ArrayLike) -> FloatArray:
    return np.asarray(values, dtype=np.float64)


def _finite(value: float | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def short_history_note(returns: int) -> str | None:
    """Why the ratios of a history of ``returns`` daily returns are missing; ``None`` when it is long enough."""
    if returns >= MIN_RATIO_RETURNS:
        return None
    return (
        f"Only {returns} daily returns: volatility, Sharpe, Sortino and the other ratios of daily returns are given "
        f"from {MIN_RATIO_RETURNS} on, because over fewer days they are chance."
    )


def few_trades_note(closed: int) -> str | None:
    """Why the ratios of ``closed`` closed trades are missing; ``None`` when there are enough of them."""
    if closed >= MIN_RATIO_TRADES:
        return None
    return (
        f"Only {closed} closed {'trade' if closed == 1 else 'trades'}: win rate and profit factor are given from "
        f"{MIN_RATIO_TRADES} on, because over fewer trades they are chance."
    )


# --------------------------------------------------------------------------------------------------
# Returns and risk
# --------------------------------------------------------------------------------------------------


def periods_per_year(ts: ArrayLike) -> int:
    """252 for a session calendar, 365 when the bars include weekends (24x7 instruments)."""
    stamps = np.asarray(ts, dtype=np.int64)
    if len(stamps) == 0:
        return 252
    weekday = (stamps // SECONDS_PER_DAY + 3) % 7  # 0 = Monday
    return 365 if float(np.mean(weekday >= 5)) > 0.1 else 252


def simple_returns(equity: ArrayLike) -> FloatArray:
    """Per-bar returns; a bar that follows a non-positive equity has return 0."""
    values = _floats(equity)
    if len(values) < 2:
        return np.empty(0, dtype=np.float64)
    previous = values[:-1]
    safe = np.where(previous > 0, previous, 1.0)
    return np.where(previous > 0, values[1:] / safe - 1.0, 0.0)


def total_return(equity: ArrayLike) -> float | None:
    values = _floats(equity)
    if len(values) < 1 or values[0] <= 0:
        return None
    return _finite(values[-1] / values[0] - 1.0)


def cagr(equity: ArrayLike, ts: ArrayLike) -> float | None:
    """Compound annual growth rate over the calendar time between the first and the last bar."""
    values = _floats(equity)
    stamps = np.asarray(ts, dtype=np.int64)
    if len(values) < 2 or values[0] <= 0:
        return None
    days = (int(stamps[-1]) - int(stamps[0])) / SECONDS_PER_DAY
    if days <= 0:
        return None
    growth = values[-1] / values[0]
    if growth <= 0:
        return -1.0
    return _finite(growth ** (DAYS_PER_YEAR / days) - 1.0)


def volatility(returns: ArrayLike, periods: int) -> float | None:
    values = _floats(returns)
    if len(values) < MIN_RATIO_RETURNS:
        return None
    return _finite(float(np.std(values, ddof=1)) * math.sqrt(periods))


def sharpe_ratio(returns: ArrayLike, periods: int, risk_free: float = 0.0) -> float | None:
    """``(mean(r) - rf / A) / std(r) * sqrt(A)`` with the annual risk-free rate ``risk_free``."""
    values = _floats(returns)
    if len(values) < MIN_RATIO_RETURNS:
        return None
    deviation = float(np.std(values, ddof=1))
    if deviation <= 1e-12:
        return None
    return _finite((float(np.mean(values)) - risk_free / periods) / deviation * math.sqrt(periods))


def sortino_ratio(returns: ArrayLike, periods: int, risk_free: float = 0.0) -> float | None:
    """Mean excess return over the downside deviation ``sqrt(mean(min(r - rf / A, 0)^2))``, annualized."""
    values = _floats(returns)
    if len(values) < MIN_RATIO_RETURNS:
        return None
    excess = values - risk_free / periods
    downside = math.sqrt(float(np.mean(np.minimum(excess, 0.0) ** 2)))
    if downside <= 1e-12:
        return None
    return _finite(float(np.mean(excess)) / downside * math.sqrt(periods))


def drawdown_series(equity: ArrayLike) -> FloatArray:
    """Decline from the running peak as a non-positive fraction (``-0.2`` = 20 % below the peak)."""
    values = _floats(equity)
    if len(values) == 0:
        return values
    peak = np.maximum.accumulate(values)
    safe = np.where(peak > 0, peak, 1.0)
    return np.where(peak > 0, values / safe - 1.0, 0.0)


def max_drawdown(equity: ArrayLike, ts: ArrayLike) -> tuple[float, int]:
    """Deepest peak-to-trough decline (a non-positive fraction) and the longest time under water in
    calendar days (measured to the last bar when the curve has not recovered)."""
    values = _floats(equity)
    stamps = np.asarray(ts, dtype=np.int64)
    if len(values) == 0:
        return 0.0, 0
    drawdown = drawdown_series(values)
    longest = 0
    peak_index = 0
    under_water = False
    final = len(values) - 1
    for index in range(1, len(values)):
        recovered = drawdown[index] >= 0
        under_water = under_water or not recovered
        if under_water and (recovered or index == final):
            # The spell that began at the previous high ends at a new high or with the data.
            longest = max(longest, int(stamps[index] - stamps[peak_index]) // SECONDS_PER_DAY)
        if recovered:
            peak_index, under_water = index, False
    return float(np.min(drawdown)), longest


def calmar_ratio(annual_return: float | None, deepest_drawdown: float) -> float | None:
    if annual_return is None or deepest_drawdown >= 0:
        return None
    return _finite(annual_return / abs(deepest_drawdown))


# --------------------------------------------------------------------------------------------------
# Statistical confidence
# --------------------------------------------------------------------------------------------------


def probabilistic_sharpe_ratio(returns: ArrayLike, benchmark_sharpe: float = 0.0) -> float | None:
    """Probability that the true Sharpe ratio exceeds ``benchmark_sharpe`` (Bailey and López de Prado).

    Both Sharpe ratios are per bar (not annualized). The estimate accounts for the sample length and for
    the skewness and kurtosis of the returns:
    ``Φ((SR - SR*) * sqrt(n - 1) / sqrt(1 - γ3 * SR + (γ4 - 1) / 4 * SR²))``.
    """
    moments = sharpe_moments(returns)
    return None if moments is None else psr_from_moments(moments, benchmark_sharpe)


@dataclass(frozen=True, slots=True)
class SharpeMoments:
    """What the Probabilistic Sharpe Ratio needs to know about a return series."""

    #: Per-bar Sharpe ratio (mean over sample standard deviation).
    sharpe: float
    count: int
    skew: float
    #: Kurtosis (3 for a normal distribution).
    kurtosis: float


def sharpe_moments(returns: ArrayLike) -> SharpeMoments | None:
    values = _floats(returns)
    count = len(values)
    if count < MIN_RATIO_RETURNS:
        return None
    deviation = float(np.std(values, ddof=1))
    if deviation <= 1e-12:
        return None
    mean = float(np.mean(values))
    centered = values - mean
    spread = float(np.sqrt(np.mean(centered**2)))
    return SharpeMoments(
        sharpe=mean / deviation,
        count=count,
        skew=float(np.mean(centered**3)) / spread**3,
        kurtosis=float(np.mean(centered**4)) / spread**4,
    )


def psr_from_moments(moments: SharpeMoments, benchmark_sharpe: float = 0.0) -> float | None:
    observed = moments.sharpe
    variance_term = 1.0 - moments.skew * observed + (moments.kurtosis - 1.0) / 4.0 * observed**2
    if variance_term <= 0:
        return None
    z = (observed - benchmark_sharpe) * math.sqrt(moments.count - 1) / math.sqrt(variance_term)
    return _finite(_NORMAL.cdf(z))


def expected_max_sharpe(trials: int, sharpe_variance: float) -> float:
    """Expected maximum per-bar Sharpe ratio among ``trials`` unskilled strategies whose Sharpe ratios
    have variance ``sharpe_variance`` (the hurdle of the Deflated Sharpe Ratio)."""
    if trials < 2 or sharpe_variance <= 0:
        return 0.0
    first = _NORMAL.inv_cdf(1.0 - 1.0 / trials)
    second = _NORMAL.inv_cdf(1.0 - 1.0 / (trials * math.e))
    return math.sqrt(sharpe_variance) * ((1.0 - _EULER_GAMMA) * first + _EULER_GAMMA * second)


def deflated_sharpe_ratio(returns: ArrayLike, trials: int, sharpe_variance: float) -> float | None:
    """The Probabilistic Sharpe Ratio against the best Sharpe expected from ``trials`` tries by luck."""
    return probabilistic_sharpe_ratio(returns, expected_max_sharpe(trials, sharpe_variance))


# --------------------------------------------------------------------------------------------------
# Trades and benchmark
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TradeStats:
    count: int = 0
    win_rate: float | None = None
    avg_win: float | None = None
    avg_loss: float | None = None
    payoff_ratio: float | None = None
    profit_factor: float | None = None
    expectancy: float | None = None
    avg_bars_held: float | None = None
    best_trade: float | None = None
    worst_trade: float | None = None


def trade_statistics(
    pnl: Sequence[float], returns: Sequence[float] | None = None, bars_held: Sequence[float] | None = None
) -> TradeStats:
    """Statistics of closed trades. ``pnl`` is net profit per trade in money, ``returns`` the trade
    returns as fractions (for best / worst trade), ``bars_held`` the holding periods. Fewer than
    :data:`MIN_RATIO_TRADES` trades have no ratios."""
    values = _floats(pnl)
    count = len(values)
    if count == 0:
        return TradeStats()
    wins = values[values > 0]
    losses = values[values < 0]
    avg_win = float(np.mean(wins)) if len(wins) else None
    avg_loss = float(np.mean(losses)) if len(losses) else None
    gross_loss = -float(np.sum(losses))
    fractions = _floats(returns) if returns is not None and len(returns) else None
    enough = count >= MIN_RATIO_TRADES
    return TradeStats(
        count=count,
        win_rate=len(wins) / count if enough else None,
        avg_win=avg_win,
        avg_loss=avg_loss,
        payoff_ratio=_finite(avg_win / abs(avg_loss)) if enough and avg_win is not None and avg_loss else None,
        profit_factor=_finite(float(np.sum(wins)) / gross_loss) if enough and gross_loss > 0 else None,
        expectancy=float(np.mean(values)),
        avg_bars_held=float(np.mean(_floats(bars_held))) if bars_held is not None and len(bars_held) else None,
        best_trade=_finite(float(np.max(fractions))) if fractions is not None else None,
        worst_trade=_finite(float(np.min(fractions))) if fractions is not None else None,
    )


@dataclass(frozen=True, slots=True)
class BenchmarkStats:
    beta: float | None = None
    alpha: float | None = None
    correlation: float | None = None
    tracking_error: float | None = None
    information_ratio: float | None = None


def benchmark_statistics(
    returns: ArrayLike, benchmark_returns: ArrayLike, periods: int, risk_free: float = 0.0
) -> BenchmarkStats:
    """Beta, annualized Jensen alpha, correlation, tracking error and information ratio of ``returns``
    against ``benchmark_returns`` (bars where either is undefined are left out)."""
    strategy, bench = _floats(returns), _floats(benchmark_returns)
    if len(strategy) != len(bench):
        raise ValueError("returns and benchmark_returns must have the same length")
    usable = np.isfinite(strategy) & np.isfinite(bench)
    strategy, bench = strategy[usable], bench[usable]
    if len(strategy) < MIN_RATIO_RETURNS:
        return BenchmarkStats()
    bench_variance = float(np.var(bench, ddof=1))
    strategy_deviation = float(np.std(strategy, ddof=1))
    beta = alpha = correlation = None
    if bench_variance > 1e-18:
        covariance = float(np.cov(strategy, bench, ddof=1)[0, 1])
        beta = covariance / bench_variance
        rate = risk_free / periods
        alpha = (float(np.mean(strategy)) - rate - beta * (float(np.mean(bench)) - rate)) * periods
        if strategy_deviation > 1e-12:
            correlation = covariance / (strategy_deviation * math.sqrt(bench_variance))
    active = strategy - bench
    active_deviation = float(np.std(active, ddof=1))
    tracking_error = active_deviation * math.sqrt(periods)
    information = float(np.mean(active)) / active_deviation * math.sqrt(periods) if active_deviation > 1e-12 else None
    return BenchmarkStats(
        _finite(beta), _finite(alpha), _finite(correlation), _finite(tracking_error), _finite(information)
    )


def monthly_returns(ts: ArrayLike, equity: ArrayLike) -> list[dict[str, Any]]:
    """Year × month table of returns: ``[{"year", "months": [12 values or None], "total"}]``.

    A month's return compares its last equity with the last equity of the previous month (the first
    month starts from the first bar).
    """
    stamps = np.asarray(ts, dtype=np.int64)
    values = _floats(equity)
    if len(values) < 2:
        return []
    months = stamps.astype("datetime64[s]").astype("datetime64[M]").astype(np.int64)
    last_of_month = np.append(np.flatnonzero(np.diff(months) != 0), len(months) - 1)
    rows: dict[int, dict[str, Any]] = {}
    previous = float(values[0])
    year_start: dict[int, float] = {}
    for index in last_of_month:
        month = int(months[index])
        year, slot = 1970 + month // 12, month % 12
        row = rows.setdefault(year, {"year": year, "months": [None] * 12, "total": None})
        year_start.setdefault(year, previous)
        current = float(values[index])
        row["months"][slot] = round(current / previous - 1.0, 6) if previous > 0 else None
        row["total"] = round(current / year_start[year] - 1.0, 6) if year_start[year] > 0 else None
        previous = current
    return [rows[year] for year in sorted(rows)]


# --------------------------------------------------------------------------------------------------
# The metrics block of a backtest
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Metrics:
    """All headline numbers of one backtest. Ratios are fractions (0.12 = 12 %), money is in account
    currency, ``None`` means "not defined for this run"."""

    bars: int = 0
    years: float = 0.0
    periods_per_year: int = 252
    start_equity: float = 0.0
    end_equity: float = 0.0
    total_return: float | None = None
    cagr: float | None = None
    volatility: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    max_drawdown: float = 0.0
    max_drawdown_days: int = 0
    calmar: float | None = None
    trades: int = 0
    open_trades: int = 0
    win_rate: float | None = None
    avg_win: float | None = None
    avg_loss: float | None = None
    payoff_ratio: float | None = None
    profit_factor: float | None = None
    expectancy: float | None = None
    avg_bars_held: float | None = None
    best_trade: float | None = None
    worst_trade: float | None = None
    exposure: float | None = None
    turnover: float | None = None
    fees: float = 0.0
    dividends: float = 0.0
    financing: float = 0.0
    benchmark_return: float | None = None
    excess_return: float | None = None
    beta: float | None = None
    alpha: float | None = None
    correlation: float | None = None
    tracking_error: float | None = None
    information_ratio: float | None = None
    #: Probabilistic Sharpe Ratio: probability that the true Sharpe ratio is above zero.
    psr: float | None = None
    #: Deflated Sharpe Ratio; only set for the winner of an optimization.
    deflated_sharpe: float | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, value in asdict(self).items():
            out[name] = round(value, 6) if isinstance(value, float) else value
        return out


def compute_metrics(
    ts: ArrayLike,
    equity: ArrayLike,
    *,
    exposure: ArrayLike | None = None,
    benchmark: ArrayLike | None = None,
    trade_pnl: Sequence[float] = (),
    trade_returns: Sequence[float] = (),
    trade_bars: Sequence[float] = (),
    open_trades: int = 0,
    traded_notional: float = 0.0,
    fees: float = 0.0,
    dividends: float = 0.0,
    financing: float = 0.0,
    risk_free: float = 0.0,
    periods: int | None = None,
) -> Metrics:
    """Assemble :class:`Metrics` from an equity curve (one value per bar) and the closed trades.

    ``benchmark`` is the benchmark's equity on the same bars (``NaN`` where it has no data yet).
    """
    stamps = np.asarray(ts, dtype=np.int64)
    values = _floats(equity)
    if len(values) == 0:
        return Metrics()
    per_year = periods if periods is not None else periods_per_year(stamps)
    returns = simple_returns(values)
    years = (int(stamps[-1]) - int(stamps[0])) / SECONDS_PER_DAY / DAYS_PER_YEAR
    annual = cagr(values, stamps)
    deepest, under_water = max_drawdown(values, stamps)
    stats = trade_statistics(trade_pnl, trade_returns, trade_bars)
    average_equity = float(np.mean(values))
    turnover = traded_notional / average_equity / years if years > 0 and average_equity > 0 else None

    bench_stats = BenchmarkStats()
    bench_return = excess = None
    if benchmark is not None:
        bench = _floats(benchmark)
        defined = np.flatnonzero(np.isfinite(bench) & (bench > 0))
        if len(defined) >= 2:
            first = int(defined[0])
            bench_return = _finite(bench[defined[-1]] / bench[first] - 1.0)
            own = _finite(values[-1] / values[first] - 1.0) if values[first] > 0 else None
            excess = own - bench_return if own is not None and bench_return is not None else None
            safe = np.where(bench[:-1] > 0, bench[:-1], np.nan)
            bench_stats = benchmark_statistics(returns, bench[1:] / safe - 1.0, per_year, risk_free)

    return Metrics(
        bars=len(values),
        years=years,
        periods_per_year=per_year,
        start_equity=float(values[0]),
        end_equity=float(values[-1]),
        total_return=total_return(values),
        cagr=annual,
        volatility=volatility(returns, per_year),
        sharpe=sharpe_ratio(returns, per_year, risk_free),
        sortino=sortino_ratio(returns, per_year, risk_free),
        max_drawdown=deepest,
        max_drawdown_days=under_water,
        calmar=calmar_ratio(annual, deepest) if len(returns) >= MIN_RATIO_RETURNS else None,
        trades=stats.count,
        open_trades=open_trades,
        win_rate=stats.win_rate,
        avg_win=stats.avg_win,
        avg_loss=stats.avg_loss,
        payoff_ratio=stats.payoff_ratio,
        profit_factor=stats.profit_factor,
        expectancy=stats.expectancy,
        avg_bars_held=stats.avg_bars_held,
        best_trade=stats.best_trade,
        worst_trade=stats.worst_trade,
        exposure=_finite(float(np.mean(_floats(exposure)))) if exposure is not None and len(values) else None,
        turnover=_finite(turnover),
        fees=fees,
        dividends=dividends,
        financing=financing,
        benchmark_return=bench_return,
        excess_return=excess,
        beta=bench_stats.beta,
        alpha=bench_stats.alpha,
        correlation=bench_stats.correlation,
        tracking_error=bench_stats.tracking_error,
        information_ratio=bench_stats.information_ratio,
        psr=probabilistic_sharpe_ratio(returns - risk_free / per_year) if len(returns) else None,
    )
