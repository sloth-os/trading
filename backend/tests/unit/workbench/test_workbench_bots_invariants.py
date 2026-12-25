"""A live bot decides like the backtest, once per bar, whatever the order in which data arrive.

Hypothesis generates situations: prices, late, missing and ended bars, a split that shows in the bars before or after
it is booked, a dividend, sources that fall silent, restarts, interrupted runs, and what users and administrators do
meanwhile. The real services run through each of them on scripted sources and a clock that jumps from one event to
the next. Every evaluation is compared with :func:`expected_orders`, plain arithmetic on the prices of the situation
that uses nothing of the code it checks, and the waits and runs with the rules of ``04-quant.md`` §7.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import functools
import itertools
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from hypothesis import HealthCheck, Phase, example, given, seed, settings
from hypothesis import strategies as st
from sqlalchemy import select, update

import app.workbench.bots as bots_module
from app.api.migrations import upgrade_database
from app.core.config import Settings
from app.core.errors import AppError
from app.db.models.identity import User
from app.db.models.quant import Deployment, DeploymentRun
from app.db.models.sim import Account, CashTransaction, Order, Position
from app.db.session import Database, make_database
from app.engine.types import InstrumentInfo, OrderRequest, Side
from app.marketdata.types import BarData, date_to_epoch, epoch_to_date
from app.quant import BacktestConfig, BacktestError, StrategyRunner, run_backtest
from app.quant.templates import get_template
from app.sim.service import Simulator
from app.workbench.bots import BotService, DeploymentCreate, DeploymentUpdate, _NotReady
from app.workbench.strategies import StrategyService
from tests.integration.sim.support import open_account
from tests.unit.sim.fakes import FakeMarketData, Harness, make_harness

# --------------------------------------------------------------------------------------------------
# The situation
# --------------------------------------------------------------------------------------------------

DAY = timedelta(days=1)
WEEK = 7 * DAY
#: Bars begin here, far enough before every situation for the longest rule.
HISTORY = date(2024, 11, 4)
#: The first days of the situations: before a weekend, before Thanksgiving, a shortened session, a plain Monday.
FIRST_DAYS = (date(2024, 12, 2), date(2024, 11, 22), date(2024, 11, 27), date(2024, 11, 29))
HOLIDAY, SHORT_SESSION = date(2024, 11, 28), date(2024, 11, 29)
STOCKS, COINS = ("AAA", "BBB", "CCC"), ("BTC-USD", "ETH-USD")
SYMBOLS = (*STOCKS, *COINS)
#: The situation begins at 15:00 UTC, in the session. New York is five hours behind.
BEGIN = 15 * 60
MIDNIGHT_NY, PRE_MARKET = 5 * 60, 9 * 60
#: Minutes of a day at which the clock always stops: just after the end of the UTC day, the first trades, the open and
#: the close.
STOPS = (2, PRE_MARKET + 5, 14 * 60 + 32, 21 * 60 + 2)
WAIT = timedelta(hours=6)
ATTEMPTS = timedelta(minutes=5)
NEVER = 10**6


@dataclass(frozen=True)
class Series:
    """The market of one symbol. Days count from the first day of the situation."""

    #: Changes from one day to the next in percent, repeated.
    moves: tuple[int, ...] = (1,)
    #: Minutes by which the bars of the situation come late, by day, repeated.
    delays: tuple[int, ...] = (0,)
    #: The day of the last bar; ``None``: it goes on.
    last: int | None = None
    #: There is a price although the bars have ended (their source is stuck).
    quoted: bool = False
    #: A day without a bar.
    hole: int | None = None


@dataclass(frozen=True)
class Split:
    symbol: str = "AAA"
    ratio: float = 2.0
    day: int = 1
    #: Minutes from midnight of the ex-date in New York until the sources report it.
    known: int = 0


@dataclass(frozen=True)
class Event:
    day: int
    minute: int
    kind: str
    value: int = 0
    symbol: str = "AAA"


@dataclass(frozen=True)
class Scenario:
    rule: str = "sixty_forty"
    symbols: tuple[str, ...] = ("AAA", "BBB")
    #: ``sma_crossover`` only: buys only while this symbol rises.
    reference: str | None = None
    #: Bars after which ``sma_crossover`` closes a position (``None``: 3), and between two rebalances of the others, the
    #: last one on the first day of the history (``None``: every day).
    patience: int | None = None
    start: int = 0
    days: int = 2
    series: Mapping[str, Series] = field(default_factory=dict)
    #: Holdings at the beginning in percent of 10,000 dollars.
    held: Mapping[str, int] = field(default_factory=dict)
    split: Split | None = None
    dividend: tuple[str, int, int] | None = None  # symbol, day of the ex-date, percent of the price
    events: tuple[Event, ...] = ()
    #: Who comes first at a stop of the clock: the live cycle, the bots that wait, or the users.
    order: tuple[str, ...] = ("cycle", "bots", "users")


def in_new_york(day: date) -> bool:
    return day.weekday() < 5 and day != HOLIDAY


def next_session(day: date) -> date:
    day += DAY
    while not in_new_york(day):
        day += DAY
    return day


def at(day: date, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(minutes=minute)


def completed(symbol: str, day: date) -> datetime:
    """When the bar of ``day`` ends."""
    if symbol in COINS:
        return at(day + DAY)
    return at(day, 18 * 60 if day == SHORT_SESSION else 21 * 60)


def trades_on(symbol: str, day: date) -> bool:
    return symbol in COINS or in_new_york(day)


class World:
    """What is true and what the sources have delivered at a moment."""

    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario
        self.first = FIRST_DAYS[scenario.start]
        self.now = at(self.first, BEGIN)
        self.silent_since: datetime | None = None
        #: Prices before any split.
        self.prices: dict[str, dict[date, float]] = {}
        for symbol in SYMBOLS:
            price, day, prices = 100.0, HISTORY, {}
            moves = self.series(symbol).moves
            while day <= self.first + (scenario.days + 4) * DAY:
                price = round(price * (1 + moves[(day - HISTORY).days % len(moves)] / 100), 2)
                if trades_on(symbol, day):
                    prices[day] = price
                day += DAY
            self.prices[symbol] = prices
        self._arrivals: dict[str, list[tuple[date, datetime]]] = {}
        split = scenario.split
        self.ex_date = date.max
        if split is not None:
            self.ex_date = self.first + split.day * DAY
            if not in_new_york(self.ex_date):
                self.ex_date = next_session(self.ex_date)

    def series(self, symbol: str) -> Series:
        return self.scenario.series.get(symbol, Series())

    def date(self, offset: int) -> date:
        return self.first + offset * DAY

    @property
    def seen(self) -> datetime:
        """The last moment whose data the sources have delivered."""
        return self.now if self.silent_since is None else self.silent_since

    # ---- bars

    def last_day(self, symbol: str) -> date:
        last = self.series(symbol).last
        return date.max if last is None else self.date(last)

    def arrival(self, symbol: str, day: date) -> datetime | None:
        """When the bar of ``day`` can be read; ``None``: never."""
        series = self.series(symbol)
        if day > self.last_day(symbol) or (series.hole is not None and day == self.date(series.hole)):
            return None
        end = completed(symbol, day)
        offset = (day - self.first).days
        return end if offset < 0 else end + timedelta(minutes=series.delays[offset % len(series.delays)])

    def days(self, symbol: str) -> list[date]:
        """The days whose bars are there. Bars come in order: a late one holds up those after it."""
        if symbol not in self._arrivals:
            arrivals = [(day, self.arrival(symbol, day)) for day in self.prices[symbol]]
            self._arrivals[symbol] = [(day, arrives) for day, arrives in arrivals if arrives is not None]
        return [day for day, _ in itertools.takewhile(lambda item: item[1] <= self.seen, self._arrivals[symbol])]

    # ---- the split

    def is_split(self, symbol: str) -> bool:
        return self.scenario.split is not None and self.scenario.split.symbol == symbol

    def _from_midnight(self, minutes: int) -> datetime:
        return at(self.ex_date, MIDNIGHT_NY + minutes)

    def split_known(self) -> bool:
        """The sources have reported the split, or delivered a bar from after it."""
        split = self.scenario.split
        return split is not None and (
            self._from_midnight(split.known) <= self.seen or any(day >= self.ex_date for day in self.days(split.symbol))
        )

    def divided(self, symbol: str) -> bool:
        """The bars are on the basis after the split: from midnight of the ex-date, if it is known by then."""
        return self.is_split(symbol) and self.split_known() and self.now >= self._from_midnight(0)

    @property
    def new_basis(self) -> datetime:
        return at(self.ex_date, PRE_MARKET)

    def ratio(self, symbol: str) -> float:
        split = self.scenario.split
        return split.ratio if split is not None and split.symbol == symbol else 1.0

    def bars(self, symbol: str) -> dict[date, float]:
        """The delivered closes, on the basis of the moment."""
        divisor = self.ratio(symbol) if self.divided(symbol) else 1.0
        return {day: self.prices[symbol][day] / divisor for day in self.days(symbol)}

    # ---- quotes

    def quote(self, symbol: str) -> tuple[float, datetime] | None:
        """The last price and its time."""
        series, day = self.series(symbol), self.seen.date()
        if symbol in STOCKS:
            while not in_new_york(day) or at(day, PRE_MARKET) > self.seen:
                day -= DAY
        limit = self.last_day(symbol)
        if day > limit and not series.quoted:
            if limit < HISTORY:
                return None
            while limit not in self.prices[symbol]:
                limit -= DAY
            return self.prices[symbol][limit], completed(symbol, limit) - timedelta(minutes=1)
        made = min(self.seen, at(day + DAY, 60)) if symbol in STOCKS else self.seen
        divisor = self.ratio(symbol) if made >= self.new_basis else 1.0
        return self.prices[symbol][day] / divisor, made

    # ---- what a decision needs

    def missing(self, symbol: str, day: date) -> bool:
        """The bar of ``day`` should be there and is not. An instrument without a bar for more than a week has ended
        when its sources answer and have no later price."""
        if not trades_on(symbol, day):
            return False
        days = [known for known in self.days(symbol) if known <= day]
        if day in days:
            return False
        if days and days[-1] >= day - WEEK:
            return True
        quote = self.quote(symbol)
        recent = quote is not None and quote[1].date() > (days[-1] if days else day - WEEK)
        return self.silent_since is not None or recent


# --------------------------------------------------------------------------------------------------
# The calculation: what the rules of the templates order at the close of a day
# --------------------------------------------------------------------------------------------------


@dataclass
class Books:
    """The account at the moment of a decision."""

    cash: float
    reserved: float
    held: dict[str, float]
    #: First day on which the position is counted.
    since: dict[str, date]
    #: Holdings without any bar are worth this, and those the strategy does not read while their bar is late.
    quotes: dict[str, float]
    #: Paid already, for an ex-date after the decision bar whose close still contains it.
    early_dividends: float
    #: Bound to the other kind of prices, the account stands still.
    rests: bool
    entering: set[str]
    closing: set[str]
    rebalanced: date | None


@dataclass(frozen=True)
class Wanted:
    symbol: str
    side: str
    shares: float | None = None
    money: float | None = None


def mean(values: list[float]) -> float:
    """Exactly the price when all prices are the same, or a rule would see averages cross that are equal."""
    return values[-1] + sum(value - values[-1] for value in values) / len(values)


def expected_orders(
    scenario: Scenario, symbols: tuple[str, ...], bars: Mapping[str, Mapping[date, float]], day: date, books: Books
) -> tuple[list[Wanted], bool]:
    """The orders at the close of ``day``, and whether a rebalance was carried out or found unnecessary."""
    closes = {symbol: [price for when, price in series.items() if when <= day] for symbol, series in bars.items()}
    has_bar = {symbol: day in bars[symbol] for symbol in bars}
    worth = {
        symbol: shares * (closes[symbol][-1] if closes.get(symbol) else books.quotes[symbol])
        for symbol, shares in books.held.items()
    }
    equity = books.cash - books.early_dividends + sum(worth.values())
    funds = max(0.0, books.cash - books.reserved)
    if scenario.rule == "sma_crossover":
        return crossover_orders(scenario, symbols, bars, closes, has_bar, day, books, equity, funds * 0.995), False

    exchange = [s for s in symbols if s in STOCKS and closes[s] and max(d for d in bars[s] if d <= day) >= day - WEEK]
    if books.rebalanced is not None:
        since = {when for symbol in symbols for when in bars[symbol] if books.rebalanced < when <= day}
        if len(since) < (scenario.patience or 1):
            return [], False
    if exchange and not in_new_york(day):
        return [], False
    weights = target_weights(scenario, symbols, closes, has_bar)
    if weights is None:
        return [], False
    kept = {s for s in symbols if books.held.get(s) and not has_bar[s]}
    buffer = 0.01 if scenario.rule == "sixty_forty" else 0.02
    wanted = sum(weight for symbol, weight in weights.items() if symbol not in kept)
    room = max(0.0, 1 - buffer - sum(worth[symbol] for symbol in kept) / equity)
    if kept and wanted > room:
        weights = {symbol: weight * room / wanted for symbol, weight in weights.items()}
    gaps = {s: equity * weights.get(s, 0.0) - worth.get(s, 0.0) for s in symbols if s not in kept and closes[s]}
    lost = [s for s in gaps if worth.get(s) and not weights.get(s)]
    if scenario.rule == "sixty_forty" and not lost and max(map(abs, gaps.values()), default=0.0) < 0.02 * equity:
        return [], True
    orders = []
    for symbol, gap in gaps.items():
        if symbol in lost:
            orders.append(Wanted(symbol, "sell", shares=books.held[symbol]))
        elif worth.get(symbol) and gap <= -0.0005 * equity:
            orders.append(Wanted(symbol, "sell", shares=-gap / closes[symbol][-1]))
        else:
            continue
        funds += -gap
    buys = {symbol: gap for symbol, gap in gaps.items() if gap >= 0.0005 * equity and has_bar[symbol]}
    share = min(1.0, funds * 0.995 / sum(buys.values())) if buys else 0.0
    orders += [Wanted(s, "buy", money=gap * share) for s, gap in buys.items() if gap * share >= 0.0005 * equity]
    return orders, True


def target_weights(
    scenario: Scenario, symbols: tuple[str, ...], closes: Mapping[str, list[float]], has_bar: Mapping[str, bool]
) -> dict[str, float] | None:
    if scenario.rule == "sixty_forty":
        table = dict(zip(scenario.symbols, FIXED_WEIGHTS, strict=False))
        ready = [symbol for symbol in symbols if has_bar[symbol]]
        return {s: table[s] * 0.99 for s in ready if s in table} if ready else None
    # Momentum: the best of the others when it rose over two bars, else the last symbol.
    *others, haven = symbols
    ready = [symbol for symbol in others if has_bar[symbol]]
    if not ready:
        return None
    rises = {symbol: closes[symbol][-1] / closes[symbol][-3] - 1 for symbol in ready}
    best = max(ready, key=lambda symbol: rises[symbol])
    if rises[best] > 0:
        return {best: 0.98}
    return {haven: 0.98} if has_bar[haven] else {}


def crossover_orders(
    scenario: Scenario,
    symbols: tuple[str, ...],
    bars: Mapping[str, Mapping[date, float]],
    closes: Mapping[str, list[float]],
    has_bar: Mapping[str, bool],
    day: date,
    books: Books,
    equity: float,
    funds: float,
) -> list[Wanted]:
    """Two-bar over three-bar average; at most two positions of 40 % each, for a limited number of bars."""
    sells: list[Wanted] = []
    entries: list[tuple[float, str]] = []
    taken = 0
    calm = True
    if scenario.reference is not None:
        reference = closes[scenario.reference]
        calm = len(reference) >= 2 and reference[-1] > mean(reference[-2:])
    for symbol in symbols:
        prices = closes[symbol]
        above = below = False
        if has_bar[symbol]:
            fast, slow = mean(prices[-2:]), mean(prices[-3:])
            fast_before, slow_before = mean(prices[-3:-1]), mean(prices[-4:-1])
            above = fast > slow and fast_before <= slow_before
            below = fast < slow and fast_before >= slow_before
        if books.held.get(symbol):
            taken += 1
            age = sum(1 for when in bars[symbol] if books.since[symbol] <= when <= day)
            if (below or age >= (scenario.patience or 3)) and symbol not in books.closing:
                sells.append(Wanted(symbol, "sell", shares=books.held[symbol]))
        elif symbol in books.entering:
            taken += 1
        elif above and calm:
            entries.append((prices[-1] / prices[-3] - 1, symbol))
    buys = []
    for _rise, symbol in sorted(entries, key=lambda entry: -entry[0]):
        amount = min(0.4 * equity, funds)
        if taken < 2 and amount >= 0.2 * equity:
            buys.append(Wanted(symbol, "buy", money=amount))
            taken, funds = taken + 1, funds - amount
    return sells + buys


# --------------------------------------------------------------------------------------------------
# The services under test
# --------------------------------------------------------------------------------------------------

FIXED_WEIGHTS = (0.5, 0.3, 0.1, 0.1)


def strategy(scenario: Scenario) -> dict[str, Any]:
    """The template with periods of a few bars, and a drawdown stop that these prices never reach."""
    spec = copy.deepcopy(get_template(scenario.rule).to_dict()["spec"])
    spec["universe"] = list(scenario.symbols)
    spec["risk"] = {"max_drawdown_stop_pct": 0.5}
    if scenario.rule == "sma_crossover":
        spec["params"] = {}
        spec["indicators"] = {"fast_ma": "sma(close, 2)", "slow_ma": "sma(close, 3)"}
        spec["signals"]["rank_by"] = "roc(close, 2)"
        spec["sizing"] = {"method": "percent_equity", "value": 0.4, "max_positions": 2}
        spec["risk"] |= {"max_holding_bars": scenario.patience or 3, "stop_loss_pct": 0.4}
        if scenario.reference is not None:
            spec["indicators"]["calm"] = {"symbol": scenario.reference, "expr": "close > sma(close, 2)"}
            spec["signals"]["long_entry"] = "crossover(fast_ma, slow_ma) and calm"
    elif scenario.rule == "sixty_forty":
        spec["rebalance"] |= {
            "schedule": "daily",
            "weights": dict(zip(scenario.symbols, FIXED_WEIGHTS, strict=False)),
        }
    else:
        spec["params"] = {}
        spec["universe"] = list(scenario.symbols[:-1])
        spec["indicators"] = {"momentum": "roc(close, 2)"}
        spec["rebalance"] |= {"schedule": "daily", "fallback_symbol": scenario.symbols[-1]}
    if scenario.patience is not None and spec["mode"] == "rebalance":
        spec["rebalance"] |= {"schedule": "every_n_bars", "every_n_bars": scenario.patience}
    return spec


class ClockLoop(asyncio.SelectorEventLoop):
    """Timers of the event loop follow the clock of the situation."""

    ahead = 0.0

    def time(self) -> float:
        return super().time() + self.ahead

    def run_in_executor(self, executor: Any, func: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
        """At once and in this thread: an evaluation takes no time and every run of a situation is the same."""
        done = self.create_future()
        done.set_result(func(*args))
        return done


class DirectQueue:
    """Stands for the queue of a database connection and its thread: a statement is carried out when it is put in."""

    def __init__(self, **_thread: Any) -> None: ...

    def start(self) -> None: ...

    def put_nowait(self, item: tuple[asyncio.Future[Any] | None, Callable[[], Any]]) -> None:
        future, function = item
        try:
            result = function()
        except Exception as exc:
            if future is None:
                raise
            future.set_exception(exc)
        else:
            if future is not None:
                future.set_result(result)


class Sources(FakeMarketData):
    """A new process has asked nobody yet: it takes its sources for answering until the first request."""

    asked = False

    def forget(self) -> None:
        self._quotes.clear()
        self._split_listeners.clear()
        self.asked = False

    def answering(self, symbol: str | None = None) -> bool:
        return self.sources_answer or not self.asked

    async def quotes(self, symbols: Any, **options: Any) -> Any:
        self.asked = True
        return await super().quotes(symbols, **options)

    async def bars(self, symbol: str, **options: Any) -> Any:
        self.asked = True
        return await super().bars(symbol, **options)


class WatchedBots(BotService):
    """Shows every evaluation to the lab, before and after."""

    lab: Lab

    async def _run(self, *args: Any, **options: Any) -> Any:
        """The attempts of waiting bots begin when the lab lets them: the order at one stop of the clock is drawn."""
        task = asyncio.current_task()
        if task in self._retries.values() and not self.lab.attempts.is_set():
            self.lab.queued.add(task)
            await self.lab.attempts.wait()
            self.lab.queued.discard(task)
        return await super()._run(*args, **options)

    async def _evaluate(self, row: Any, view: Any, bar_ts: datetime, started: datetime, **options: Any) -> Any:
        day = bar_ts.date()
        self.lab.running += 1
        try:
            books, mixed = await self.lab.read_books(day, manual=options["manual"])
            try:
                outcome = await super()._evaluate(row, view, bar_ts, started, **options)
            except _NotReady:
                self.lab.waited(day, mixed)
                raise
            self.lab.evaluated(day, books, mixed, outcome, manual=options["manual"])
            return outcome
        finally:
            self.lab.running -= 1


class Lab:
    """Drives one situation through the services and checks the rules."""

    def __init__(self, scenario: Scenario, db: Database, config: Settings) -> None:
        self.scenario, self.db, self.config = scenario, db, config
        self.world = World(scenario)
        self.problems: list[str] = []
        self.log: list[str] = []
        self.symbols = scenario.symbols
        self.running = 0
        self.on = False
        self.active = self.enabled = self.open = True
        #: When the bot was started.
        self.started = self.world.now
        self.decided: list[date] = []
        self.rebalanced: date | None = None
        #: Since when the pending decision has had everything it needs, without a pause.
        self.complete_since: tuple[date, datetime] | None = None
        #: Since when the server has been on.
        self.on_since = self.world.now
        self.disturbed = self.world.now - 30 * DAY
        self.crash_after: int | None = None
        self.crashed = asyncio.Event()
        #: Set while waiting bots may look again, and those that are kept from it.
        self.attempts, self.queued = asyncio.Event(), set[Any]()
        #: The split was reported to the server, and the live cycle has looked at the books up to here.
        self.announced, self.booked_until = False, datetime.min.replace(tzinfo=UTC)
        self.last_run_id = 0

    def fail(self, text: str) -> None:
        self.problems.append(f"{self.world.now:%a %d %H:%M} {text}")

    # ---- the server

    async def open_lab(self) -> None:
        self.h: Harness = await make_harness(self.db, self.config, self.world.now)
        market = Sources(self.db, self.h.clock)
        self.h.market = market
        bots_module.utcnow = self.h.clock
        for symbol in SYMBOLS:
            coin = symbol in COINS
            await market.add_instrument(
                symbol, asset_class="crypto" if coin else "equity", calendar="24x7" if coin else "XNYS"
            )
        self.strategies = StrategyService(self.db, market, lambda: self.config)  # type: ignore[arg-type]
        await self.deliver()
        await self.switch_on(resume=False)
        account = await open_account(self.h, self.h.alice, 1)
        self.account_id = account.account.id
        await self.fund()
        await self.h.sim.live.tick()
        saved = await self.strategies.create(self.h.alice, strategy(self.scenario))
        bot = await self.bots.create(
            self.h.alice, DeploymentCreate(name="Bot", strategy_id=saved.strategy.id, account_id=self.account_id)
        )
        self.bot_id = bot.id
        if self.scenario.patience is not None:
            self.rebalanced = HISTORY
            async with self.db.write_session() as session:
                state = {"last_rebalance_ts": int(at(HISTORY).timestamp()), "resets": 0}
                await session.execute(update(Deployment).where(Deployment.id == bot.id).values(state=state))

    async def fund(self) -> None:
        """The holdings of the beginning, bought long ago."""
        async with self.db.write_session() as session:
            account = await session.get(Account, self.account_id)
            assert account is not None
            for symbol, percent in self.scenario.held.items():
                quote = self.world.quote(symbol)
                if quote is None:
                    continue
                cost = Decimal(percent * 100)
                session.add(
                    Position(
                        account_id=self.account_id,
                        instrument_id=self.h.market._instruments[symbol].id,
                        symbol=symbol,
                        qty=round(cost / Decimal(quote[0]), 6),
                        cost_basis=cost,
                        opened_ts=at(HISTORY, BEGIN),
                    )
                )
                account.cash -= cost
            account.price_kind = "real"

    async def switch_on(self, *, resume: bool = True) -> None:
        self.h.sim = Simulator(self.config, self.db, self.h.market, self.h.bus, clock=self.h.clock)  # type: ignore[arg-type]
        await self.h.sim.start(live_loop=False)

        async def notify(*_args: Any) -> None:
            return None

        self.bots = WatchedBots(self.db, self.h.sim, self.strategies, lambda: self.config, notify)
        self.bots.lab = self
        self.bots.attach()
        submit = self.h.sim.orders.submit

        async def interrupted(*args: Any, **options: Any) -> Any:
            if self.crash_after is not None and args[2].source == "bot":
                if self.crash_after == 0:
                    self.crash_after = None
                    self.crashed.set()
                    await asyncio.Event().wait()
                self.crash_after -= 1
            return await submit(*args, **options)

        self.h.sim.orders.submit = interrupted  # type: ignore[method-assign]
        self.on, self.on_since = True, self.world.now
        if resume:
            await self.bots.resume_live()

    async def switch_off(self) -> None:
        await self.bots.stop()
        await self.h.sim.stop()
        self.h.market.forget()  # type: ignore[attr-defined]
        self.on, self.running = False, 0
        self.queued.clear()

    # ---- the market

    async def deliver(self) -> None:
        """Put what the sources have at this moment behind the facade."""
        market, world = self.h.market, self.world
        market.sources_answer = world.silent_since is None
        market.frozen = not market.sources_answer
        for symbol in SYMBOLS:
            market._bars[symbol] = {}
            for day, price in world.bars(symbol).items():
                market.set_bar(symbol, day, price)
            quote = world.quote(symbol)
            if quote is None:
                market._upstream.pop(symbol, None)
            else:
                opened = {"open": quote[0]} if symbol in STOCKS else {}
                market.set_quote(symbol, quote[0], ts=quote[1], **opened)
        market._actions = {}
        split = self.scenario.split
        if split is not None and world.split_known():
            action = market.add_action(split.symbol, world.ex_date, "split", split.ratio)
            if self.on and not self.announced:
                self.announced = True
                await market.announce_split(action)
        if self.scenario.dividend is not None:
            symbol, offset, percent = self.scenario.dividend
            ex_date = world.date(offset)
            ex_date = ex_date if in_new_york(ex_date) else next_session(ex_date)
            amount = world.prices[symbol][ex_date] * percent / 100
            if world.divided(symbol) and ex_date < world.ex_date:
                amount /= world.ratio(symbol)
            market.add_action(symbol, ex_date, "dividend", amount)

    # ---- the clock

    async def step(self, moment: datetime, events: list[Event]) -> None:
        loop = asyncio.get_running_loop()
        assert isinstance(loop, ClockLoop)
        seconds = (moment - self.world.now).total_seconds()
        self.world.now = moment
        for event in events:
            if event.kind == "silence":
                self.world.silent_since = moment
            elif event.kind == "answers":
                self.world.silent_since = None
        self.h.clock.set(moment)
        await self.deliver()
        loop.ahead += seconds
        for turn in self.scenario.order:
            if turn == "cycle":
                await self.tick()
            elif turn == "bots":
                self.attempts.set()
                await self.settle()
            else:
                for event in events:
                    await self.apply(event)
                    await self.settle()
        if events or self.scenario.order[0] != "cycle":
            await self.tick()
        self.attempts.clear()
        await self.check()

    async def tick(self) -> None:
        if self.on:
            await self.h.sim.live.tick()
            if self.announced:
                self.booked_until = self.world.now
            await self.settle()

    async def settle(self) -> None:
        """Wait until every bot has decided or sleeps until its next attempt."""
        for _ in range(4):
            await asyncio.sleep(0)
        for _ in range(20_000):
            if self.crashed.is_set():
                self.crashed.clear()
                self.log.append(f"{self.world.now:%a %d %H:%M} killed in the middle of a run")
                await self.switch_off()
                await self.switch_on()
            busy = self.on and (
                self.running
                or self.bots._live_runs
                or self.h.sim.live._background
                or not all(asleep(task) or task in self.queued for task in self.bots._retries.values())
            )
            if not busy:
                return
            await asyncio.sleep(0.0003)
        raise AssertionError("the bots do not come to rest")

    async def apply(self, event: Event) -> None:
        """What users and administrators do. A server that is off hears nothing."""
        if event.kind == "on" and not self.on:
            await self.switch_on()
        if not self.on or event.kind in ("on", "silence", "answers"):
            return
        self.log.append(f"{self.world.now:%a %d %H:%M} {event.kind} {event.symbol} {event.value}")
        user, bots, accounts = self.h.alice, self.bots, self.h.sim.accounts
        try:
            match event.kind:
                case "off":
                    await self.switch_off()
                case "restart":
                    await self.switch_off()
                    await self.switch_on()
                case "crash":
                    self.crash_after = event.value % 3
                case "run":
                    await self.run_by_hand()
                case "stop" | "pause":
                    status: Any = "stopped" if event.kind == "stop" else "paused"
                    await bots.update(user, self.bot_id, DeploymentUpdate(status=status, cancel_orders=event.value > 0))
                    self.active = False
                case "start":
                    await bots.update(user, self.bot_id, DeploymentUpdate(status="active"))
                    if not self.active:
                        self.active, self.started = True, self.world.now
                case "edit":
                    kept = self.scenario.symbols if event.value % 2 else self.scenario.symbols[-2:]
                    before = self.timetable()
                    await bots.update(user, self.bot_id, DeploymentUpdate(symbols=self.universe(kept)))
                    self.symbols = kept
                    if self.timetable() != before:
                        self.started = self.world.now
                case "trade":
                    await self.trade(event)
                case "reset":
                    await accounts.reset(user, self.account_id, starting_cash=Decimal(4000))
                    self.rebalanced = None
                case "withdraw":
                    async with self.db.read_session() as session:
                        account = await session.get(Account, self.account_id)
                        assert account is not None
                        amount = round(account.cash * Decimal("0.9"), 2)
                    await accounts.withdraw(user, self.account_id, amount)
                case "close":
                    await bots.update(user, self.bot_id, DeploymentUpdate(status="stopped"))
                    self.active = False
                    await accounts.close(user, self.account_id)
                    self.open = False
                case "generated" | "real":
                    self.disturbed = self.world.now
                    self.h.market.mode = "synthetic" if event.kind == "generated" else "live"
                    self.h.sim.live.prices_changed()
                case "disable" | "enable":
                    self.enabled, self.disturbed = event.kind == "enable", self.world.now
                    async with self.db.write_session() as session:
                        values = {"status": "active" if self.enabled else "disabled"}
                        await session.execute(update(User).where(User.id == user).values(**values))
                case _:
                    raise ValueError(event.kind)
        except AppError as exc:
            self.log.append(f"  refused: {exc.code}")

    def universe(self, symbols: tuple[str, ...]) -> list[str]:
        """The symbols of the bot; the haven of the rotation is part of the strategy."""
        return list(symbols[:-1] if self.scenario.rule == "dual_momentum" else symbols)

    async def run_by_hand(self) -> None:
        if self.enabled:
            run = asyncio.create_task(self.bots.run_now(self.h.alice, self.bot_id))
            killed = asyncio.create_task(self.crashed.wait())
            await asyncio.wait({run, killed}, return_when=asyncio.FIRST_COMPLETED)
            killed.cancel()
            if self.crashed.is_set():
                run.cancel()
                await asyncio.gather(run, return_exceptions=True)
            else:
                await run

    async def trade(self, event: Event) -> None:
        """An order at the market that fills at once, or none."""
        quote, symbol = self.world.quote(event.symbol), event.symbol
        if quote is None or self.world.silent_since is not None or quote[1] != self.world.now:
            return
        minute = self.world.now.hour * 60 + self.world.now.minute
        if symbol in STOCKS and not 14 * 60 + 30 <= minute < 18 * 60:
            return
        async with self.db.read_session() as session:
            row = await session.scalar(
                select(Position).where(Position.account_id == self.account_id, Position.symbol == symbol)
            )
        if event.value > 0:
            request = OrderRequest(symbol, Side.BUY, notional=Decimal(event.value * 100))
        elif row is not None:
            request = OrderRequest(symbol, Side.SELL, qty=round(row.qty * -event.value / 100, 6))
        else:
            return
        await self.h.sim.orders.submit(self.h.alice, self.account_id, request)

    # ---- the rules

    def timetable(self) -> tuple[bool, bool]:
        """Whether the decisions wait for the end of the UTC day, and whether every such day has one."""
        read = {*self.symbols, self.scenario.reference}
        return not read.isdisjoint(COINS), not set(self.symbols).isdisjoint(COINS)

    def complete_at(self, day: date) -> datetime:
        """When the bars of the decision bar ``day`` were complete."""
        return completed(COINS[0] if self.timetable()[0] else STOCKS[0], day)

    def latest(self) -> tuple[date, datetime]:
        """The latest decision bar and when it was complete."""
        _, every_day = self.timetable()
        day = self.world.now.date()
        while True:
            end = self.complete_at(day)
            if (every_day or in_new_york(day)) and end <= self.world.now:
                return day, end
            day -= DAY

    def reads(self) -> list[str]:
        read = [*self.symbols, *([self.scenario.reference] if self.scenario.reference else [])]
        return list(dict.fromkeys(read))

    async def read_books(self, day: date, *, manual: bool = False) -> tuple[Books, set[str]]:
        """The account now, and the holdings whose bars are on another side of the split than the shares."""
        world = self.world
        async with self.db.read_session() as session:
            account = await session.get(Account, self.account_id)
            assert account is not None
            positions = list(await session.scalars(select(Position).where(Position.account_id == self.account_id)))
            orders = list(
                await session.scalars(
                    select(Order).where(
                        Order.account_id == self.account_id,
                        Order.status.in_(("new", "partially_filled")),
                        Order.parent_order_id.is_(None),
                    )
                )
            )
            ledger = list(
                await session.scalars(select(CashTransaction).where(CashTransaction.account_id == self.account_id))
            )
        # A scheduled run that is repeated decides again on the orders it has placed: they do not count.
        own = "" if manual else f"bot-{self.bot_id}-{int(at(day).timestamp())}-"
        orders = [order for order in orders if order.client_order_id != f"{own}{order.symbol}"]
        paid = [row for row in ledger if row.ref_type == "dividend" and row.ref_id.rpartition(":")[2] > f"{day}"]
        booked = any(row.ref_type == "split" for row in ledger)
        mixed = {
            position.symbol
            for position in positions
            if world.is_split(position.symbol)
            and world.divided(position.symbol) != (booked or position.opened_ts >= world.new_basis)
        }
        quotes = {position.symbol: world.quote(position.symbol) for position in positions}
        return Books(
            cash=float(account.cash),
            reserved=sum(float(order.notional or 0) for order in orders if order.side == "buy"),
            held={position.symbol: float(position.qty) for position in positions},
            since={position.symbol: position.opened_ts.date() for position in positions},
            quotes={symbol: quote[0] for symbol, quote in quotes.items() if quote is not None},
            early_dividends=float(sum(row.amount for row in paid)),
            rests=account.price_kind not in (None, "real" if self.h.market.mode == "live" else "generated"),
            entering={order.symbol for order in orders if order.side == "buy"},
            closing={order.symbol for order in orders if order.reduce_only},
            rebalanced=self.rebalanced,
        ), mixed

    def split_unclear(self, mixed: set[str]) -> bool:
        """The bars and the account are on different sides of the split. A bot may also wait when it holds nothing:
        until trading on the new basis begins, and for the next look of the live cycle at a split just reported."""
        world, split = self.world, self.scenario.split
        if split is None or split.symbol not in self.symbols:
            return False
        if not world.divided(split.symbol):
            return bool(mixed)
        return bool(mixed) or world.now < world.new_basis or self.booked_until < world.new_basis or not self.announced

    def waited(self, day: date, mixed: set[str]) -> None:
        late = [symbol for symbol in self.reads() if self.world.missing(symbol, day)]
        self.log.append(f"{self.world.now:%a %d %H:%M} waits on {day:%a %d}: {late}")
        if not late and not self.split_unclear(mixed):
            self.fail(f"waits on {day} although everything is there")

    def evaluated(self, day: date, books: Books, mixed: set[str], outcome: Any, *, manual: bool) -> None:
        kind = "by hand" if manual else "scheduled"
        late = [symbol for symbol in self.reads() if self.world.missing(symbol, day)]
        self.log.append(
            f"{self.world.now:%a %d %H:%M} {kind} {outcome.status} on {day:%a %d}: "
            f"{outcome.signals.get('intents')} {books}"
        )
        if not (self.active and self.enabled and self.open) or books.rests:
            self.fail(f"evaluated on {day} although the bot rests")
        if not manual:
            if self.decided and day <= self.decided[-1]:
                self.fail(f"decides on {day} after {self.decided[-1]}")
            if self.complete_at(day) < self.started:
                self.fail(f"decides on {day}, which was complete before the bot was started")
            self.decided.append(day)
        if outcome.status == "skipped":
            nothing = not any(day in self.world.bars(symbol) for symbol in self.symbols)
            unclear = self.split_unclear(mixed)
            if not outcome.log or not (late or unclear or nothing):
                self.fail(f"skips {day} without a reason: {outcome.log}")
            if (late or unclear) and not manual and self.world.now < self.complete_at(day) + WAIT:
                self.fail(f"gives {day} up before the wait is over")
            return
        if outcome.status != "done":
            self.fail(f"run on {day}: {outcome.status} {outcome.log}")
            return
        if manual and (not self.decided or day > self.decided[-1]):
            self.decided.append(day)
        if late or not mixed.isdisjoint(self.symbols):
            self.fail(f"decides on {day} without the bars of {late}, on two bases of {sorted(mixed)}")
            return
        bars = {symbol: self.world.bars(symbol) for symbol in {*self.reads(), *books.held}}
        for symbol in books.held.keys() - self.reads():
            if self.world.missing(symbol, day) or symbol in mixed:
                bars[symbol] = {}
        wanted, carried_out = expected_orders(self.scenario, self.symbols, bars, day, books)
        intents = outcome.signals["intents"]
        found = [Wanted(i["symbol"], i["side"], shares=i.get("qty"), money=i.get("notional")) for i in intents]
        if not same_orders(wanted, found):
            self.fail(f"on {day} orders {found} instead of {wanted}; {books}")
        refused = [item for item in outcome.signals["rejections"] if item["side"] == "buy" and "in" in item["reason"]]
        sold = len(outcome.order_ids) > sum(1 for item in wanted if item.side == "buy") - len(refused)
        if carried_out and not (refused and sold):
            self.rebalanced = day

    async def check(self) -> None:
        """At a stop of the clock: a decision that could be made has been made, and no wait ends in silence."""
        now = self.world.now
        day, end = self.latest()
        due = (
            self.on
            and self.active
            and self.enabled
            and self.open
            and self.started < end
            and self.disturbed < end
            and not (self.decided and self.decided[-1] >= day)
        )
        books, mixed = await self.read_books(day)
        if books.rests:
            due, self.disturbed = False, now
        incomplete = self.split_unclear(mixed) or any(self.world.missing(symbol, day) for symbol in self.reads())
        if not due or incomplete:
            self.complete_since = None
        elif self.complete_since is None or self.complete_since[0] != day:
            self.complete_since = (day, now)
        elif now - self.complete_since[1] >= ATTEMPTS:
            self.fail(f"has not decided on {day}, complete since {self.complete_since[1]}")
        if due and now - max(end, self.on_since) > WAIT + 14 * ATTEMPTS and self.waits_since_long(now, end):
            self.fail(f"says nothing about {day}")
        async with self.db.read_session() as session:
            runs = list(
                await session.scalars(
                    select(DeploymentRun).where(DeploymentRun.id > self.last_run_id).order_by(DeploymentRun.id)
                )
            )
        for run in runs:
            self.last_run_id = run.id
            if run.status == "failed" or not run.log:
                self.fail(f"run on {run.world_ts.date()} {run.status}: {run.log!r}")
        assert not self.problems, "\n".join([*self.problems, "", *self.log])

    def waits_since_long(self, now: datetime, end: datetime) -> bool:
        """Two stops of the clock lie after the end of the wait: the last attempt has been made."""
        over = max(end, self.on_since) + WAIT + ATTEMPTS
        return sum(1 for stop in stops(self.scenario) if over < stop <= now) >= 2


def same_orders(wanted: list[Wanted], found: list[Wanted]) -> bool:
    """Equal but for rounding: prices of the engine have four digits, which is a few cents of a whole holding."""

    def close(a: float | None, b: float | None, slack: float) -> bool:
        return (a is None) == (b is None) and abs((a or 0.0) - (b or 0.0)) <= slack + 2e-4 * abs(a or 0.0)

    left, right = sorted(wanted, key=lambda o: o.symbol), sorted(found, key=lambda o: o.symbol)
    return len(left) == len(right) and all(
        (a.symbol, a.side) == (b.symbol, b.side) and close(a.shares, b.shares, 0.02) and close(a.money, b.money, 0.1)
        for a, b in zip(left, right, strict=True)
    )


def asleep(task: asyncio.Task[None]) -> bool:
    """A waiting bot between two attempts."""
    waits_in = getattr(task.get_coro(), "cr_await", None)
    return getattr(waits_in, "cr_code", None) is asyncio.sleep.__code__


def stops(scenario: Scenario) -> list[datetime]:
    """Where the clock stops: at the hours that matter, at every arrival, and at the events."""
    world = World(scenario)
    moments = {at(world.date(day), minute) for day in range(scenario.days + 1) for minute in STOPS}
    moments |= {at(world.date(event.day), event.minute) for event in scenario.events}
    moments |= {completed(symbol, SHORT_SESSION) + timedelta(minutes=2) for symbol in STOCKS}
    for symbol in {*scenario.symbols, scenario.reference} - {None}:
        for day in range(scenario.days + 1):
            if trades_on(str(symbol), world.date(day)):
                arrives = world.arrival(str(symbol), world.date(day))
                moments |= set() if arrives is None else {arrives + timedelta(minutes=1)}
    if scenario.split is not None:
        moments |= {world._from_midnight(scenario.split.known + 1), world._from_midnight(5)}
    limit = at(world.date(scenario.days), 23 * 60 + 59)
    return sorted(moment for moment in moments if world.now < moment <= limit)


async def play(scenario: Scenario, db: Database, config: Settings) -> None:
    lab = Lab(scenario, db, config)
    await lab.open_lab()
    try:
        by_moment: dict[datetime, list[Event]] = {}
        for event in scenario.events:
            by_moment.setdefault(at(lab.world.date(event.day), event.minute), []).append(event)
        for moment in stops(scenario):
            await lab.step(moment, by_moment.get(moment, []))
    finally:
        if lab.on:
            await lab.switch_off()
        await db.dispose()


# --------------------------------------------------------------------------------------------------
# The generator
# --------------------------------------------------------------------------------------------------

#: Minutes of a day at which something happens: during the waits, around the change of basis, in the session.
MINUTES = (15 * 60 + 30, 21 * 60 + 10, 23 * 60, 10, 3 * 60 + 5, MIDNIGHT_NY + 30, 7 * 60, PRE_MARKET + 20, 12 * 60)
#: Those at which the bars carry a split of the day and the account does not, or has just taken it.
NIGHT = (MIDNIGHT_NY + 30, 7 * 60, PRE_MARKET + 20)
KINDS = (
    *("restart", "crash", "off", "silence", "generated"),
    *("run", "stop", "pause", "start", "edit"),
    *("trade", "reset", "withdraw", "close", "disable"),
)
ORDERS = (("cycle", "bots", "users"), ("bots", "users", "cycle"), ("users", "cycle", "bots"))
#: What ends some of them, and after how many minutes: before and after the end of a wait, the next day.
ENDS = {"off": "on", "silence": "answers", "generated": "real", "stop": "start", "pause": "start", "disable": "enable"}
SPELLS = (30, 200, 400, 600, 900, 1500)
#: Minutes by which a bar comes late: within the wait, after it, a day, never.
DELAYS = (0, 0, 0, 9, 65, 200, 350, 420, 800, 1500, NEVER)
MARKETS = st.builds(
    Series,
    moves=st.lists(st.integers(-4, 4), min_size=1, max_size=6).map(tuple),
    delays=st.just((0,)) | st.lists(st.sampled_from(DELAYS), min_size=1, max_size=3).map(tuple),
    last=st.sampled_from((None, None, None, None, None, None, -40, -20, -9, -8, -3, 0, 1)),
    quoted=st.booleans(),
    hole=st.sampled_from((None, None, None, None, -3, 0, 1)),
)


@st.composite
def scenarios(draw: st.DrawFn) -> Scenario:
    rule = draw(st.sampled_from(("sixty_forty", "sma_crossover", "dual_momentum")))
    fewest = 2 if rule == "dual_momentum" else 1
    symbols = tuple(draw(st.lists(st.sampled_from(SYMBOLS), min_size=fewest, max_size=4, unique=True)))
    reference = draw(st.sampled_from((None, None, "BTC-USD", "CCC"))) if rule == "sma_crossover" else None
    days = draw(st.integers(1, 3))
    split = None
    stocks = [symbol for symbol in symbols if symbol in STOCKS]
    markets = {symbol: draw(MARKETS) for symbol in dict.fromkeys([*symbols, *([reference] if reference else [])])}
    if stocks and draw(st.booleans()):
        split = draw(
            st.builds(
                Split,
                symbol=st.sampled_from(stocks),
                ratio=st.sampled_from((2.0, 3.0, 0.5, 0.1)),
                day=st.integers(1, days),
                # Some are reported at a moment at which something else happens as well.
                known=st.sampled_from((-4000, -300, 0, *(minute - MIDNIGHT_NY - 1 for minute in NIGHT), 700, NEVER)),
            )
        )
        # The history of its sources is complete, or the split could not be told from a fall.
        markets[split.symbol] = replace(markets[split.symbol], last=None, hole=None)
    dividend = None
    if stocks and draw(st.booleans()):
        dividend = (draw(st.sampled_from(stocks)), draw(st.integers(0, days + 1)), draw(st.integers(1, 5)))
    event = st.builds(
        Event,
        day=st.integers(0, days),
        minute=st.sampled_from(MINUTES),
        kind=st.sampled_from(KINDS),
        value=st.sampled_from((0, 1, 2, 10, 30, -50, -100)),
        symbol=st.sampled_from(symbols),
    )
    events = draw(st.lists(event, max_size=4))
    for item in list(events):
        if item.kind in ENDS and draw(st.booleans()):
            later, minute = divmod(item.minute + draw(st.sampled_from(SPELLS)), 24 * 60)
            events.append(replace(item, day=item.day + later, minute=minute, kind=ENDS[item.kind]))
    amounts = st.dictionaries(st.sampled_from(symbols), st.sampled_from((10, 24, 30, 70)), max_size=2)
    held = draw(amounts.filter(lambda held: sum(held.values()) <= 100))
    if split is not None and draw(st.booleans()):
        held = {split.symbol: 30}
        kinds = st.sampled_from(("run", "run", "restart"))
        events.append(Event(split.day, draw(st.sampled_from(NIGHT)), draw(kinds), 30, split.symbol))
    if draw(st.integers(0, 4)) == 0:  # off at a close, and for longer than a bot waits
        day, minute = draw(st.integers(0, days - 1)), draw(st.sampled_from((15 * 60 + 30, 21 * 60 + 10)))
        events += [Event(day, minute, "off"), Event(day + 1, draw(st.sampled_from((7 * 60, 12 * 60))), "on")]
    return Scenario(
        rule=rule,
        symbols=symbols,
        reference=reference if reference not in symbols else None,
        patience=draw(st.sampled_from((None, None, 18))),
        start=draw(st.integers(0, len(FIRST_DAYS) - 1)),
        days=days,
        series=markets,
        held=held,
        split=split,
        dividend=dividend,
        events=tuple(sorted(events, key=lambda e: (e.day, e.minute))),
        order=draw(st.sampled_from(ORDERS)),
    )


# --------------------------------------------------------------------------------------------------
# The tests
# --------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def empty_database() -> Iterator[Path]:
    """A migrated database, copied for every situation."""
    shared = Path("/dev/shm")
    with tempfile.TemporaryDirectory(dir=shared if shared.is_dir() else None) as folder:
        path = Path(folder)
        config = lab_settings(path / "empty")

        async def migrate() -> None:
            db = make_database(config)
            await upgrade_database(db)
            await db.dispose()

        asyncio.run(migrate())
        yield path


def lab_settings(folder: Path) -> Settings:
    folder.mkdir()
    return Settings(
        _env_file=None,
        env="test",
        data_dir=folder,
        market_data_mode="synthetic",
        market_poller_enabled=False,
        scheduler_enabled=False,
    )


@functools.cache
def laboratory(empty: Path) -> tuple[Settings, Database]:
    """One database for all situations, so that its statements are compiled once."""
    config = lab_settings(empty / "data")
    return config, make_database(config)


def run(scenario: Scenario, empty: Path) -> None:
    config, db = laboratory(empty)
    for item in config.data_dir.iterdir():
        item.unlink()
    for item in (empty / "empty").iterdir():
        if item.is_file():
            shutil.copy(item, config.data_dir / item.name)
    clock = bots_module.utcnow
    try:
        with (
            patch.multiple("aiosqlite.core", SimpleQueue=DirectQueue, Thread=DirectQueue),
            asyncio.Runner(loop_factory=ClockLoop) as runner,
        ):
            runner.run(play(scenario, db, config))
    finally:
        bots_module.utcnow = clock


def backtested(scenario: Scenario) -> None:
    """The backtest of the situation, decision by decision beside the calculation. A backtest does not wait: the days
    on which a bot would give up for want of a bar are left out."""
    world = World(replace(scenario, split=None))
    world.now = at(world.date(scenario.days + 4), 23 * 60)
    runner = StrategyRunner(strategy(scenario))
    bars = {symbol: world.bars(symbol) for symbol in runner.data_symbols}
    decide, problems = StrategyRunner.decide, list[str]()

    def compared(self: StrategyRunner, prepared: Any, index: int, portfolio: Any, state: Any = None) -> Any:
        decision = decide(self, prepared, index, portfolio, state)
        day = epoch_to_date(int(prepared.ts[index]))
        rebalanced = (state or {}).get("last_rebalance_ts")
        entries = {order.symbol for order in portfolio.working if order.side == "buy"}
        books = Books(
            cash=portfolio.cash,
            reserved=portfolio.cash - portfolio.buying_power,
            held={symbol: position.qty for symbol, position in portfolio.positions.items()},
            since={symbol: epoch_to_date(position.opened_ts) for symbol, position in portfolio.positions.items()},
            quotes={},
            early_dividends=0.0,
            rests=False,
            entering=entries,
            closing={o.symbol for o in portfolio.working if o.reduce_only and not o.is_bracket_leg},
            rebalanced=None if rebalanced is None else epoch_to_date(rebalanced),
        )
        if any(world.missing(symbol, day) for symbol in bars):
            return decision
        wanted, _ = expected_orders(scenario, scenario.symbols, bars, day, books)
        found = [Wanted(i.symbol, i.side, shares=i.qty, money=i.notional) for i in decision.intents]
        if not same_orders(wanted, found):
            problems.append(f"on {day} orders {found} instead of {wanted}; {books}")
        return decision

    series = {
        symbol: BarData.from_rows(symbol, [(date_to_epoch(day), p, p, p, p, 1e6) for day, p in prices.items()])
        for symbol, prices in bars.items()
    }
    config = BacktestConfig(start=world.first, initial_capital=Decimal(10_000), benchmark=None)
    kinds = {s: InstrumentInfo(s, asset_class="crypto" if s in COINS else "equity") for s in runner.traded_symbols}
    with patch.object(StrategyRunner, "decide", compared), contextlib.suppress(BacktestError):  # no bars at all
        run_backtest(strategy(scenario), config, series, instruments=kinds)
    assert not problems, "\n".join(problems)


#: Nothing to buy on the first two days.
LATER = Scenario(
    rule="dual_momentum",
    series={"AAA": Series(moves=(-3, 1, 4, -2)), "BBB": Series(last=-9)},
)

#: More of them, and others: ``BOT_INVARIANT_EXAMPLES=2000 BOT_INVARIANT_SEED=7 pytest -k bots_invariants``.
EXAMPLES = int(os.environ.get("BOT_INVARIANT_EXAMPLES", "25"))
SEED = int(os.environ.get("BOT_INVARIANT_SEED", "1"))


@seed(SEED)
@settings(
    max_examples=EXAMPLES,
    deadline=None,
    database=None,
    suppress_health_check=list(HealthCheck),
    phases=(Phase.explicit, Phase.generate, Phase.shrink),
)
@given(scenario=scenarios())
@example(scenario=Scenario())
# Prices that moved while a bar was waited for: the account is worth what it was at the closes of the bar.
@example(
    scenario=Scenario(
        days=1,
        symbols=("BTC-USD", "ETH-USD"),
        held={"BTC-USD": 49},
        series={"BTC-USD": Series(moves=(4,)), "ETH-USD": Series(moves=(0,), delays=(200,))},
    )
)
# So is a holding that the strategy does not read.
@example(
    scenario=Scenario(
        days=1,
        symbols=("BTC-USD", "AAA", "BBB"),
        held={"BTC-USD": 49},
        series={"BTC-USD": Series(moves=(4,)), "AAA": Series(delays=(200,))},
        events=(Event(0, 15 * 60 + 30, "edit"),),
    )
)
# Such a holding splits, and its bars show it before the account does.
@example(
    scenario=Scenario(
        days=1,
        symbols=("AAA", "BTC-USD", "ETH-USD"),
        held={"AAA": 30},
        series={"BTC-USD": Series(delays=(350,))},
        split=Split(day=1, known=-4000),
        events=(Event(0, 15 * 60 + 30, "edit"),),
    )
)
# The dividend of the next session is in the cash already, and still in the close.
@example(scenario=Scenario(days=1, held={"AAA": 30}, dividend=("AAA", 1, 5)))
# Also on a Saturday, a day after that close.
@example(
    scenario=Scenario(
        symbols=("AAA", "BTC-USD"),
        start=3,
        series={"AAA": Series(last=-40, quoted=True), "BTC-USD": Series(moves=(-3, 4))},
        held={"AAA": 30, "BTC-USD": 24},
        dividend=("AAA", 1, 5),
        events=(Event(1, 15 * 60 + 30, "trade", 10, "BTC-USD"),),
    )
)
# Started after the bar was complete, then a restart of the server.
@example(
    scenario=Scenario(
        days=1,
        symbols=("AAA",),
        events=(Event(0, 15 * 60 + 30, "pause"), Event(0, 21 * 60 + 10, "start"), Event(0, 23 * 60, "restart")),
    )
)
# Off from the first attempt until long after the last one.
@example(
    scenario=Scenario(
        days=1,
        symbols=("AAA",),
        series={"AAA": Series(delays=(420, 0))},
        events=(Event(0, 21 * 60 + 10, "off"), Event(1, 12 * 60, "on")),
    )
)
# The last value of a reference that has stopped trading is carried on, however long ago that was.
@example(
    scenario=Scenario(
        rule="sma_crossover",
        symbols=("AAA",),
        reference="CCC",
        start=3,
        days=1,
        series={"AAA": Series(moves=(4, 0, -2, 4, -4)), "CCC": Series(moves=(4,), last=-20)},
    )
)
# So is the time limit of a holding that has stopped trading: its exit waits for the day on which it trades again.
@example(
    scenario=Scenario(
        rule="sma_crossover",
        days=1,
        series={"AAA": Series(moves=(3, -1), last=-17), "BBB": Series(moves=(-3,))},
        held={"AAA": 10},
    )
)
# Money that leaves is no loss, and the account after a reset is another one: neither stops a rule that buys later.
@example(scenario=replace(LATER, events=(Event(2, 12 * 60, "withdraw"),)))
@example(scenario=replace(LATER, events=(Event(2, 12 * 60, "reset"),)))
# Nor does the account after a reset wait for the next turn of a rebalance made before it.
@example(scenario=Scenario(start=1, days=1, patience=18, events=(Event(0, 15 * 60 + 30, "reset"),)))
# Shares of before a split and bars of after it, in the night of its ex-date.
@example(
    scenario=Scenario(
        days=1,
        held={"AAA": 30},
        split=Split(day=1, known=-4000),
        events=(Event(1, MIDNIGHT_NY + 30, "run"),),
    )
)
# A symbol whose bars ended a week ago, or are not there at all, while there is a price; and while nobody answers.
@example(scenario=Scenario(days=1, series={"BBB": Series(last=-9, quoted=True)}))
@example(scenario=Scenario(days=1, series={"BBB": Series(last=-40, quoted=True)}))
@example(
    scenario=Scenario(
        days=1,
        series={"BBB": Series(last=-9)},
        events=(Event(0, 21 * 60 + 10, "silence"), Event(0, 23 * 60, "run")),
    )
)
# A holding that stopped trading so long ago that no rule reads its bars: the others share the rest.
@example(scenario=Scenario(days=1, series={"BBB": Series(last=-20)}, held={"BBB": 70}))
# A run by hand before the bar has arrived leaves the bar to the scheduled one.
@example(
    scenario=Scenario(days=1, series={"AAA": Series(delays=(200, 0))}, events=(Event(0, 21 * 60 + 10, "run"),)),
)
# A limit of more bars than the averages need.
@example(
    scenario=Scenario(
        rule="sma_crossover",
        days=1,
        symbols=("AAA",),
        patience=18,
        series={"AAA": Series(moves=(0,))},
        held={"AAA": 30},
    )
)
# The same for a rebalance every so many bars.
@example(scenario=Scenario(days=1, patience=18))
# Killed after the first of two orders: the second is what it would have been.
@example(scenario=Scenario(days=1, events=(Event(0, 15 * 60 + 30, "crash", 1),)))
# A bar that a run by hand has decided on while the scheduled run waited for its next look.
@example(
    scenario=Scenario(
        days=1,
        symbols=("AAA",),
        series={"AAA": Series(delays=(9, 0))},
        events=(Event(0, 21 * 60 + 10, "run"),),
        order=("users", "cycle", "bots"),
    )
)
# A split that was reported just before a restart, and a run by hand before the next close.
@example(
    scenario=Scenario(
        days=1,
        held={"AAA": 30},
        split=Split(day=1, known=29),
        events=(Event(1, MIDNIGHT_NY + 30, "restart"), Event(1, 12 * 60, "run")),
        order=("bots", "users", "cycle"),
    )
)
# From stocks to stocks and coins on a Sunday: the bar of Saturday was complete before.
@example(
    scenario=Scenario(
        symbols=("BTC-USD", "AAA", "BBB"),
        start=3,
        events=(
            Event(0, 15 * 60 + 30, "edit"),
            Event(2, 12 * 60, "edit", 1),
            Event(2, 15 * 60 + 30, "restart"),
        ),
    )
)
# A coin without the bar of a Sunday is a coin, also on Thanksgiving.
@example(
    scenario=Scenario(
        symbols=("BBB", "BTC-USD"),
        start=2,
        series={"BBB": Series(delays=(800,)), "BTC-USD": Series(hole=-3)},
    )
)
def test_a_live_bot_decides_like_the_backtest_whatever_happens(empty_database: Path, scenario: Scenario) -> None:
    run(scenario, empty_database)


@seed(SEED)
@settings(max_examples=8 * EXAMPLES, deadline=None, database=None, suppress_health_check=list(HealthCheck))
@given(scenario=scenarios())
def test_the_backtest_decides_like_the_calculation(scenario: Scenario) -> None:
    backtested(scenario)
