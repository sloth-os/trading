"""The out-of-sample account of three strategies computed a second time from the bars, without the engine.

The accounts pay commissions and slippage, receive (or, held short, pay) dividends on both sides of every border
and carry positions and stop orders from one test part into the next.
"""

from __future__ import annotations

import itertools
import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

import numpy as np
import pytest

from app.marketdata.types import ActionData, BarData, date_to_epoch
from app.quant.spec import BacktestConfig, OptimizationConfig, WalkForward
from app.quant.walk_forward import run_walk_forward

WARMUP, TRAIN, TEST, PARTS = 40, 120, 40, 6
COUNT = WARMUP + TRAIN + PARTS * TEST
CAPITAL = 100_000.0
COMMISSION, SLIPPAGE, BORROW = 0.001, 0.0008, 0.03
SYMBOLS = ("AAA", "BBB", "CCC")
#: Bars with an ex-date, as distances to the first bar of a test part: before, at and after the border.
AROUND_A_BORDER = {"AAA": (-1, 0, 13), "BBB": (0, 1, 22), "CCC": (-2, 2, 30)}

Row = tuple[float, float, float, float]
#: Signed amounts by symbol, in shares or in money.
Orders = dict[str, tuple[Literal["shares", "money"], float]]


def weekdays(count: int) -> list[date]:
    days = (date(2022, 1, 3) + timedelta(days=n) for n in itertools.count())
    return list(itertools.islice((day for day in days if day.weekday() < 5), count))


DAYS = weekdays(COUNT)


def prices(seed: int) -> list[Row]:
    """Open, high, low and close in whole cents, with gaps between the days."""
    rng = np.random.default_rng(seed)
    rows, level = [], math.log(80.0 + 10 * seed)
    for i in range(COUNT):
        opened = level + float(rng.normal(0, 0.006))
        level = opened + 0.012 * math.sin(0.23 * i + seed) * math.sin(0.013 * i) + float(rng.normal(0, 0.014))
        high = max(opened, level) + abs(float(rng.normal(0, 0.006)))
        low = min(opened, level) - abs(float(rng.normal(0, 0.006)))
        rows.append(tuple(round(math.exp(value), 2) for value in (opened, high, low, level)))
    return rows  # type: ignore[return-value]


BARS: dict[str, list[Row]] = {symbol: prices(seed) for seed, symbol in enumerate(SYMBOLS, start=1)}
DIVIDENDS: dict[tuple[str, int], float] = {
    (symbol, WARMUP + TRAIN + part * TEST + distance): 0.7
    for part in range(-3, PARTS)
    for symbol, distances in AROUND_A_BORDER.items()
    for distance in distances
}


def close(symbol: str, i: int) -> float:
    return BARS[symbol][i][3]


def average(symbol: str, i: int, length: int) -> float:
    return math.fsum(close(symbol, k) for k in range(i - length + 1, i + 1)) / length


def slipped(price: float, amount: float) -> float:
    """The price of a fill, worse for the account and rounded against it to a hundredth of a cent."""
    units = price * (1 + math.copysign(SLIPPAGE, amount)) * 10_000
    return (math.ceil(units - 1e-7) if amount > 0 else math.floor(units + 1e-7)) / 10_000


@dataclass
class Book:
    """Cash, positions and what a broker does with them, in plain floating-point numbers."""

    cash: float = CAPITAL
    shares: dict[str, float] = field(default_factory=dict)
    stops: dict[str, float] = field(default_factory=dict)
    exits: list[int] = field(default_factory=list)

    def fill(self, symbol: str, quantity: float, price: float, i: int) -> float:
        """Trade a signed quantity at the slipped price; returns the price."""
        paid = slipped(price, quantity)
        held = self.shares.get(symbol, 0.0)
        self.cash -= quantity * paid + round(abs(quantity) * paid * COMMISSION, 2)
        if held * quantity < 0:
            self.exits.append(i)
        self.shares[symbol] = held + quantity
        if abs(self.shares[symbol]) < 1e-6:
            del self.shares[symbol]
            self.stops.pop(symbol, None)
        return paid

    def equity(self, i: int) -> float:
        return self.cash + math.fsum(quantity * close(symbol, i) for symbol, quantity in self.shares.items())


