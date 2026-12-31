"""The figures a model gets about prices: a year is a year, for a window of a few weeks and for a coin as well."""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from app.ai.agents import _universe_rows
from app.ai.datapack import price_summary, relative_strength
from app.core.config import Settings
from app.db.session import Database
from app.marketdata.types import BarData, date_to_epoch
from tests.unit.ai.test_ai_tools import WALL_NOW, _call, _context
from tests.unit.sim.fakes import Harness, make_harness
from tests.unit.workbench.workbench_support import ALWAYS_LONG

LAST = date(2024, 12, 1)
SHARE, COIN = (252, 5, 21), (365, 7, 30)


def _series(symbol: str, round_the_clock: bool, count: int = 430) -> BarData:
    days = [day for back in range(2 * count) if (day := LAST - timedelta(days=back)).weekday() < 5 or round_the_clock]
    close = 100.0 * np.exp(np.cumsum(np.random.default_rng(5).normal(0, 0.02, count)))
    ts = np.array([date_to_epoch(day) for day in reversed(days[:count])], dtype=np.int64)
    return BarData(symbol, ts=ts, open=close, high=close * 1.01, low=close * 0.99, close=close, volume=np.ones(count))


@pytest.mark.parametrize(("round_the_clock", "counts"), [(False, SHARE), (True, COIN)], ids=["share", "coin"])
def test_a_window_of_weeks_does_not_shorten_the_year(round_the_clock: bool, counts: tuple[int, int, int]) -> None:
    whole, (year, week, month) = _series("X", round_the_clock), counts
    figures, close = price_summary(whole.tail(40), whole), whole.close
    assert figures["bars"] == 40 and figures["window_high"] == pytest.approx(np.max(whole.high[-40:]), abs=1e-4)
    since = whole.ts >= date_to_epoch(LAST - timedelta(weeks=52))
    assert year - 7 <= since.sum() <= year + 10
    assert figures["high_52w"] == pytest.approx(np.max(whole.high[since]), abs=1e-4)
    assert figures["low_52w"] == pytest.approx(np.min(whole.low[since]), abs=1e-4)
    assert figures["pct_from_52w_high"] == pytest.approx(close[-1] / np.max(whole.high[since]) - 1, abs=1e-4)
    for label, bars in (("1w", week), ("1m", month), ("1y", year)):
        assert figures["returns"][label] == pytest.approx(close[-1] / close[-1 - bars] - 1, abs=1e-4)
    daily = np.diff(close[-40:]) / close[-40:-1]
    expected = float(np.std(daily, ddof=1)) * math.sqrt(year)
    assert figures["realized_volatility_annual"] == pytest.approx(expected, abs=1e-4)
    assert price_summary(whole)["returns"] == figures["returns"]


def test_a_52_week_range_takes_52_weeks() -> None:
    young = price_summary(_series("X", False, 120))
    assert young["window_high"] is not None and young["returns"]["1y"] is None
    assert all(young[name] is None for name in ("high_52w", "low_52w", "pct_from_52w_high", "pct_above_52w_low"))


def test_a_coin_is_compared_with_a_share_index_over_the_same_days() -> None:
    coin, index = _series("COIN", True), _series("INDEX", False)
    against_index, against_coin = relative_strength(coin, index), relative_strength(coin, coin)
    common = np.isin(coin.ts, index.ts)
    own, bench = coin.close[common], index.close[-int(common.sum()) :]
    week = own[-1] / own[-6] - bench[-1] / bench[-6]
    assert against_index["excess_return"]["1w"] == pytest.approx(week, abs=1e-4)
    assert (against_index["observations"], against_coin["observations"]) == (252, 365)


@pytest.fixture
async def h(db: Database, settings: Settings) -> AsyncIterator[Harness]:
    harness = await make_harness(db, settings, WALL_NOW)
    await harness.market.add_instrument("AAA")
    await harness.market.add_instrument("SPY")
    await harness.market.add_instrument("BTC-USD", asset_class="crypto", calendar="24x7")
    harness.market.set_bars("AAA", date(2023, 3, 1), [100.0 + 0.1 * i for i in range(500)])
    harness.market.set_bars("SPY", date(2023, 3, 1), [400.0 + 0.1 * i for i in range(500)])
    harness.market.set_bars("BTC-USD", date(2023, 10, 1), [1000.0 + i for i in range(500)], calendar="24x7")
    harness.market.set_quote("BTC-USD", 1430.0, ts=datetime(2024, 12, 2, 14, 59, tzinfo=UTC))
    yield harness
    await harness.sim.stop()


async def test_the_tool_and_the_snapshot_of_an_agent_count_the_days_of_a_coin(h: Harness) -> None:
    ctx = await _context(h, h.alice)
    history, is_error = await _call(ctx, "get_price_history", {"symbol": "BTC-USD", "bars": 30, "rows": 2})
    assert not is_error and history["summary"]["bars"] == 30 and len(history["recent"]) == 2
    last = history["summary"]["last_close"]
    assert last == 1427.0
    returns = {"1w": 7, "1m": 30, "3m": 91, "6m": 182, "1y": 365}
    assert history["summary"]["returns"] == {
        label: pytest.approx(last / (last - days) - 1, abs=1e-4) for label, days in returns.items()
    }
    assert history["summary"]["low_52w"] == last - 364

    (coin,) = await _universe_rows(ctx.market, ["BTC-USD"])
    assert coin["price"] == 1430.0
    assert coin["change_1d"] == pytest.approx(1430 / 1427 - 1, abs=1e-4)
    assert coin["change_1m"] == pytest.approx(1430 / (1427 - 29) - 1, abs=1e-4)


async def test_a_quick_backtest_counts_the_dividends_of_the_benchmark(h: Harness) -> None:
    ctx = await _context(h, h.alice)
    window = {"start": "2024-01-02", "end": "2024-11-29", "initial_capital": None}

    async def benchmark_return(symbols: list[str]) -> float:
        spec = {**ALWAYS_LONG, "universe": symbols}
        report, is_error = await _call(ctx, "run_backtest", {"spec": spec, "symbols": None, **window})
        assert not is_error, report
        return float(report["metrics"]["benchmark_return"])

    without = await benchmark_return(["AAA"])
    for month in (3, 6, 9):
        h.market.add_action("SPY", date(2024, month, 20), "dividend", 4.0)
    with_dividends = await benchmark_return(["AAA"])
    assert with_dividends - without == pytest.approx(3 * 4.0 / 420, rel=0.05)
    # Also counted once when the strategy trades the benchmark itself.
    assert await benchmark_return(["SPY"]) == pytest.approx(with_dividends)
