"""The market of an agent trial: its sessions, its prices, and what the same money would have become without the agent.

The alternatives begin with the same cash at the same moment as the agent: decided at the close of the session
before the first one, filled at the next open, with the trading rules of the agent's account. They run through the
backtest engine; the benchmark is the one the simulator compares every account with.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Final

import numpy as np

from app.ai.trial_figures import curve_figures
from app.core.clock import day_start
from app.core.errors import AppError
from app.db.models.sim import World
from app.jobs.procpool import ProcessCrashed, ProcessTimeout, RemoteError
from app.marketdata.api import MarketData, TradingCalendar
from app.marketdata.private import PriceSource, PrivateMarket
from app.marketdata.types import CALENDAR_24X7, ActionData, BarData, InstrumentRef, date_to_epoch
from app.quant import BacktestConfig, SpecError
from app.quant.compiler import require_spec
from app.sim.market_view import WorldMarket
from app.sim.snapshots import levels_on
from app.sim.worlds import build_view
from app.workbench.backtests import describe_remote_error
from app.workbench.common import spec_error
from app.workbench.data import RunData, load_run_data

__all__ = ["Alternative", "MarketWindow", "RunBacktest", "alternatives", "equal_parts_spec", "price_source_of"]

log = logging.getLogger(__name__)

#: Far more bars than a trial has: the position is opened once and held.
_ONCE: Final = 1000

#: Runs ``(spec, config, data)`` in a worker process and returns the JSON result of the backtest.
RunBacktest = Callable[[Mapping[str, Any], BacktestConfig, RunData], Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class MarketWindow:
    """The sessions of a trial. ``seed`` is the secret seed of a generated market, ``None`` for history."""

    calendar: str
    #: The session whose close is the present when a repetition begins.
    start: date
    end: date
    seed: str | None = field(repr=False)

    def days(self, calendar: TradingCalendar) -> list[date]:
        """The starting day and every session."""
        return calendar.sessions_between(self.start, self.end)

    @property
    def periods_per_year(self) -> int:
        return 365 if self.calendar == CALENDAR_24X7 else 252

    def world(self, *, cursor: date, name: str = "") -> World:
        """A replay world on this market that nobody owns, standing at the close of ``cursor``."""
        return World(
            kind="replay",
            name=name,
            owner_user_id=None,
            data_mode="market" if self.seed is None else "synthetic",
            calendar=self.calendar,
            timeframe="1d",
            start_ts=day_start(self.start),
            end_ts=day_start(self.end),
            cursor_ts=day_start(cursor),
            status="paused",
            phase="idle",
            speed=1.0,
            market_seed=self.seed,
            settings={},
        )


@dataclass(frozen=True, slots=True)
class Alternative:
    """What the money of a trial would have become in another way. Without a curve, ``note`` says why."""

    key: str  # benchmark | equal_parts | strategy
    label: str
    symbols: list[str]
    curve: list[float] | None = None
    total_return: float | None = None
    max_drawdown: float | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "symbols": self.symbols,
            "curve": self.curve,
            "total_return": self.total_return,
            "max_drawdown": self.max_drawdown,
            "note": self.note,
        }


def price_source_of(market_data: MarketData, seed: str | None) -> PriceSource:
    return market_data if seed is None else PrivateMarket(market_data, seed)


class _TrialData:
    """Market data for a backtest over the market of a trial, a generated one with a secret seed included."""

    def __init__(self, market_data: MarketData, seed: str | None) -> None:
        self._reference = market_data
        self._prices = price_source_of(market_data, seed)

    async def ready(self) -> str:
        return await self._reference.ready()

    async def resolve_many(self, symbols: Sequence[str]) -> dict[str, InstrumentRef]:
        return await self._reference.resolve_many(symbols)

    async def bars(self, symbol: str, *, start: date | None = None, end: date | None = None) -> BarData:
        return await self._prices.bars(symbol, start=start, end=end)

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]:
        return await self._prices.actions(symbol, start=start, end=end, kinds=kinds)


def equal_parts_spec(symbols: Sequence[str]) -> dict[str, Any]:
    """Buy every symbol for the same amount once and hold."""
    return {
        "name": "Equal parts",
        "mode": "rebalance",
        "universe": list(symbols),
        "rebalance": {
            "schedule": "every_n_bars",
            "every_n_bars": _ONCE,
            "weighting": "equal",
            "cash_buffer": 0.0,
        },
    }


def _on_days(result: Mapping[str, Any], days: Sequence[date], cash: float) -> list[float]:
    """The equity of a backtest at the close of each day, as a multiple of the starting cash."""
    equity = result["equity"]
    stamps = np.asarray(equity["t"], dtype=np.int64)
    values = [cash, *(float(value) for value in equity["equity"])]  # before the first bar nothing was invested
    index = np.searchsorted(stamps, [date_to_epoch(day) for day in days], side="right")
    return [round(values[int(position)] / cash, 6) for position in index]


async def alternatives(
    market_data: MarketData,
    window: MarketWindow,
    *,
    symbols: Sequence[str],
    strategy: Mapping[str, Any] | None,
    cash: Decimal,
    account_kind: str,
    account_settings: Mapping[str, Any],
    benchmark_symbol: str,
    run: RunBacktest,
) -> list[Alternative]:
    """The benchmark, the agent's symbols in equal parts and, when there is one, the comparison strategy.

    One that cannot be computed says why; the agent can be repeated without it.
    """
    calendar = market_data.calendar(window.calendar)
    days = window.days(calendar)

    def entry(key: str, label: str, names: Sequence[str], curve: list[float]) -> Alternative:
        total, decline = curve_figures(curve, window.periods_per_year)
        return Alternative(key, label, list(names), curve, total, decline)

    async def benchmark() -> Alternative:
        world = window.world(cursor=window.end)
        world.id = 0
        market = WorldMarket(
            market_data, build_view(world, market_data, day_start(window.end)), benchmark_symbol=benchmark_symbol
        )
        name = market.benchmark_symbol
        try:
            levels = levels_on(await market.benchmark_total_return(window.start, window.end), days)
        except AppError as exc:
            return Alternative("benchmark", name, [name], note=exc.message)
        if levels is None:
            return Alternative("benchmark", name, [name], note=f"{name} has no prices for these days.")
        return entry("benchmark", name, [name], [round(float(level / levels[0]), 6) for level in levels])

    async def backtest(key: str, label: str, spec: Mapping[str, Any], names: Sequence[str] | None) -> Alternative:
        config = BacktestConfig.model_validate(
            {
                "symbols": None if names is None else list(names),
                "start": window.start,
                "end": window.end,
                "initial_capital": cash,
                "account_kind": account_kind,
                "benchmark": None,
                "settings": dict(account_settings),
                "data_mode": "market" if window.seed is None else "synthetic",
            }
        )
        used = list(names or spec["universe"])
        try:
            data = await load_run_data(_TrialData(market_data, window.seed), require_spec(spec), config)
            result = await run(spec, config, data)
        except SpecError as exc:
            return Alternative(key, label, used, note=spec_error(exc).message)
        except AppError as exc:
            return Alternative(key, label, used, note=exc.message)
        except RemoteError as exc:
            return Alternative(key, label, used, note=describe_remote_error(exc))
        except (ProcessTimeout, ProcessCrashed):
            log.exception("the alternative %s of a trial could not be computed", key)
            return Alternative(key, label, used, note="The calculation did not finish.")
        return entry(key, label, used, _on_days(result, days, float(cash)))

    out = [await benchmark()]
    if symbols:
        out.append(await backtest("equal_parts", "Equal parts", equal_parts_spec(symbols), None))
    else:
        note = "The agent may trade every symbol and names none, so there is nothing to divide the money between."
        out.append(Alternative("equal_parts", "Equal parts", [], note=note))
    if strategy is not None:
        out.append(await backtest("strategy", str(strategy["name"]), strategy["spec"], strategy.get("symbols") or None))
    return out