@dataclass(frozen=True)
class Strategy:
    document: dict[str, Any]
    name: str
    values: tuple[int, ...]
    #: Orders at the close of bar ``i``; ``fresh`` says that the rules have just started or changed.
    decide: Callable[[Book, int, int, bool], Orders]
    stop: float | None = None
    margin: bool = False


def account(strategy: Strategy, first: int, last: int, choices: Mapping[int, int]) -> tuple[list[float], Book]:
    """Equity at every close from ``first`` to ``last``; ``choices`` gives the parameter from a bar's close on."""
    book, orders, equity = Book(), {}, []
    chosen: int | None = None
    for i in range(first, last + 1):
        for symbol, held in book.shares.items():
            if i > first:
                book.cash += held * DIVIDENDS.get((symbol, i), 0.0)
        for symbol, (unit, amount) in orders.items():
            opened = BARS[symbol][i][0]
            if unit == "shares":
                book.fill(symbol, amount, opened, i)
                continue
            paid = book.fill(symbol, amount / slipped(opened, amount), opened, i)
            if strategy.stop is not None:
                book.stops[symbol] = round(paid * (1 - math.copysign(strategy.stop, amount)), 4)
        for symbol, level in list(book.stops.items()):
            opened, high, low, _ = BARS[symbol][i]
            held = book.shares[symbol]
            if held > 0 and low <= level:
                book.fill(symbol, -held, min(opened, level), i)
            elif held < 0 and high >= level:
                book.fill(symbol, -held, max(opened, level), i)
        nights = (DAYS[i + 1] - DAYS[i]).days if i < last else 0
        for symbol, held in book.shares.items():
            if held < 0:  # the stock lent for a short position is paid at the close until the next bar
                book.cash += held * close(symbol, i) * BORROW * nights / 360
        equity.append(book.equity(i))
        fresh = i in choices and choices[i] != chosen
        chosen = choices.get(i, chosen)
        assert chosen is not None
        orders = strategy.decide(book, i, chosen, fresh)
    return equity, book


# ------------------------------------------------------------------------------------ the strategies


def follow(book: Book, i: int, length: int, fresh: bool) -> Orders:
    held, price, mean = book.shares.get("AAA", 0.0), close("AAA", i), average("AAA", i, length)
    if held:
        return {"AAA": ("shares", -held)} if price < mean else {}
    return {"AAA": ("money", 0.9 * book.equity(i))} if price > mean else {}


def both_ways(book: Book, i: int, length: int, fresh: bool) -> Orders:
    orders: Orders = {}
    for symbol in ("AAA", "BBB"):
        held, price, mean = book.shares.get(symbol, 0.0), close(symbol, i), average(symbol, i, length)
        if held:
            if (price < mean) if held > 0 else (price > mean):
                orders[symbol] = ("shares", -held)
        elif price > mean * 1.01:
            orders[symbol] = ("money", 0.4 * book.equity(i))
        elif price < mean * 0.99:
            orders[symbol] = ("money", -0.4 * book.equity(i))
    return orders


def rotate(book: Book, i: int, length: int, fresh: bool) -> Orders:
    if not fresh and DAYS[i].isocalendar()[1] == DAYS[i - 1].isocalendar()[1]:
        return {}
    ranked = sorted(SYMBOLS, key=lambda symbol: close(symbol, i) / close(symbol, i - length), reverse=True)
    equity = book.equity(i)
    orders: Orders = {}
    for symbol in SYMBOLS:
        held, price = book.shares.get(symbol, 0.0), close(symbol, i)
        gap = (0.45 * equity if symbol in ranked[:2] else 0.0) - held * price
        if held and symbol not in ranked[:2]:
            orders[symbol] = ("shares", -held)
        elif abs(gap) >= equity * 0.0005:  # smaller differences are left alone
            orders[symbol] = ("shares", gap / price) if gap < 0 else ("money", gap)
    return orders


def searched(*values: int) -> dict[str, Any]:
    step = values[1] - values[0]
    return {"n": {"value": values[0], "type": "int", "min": values[0], "max": values[-1], "step": step}}


