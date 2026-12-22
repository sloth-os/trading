"""Market data for a backtest or an optimization, loaded in the API process.

Runs execute in worker processes that have no database and no network: everything they need is read
here through the market data facade and handed over as arrays.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Final, Protocol

from app.core.errors import ValidationFailed
from app.engine.types import InstrumentInfo
from app.marketdata.symbols import is_synthetic_symbol
from app.marketdata.types import ActionData, BarData, InstrumentRef
from app.quant import BacktestConfig, StrategyRunner, StrategySpec
from app.quant.spec import MAX_SYMBOLS
from app.sim.mapping import instrument_info
from app.sim.market_view import SYNTHETIC_BENCHMARK

__all__ = ["MAX_YEARS", "RunData", "RunMarket", "check_window", "history_start", "load_run_data"]

#: Longest backtest window.
MAX_YEARS: Final = 30
#: Calendar days per daily bar of an exchange-traded instrument, rounded up, plus slack for holidays.
_DAYS_PER_BAR: Final = 1.5
_HISTORY_SLACK_DAYS: Final = 10
SYNTHETIC_NOTE: Final = "This run used generated (synthetic) market data, not real prices."


@dataclass(frozen=True, slots=True)
class RunData:
    """Picklable inputs of ``run_backtest`` / ``run_optimization``, keyed by the symbols of the spec."""

    bars: dict[str, BarData]
    actions: tuple[ActionData, ...] = ()
    instruments: dict[str, InstrumentInfo] = field(default_factory=dict)
    benchmark: BarData | None = None
    #: Remarks about the data (missing symbols, generated data); shown with the result's warnings.
    notes: tuple[str, ...] = ()


class RunMarket(Protocol):
    """What a run needs of :class:`~app.marketdata.api.MarketData`; a generated market with a seed of its own has
    another source of prices behind it."""

    async def ready(self) -> str: ...

    async def resolve_many(self, symbols: Sequence[str]) -> dict[str, InstrumentRef]: ...

    async def bars(self, symbol: str, *, start: date | None = None, end: date | None = None) -> BarData: ...

    async def actions(
        self, symbol: str, *, start: date | None = None, end: date | None = None, kinds: Sequence[str] = ...
    ) -> list[ActionData]: ...


def check_window(config: BacktestConfig, today: date) -> None:
    """Reject windows in the future or longer than :data:`MAX_YEARS`."""
    if config.start >= today:
        raise ValidationFailed("The backtest must start in the past.", code="invalid_window")
    end = min(config.end, today) if config.end is not None else today
    if (end - config.start).days > MAX_YEARS * 366:
        raise ValidationFailed(
            f"A backtest covers at most {MAX_YEARS} years of daily bars.",
            code="window_too_long",
            details={"max_years": MAX_YEARS},
        )


def history_start(start: date, bars: int) -> date:
    """A date early enough before ``start`` for ``bars`` daily bars of any calendar."""
    return start - timedelta(days=int(bars * _DAYS_PER_BAR) + _HISTORY_SLACK_DAYS)


async def load_run_data(market_data: RunMarket, spec: StrategySpec, config: BacktestConfig) -> RunData:
    """Resolve the symbols of a run and load bars (with warm-up history), dividends and the benchmark.

    Raises :class:`~app.quant.SpecError` when the spec does not compile with the run's parameters and
    ``ValidationFailed`` for unknown symbols or symbols the requested data mode does not offer.
    """
    runner = StrategyRunner(spec, config.params, symbols=config.symbols)
    symbols = list(runner.data_symbols)
    if len(symbols) > MAX_SYMBOLS:
        raise ValidationFailed(f"A run uses at most {MAX_SYMBOLS} symbols.", code="too_many_symbols")
    generated = await market_data.ready() == "synthetic"
    benchmark_symbol = config.benchmark
    if config.data_mode == "synthetic" and not generated:
        real = [symbol for symbol in symbols if not is_synthetic_symbol(symbol)]
        if real:
            raise ValidationFailed(
                "The synthetic data mode only knows generated instruments (SYN-...): " + ", ".join(real),
                code="synthetic_symbols_only",
                details={"symbols": real},
            )
        if benchmark_symbol is not None and not is_synthetic_symbol(benchmark_symbol):
            benchmark_symbol = SYNTHETIC_BENCHMARK

    refs = await market_data.resolve_many(symbols)
    unknown = [symbol for symbol in symbols if symbol not in refs]
    if unknown:
        raise ValidationFailed(
            "Unknown symbols: " + ", ".join(unknown), code="unknown_symbol", details={"symbols": unknown}
        )

    notes: list[str] = []
    traded = set(runner.traded_symbols)
    first = history_start(config.start, runner.history_bars)
    bars: dict[str, BarData] = {}
    actions: list[ActionData] = []
    instruments: dict[str, InstrumentInfo] = {}
    for symbol in symbols:
        ref = refs[symbol]
        series = await market_data.bars(ref.symbol, start=first, end=config.end)
        if series.is_empty:
            notes.append(f"{symbol}: no price history is available for the requested window.")
            continue
        bars[symbol] = series if series.symbol == symbol else dataclasses.replace(series, symbol=symbol)
        if symbol not in traded:
            continue
        instruments[symbol] = dataclasses.replace(instrument_info(ref), symbol=symbol)
        dividends = await market_data.actions(ref.symbol, start=config.start, end=config.end, kinds=("dividend",))
        actions.extend(
            item if item.symbol == symbol else dataclasses.replace(item, symbol=symbol) for item in dividends
        )

    benchmark: BarData | None = None
    if benchmark_symbol is not None:
        benchmark_ref = (await market_data.resolve_many([benchmark_symbol])).get(benchmark_symbol)
        if benchmark_ref is None:
            notes.append(f"The benchmark {benchmark_symbol} is unknown; the result has no benchmark comparison.")
        else:
            series = await market_data.bars(
                benchmark_ref.symbol, start=config.start - timedelta(days=7), end=config.end
            )
            if series.is_empty:
                notes.append(f"The benchmark {benchmark_symbol} has no price history for the window.")
            else:
                benchmark = series
                if benchmark_ref.symbol not in {item.symbol for item in actions}:
                    actions.extend(
                        await market_data.actions(
                            benchmark_ref.symbol, start=config.start, end=config.end, kinds=("dividend",)
                        )
                    )
    if generated or config.data_mode == "synthetic":
        notes.append(SYNTHETIC_NOTE)
    return RunData(bars=bars, actions=tuple(actions), instruments=instruments, benchmark=benchmark, notes=tuple(notes))