STRATEGIES = {
    "trend": Strategy(
        {
            "name": "trend",
            "universe": ["AAA"],
            "params": searched(5, 10, 15, 20, 25),
            "signals": {"long_entry": "close > sma(close, n)", "long_exit": "close < sma(close, n)"},
            "sizing": {"method": "percent_equity", "value": 0.9, "max_positions": 1},
        },
        "n",
        (5, 10, 15, 20, 25),
        follow,
    ),
    "both ways with stops": Strategy(
        {
            "name": "both ways",
            "universe": ["AAA", "BBB"],
            "params": searched(8, 16, 24),
            "signals": {
                "long_entry": "close > sma(close, n) * 1.01",
                "long_exit": "close < sma(close, n)",
                "short_entry": "close < sma(close, n) * 0.99",
                "short_exit": "close > sma(close, n)",
            },
            "sizing": {"method": "percent_equity", "value": 0.4, "max_positions": 2},
            "risk": {"stop_loss_pct": 0.03},
        },
        "n",
        (8, 16, 24),
        both_ways,
        stop=0.03,
        margin=True,
    ),
    "rotation": Strategy(
        {
            "name": "rotation",
            "mode": "rebalance",
            "universe": list(SYMBOLS),
            "params": searched(5, 15, 25),
            "rebalance": {
                "schedule": "weekly",
                "rank_by": "roc(close, n)",
                "top_n": 2,
                "weighting": "equal",
                "cash_buffer": 0.1,
            },
        },
        "n",
        (5, 15, 25),
        rotate,
    ),
}


def sharpe(equity: Sequence[float]) -> float:
    returns = [after / before - 1 for before, after in itertools.pairwise(equity)]
    return statistics.fmean(returns) / statistics.stdev(returns) * math.sqrt(252)


def series(symbol: str) -> BarData:
    table = np.asarray(BARS[symbol], dtype=np.float64)
    stamps = np.asarray([date_to_epoch(day) for day in DAYS], dtype=np.int64)
    opened, high, low, closed = table.T
    return BarData(symbol=symbol, ts=stamps, open=opened, high=high, low=low, close=closed, volume=np.full(COUNT, 1e9))


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_the_stitched_curve_is_the_one_the_bars_give(name: str) -> None:
    strategy = STRATEGIES[name]
    config = BacktestConfig(
        start=DAYS[WARMUP],
        initial_capital=str(CAPITAL),
        benchmark=None,
        account_kind="margin" if strategy.margin else "cash",
        settings={
            "commission": {"kind": "percent", "rate": str(COMMISSION)},
            "slippage_bps": str(SLIPPAGE * 10_000),
            "borrow_rate_apr": str(BORROW),
            "allow_short": strategy.margin,
        },
    )
    options = OptimizationConfig(
        backtest=config, walk_forward=WalkForward(train_bars=TRAIN, test_bars=TEST), min_trades=1
    )
    actions = [ActionData(symbol, DAYS[i], "dividend", value) for (symbol, i), value in DIVIDENDS.items()]
    result = run_walk_forward(
        strategy.document, config, options, {symbol: series(symbol) for symbol in SYMBOLS}, actions=actions
    )
    assert len(result.windows) == PARTS

    choices: dict[int, int] = {}
    for number, window in enumerate(result.windows):
        border = WARMUP + TRAIN + number * TEST
        begin = border - TRAIN
        scores = {}
        for value in strategy.values:
            equity, _ = account(strategy, begin, border - 1, {begin: value})
            scores[value] = sharpe(equity)
        best = max(scores, key=lambda value: scores[value])
        assert window.params == {"n": best}, (number, scores)
        assert window.best is not None and window.best.objective == pytest.approx(scores[best], abs=1e-3)
        choices[border - 1] = best
    assert len(set(choices.values())) > 1

    first = WARMUP + TRAIN - 1
    equity, book = account(strategy, first, COUNT - 1, choices)
    # The engine books whole cents, rounded away from the account.
    np.testing.assert_allclose(result.curve.equity, equity, rtol=0, atol=1.0)
    borders = [first + part * TEST for part in range(1, PARTS)]
    assert any(account(strategy, first, border, choices)[1].shares for border in borders)  # carried over
    assert result.metrics.trades == len(book.exits)
    assert result.metrics.sharpe == pytest.approx(sharpe(equity), abs=1e-3)
    for number, window in enumerate(result.windows):
        part = equity[number * TEST : (number + 1) * TEST + 1]
        assert window.out_of_sample.total_return == pytest.approx(part[-1] / part[0] - 1, abs=1e-5)
        begin = first + 1 + number * TEST
        assert window.out_of_sample.trades == sum(begin <= i < begin + TEST for i in book.exits)
