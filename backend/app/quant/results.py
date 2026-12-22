"""Result values of backtests: plain, picklable dataclasses with compact JSON-ready ``to_dict()`` forms.

Times are epoch seconds of bar keys (00:00 UTC of the session date for daily bars); money is rounded to
cents, prices to six decimals and ratios to six decimals in the JSON forms.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
from numpy.typing import NDArray

from app.quant.metrics import MIN_RATIO_TRADES, Metrics

FloatArray = NDArray[np.float64]
IntArray = NDArray[np.int64]

#: Exit reasons a trade can carry.
EXIT_REASONS = (
    "signal",
    "stop_loss",
    "take_profit",
    "trailing_stop",
    "time_stop",
    "rebalance",
    "drawdown_stop",
    "liquidation",
    "end_of_test",
)


def _rounded(values: FloatArray, digits: int) -> list[float | None]:
    """A JSON list of ``values`` (``None`` for undefined entries)."""
    return [round(float(v), digits) if np.isfinite(v) else None for v in values]


def _number(value: float | None, digits: int) -> float | None:
    return None if value is None or not np.isfinite(value) else round(float(value), digits)


@dataclass(frozen=True, slots=True)
class EquityCurve:
    """Per-bar account values over the tested window."""

    ts: IntArray
    equity: FloatArray
    cash: FloatArray
    #: Gross exposure (long plus short market value) as a fraction of equity.
    exposure: FloatArray
    #: Decline from the running peak as a non-positive fraction.
    drawdown: FloatArray
    #: Buy-and-hold total-return benchmark indexed to the starting capital (``NaN`` without data).
    benchmark: FloatArray | None = None

    def __len__(self) -> int:
        return len(self.ts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "t": [int(t) for t in self.ts],
            "equity": _rounded(self.equity, 2),
            "cash": _rounded(self.cash, 2),
            "exposure": _rounded(self.exposure, 4),
            "drawdown": _rounded(self.drawdown, 6),
            "benchmark": None if self.benchmark is None else _rounded(self.benchmark, 2),
        }


@dataclass(frozen=True, slots=True)
class Trade:
    """A closed part of a position (or, with ``open`` set, a position still held at the end, valued at
    the last close). ``pnl`` is net of the commissions of its entry and exit."""

    symbol: str
    side: str  # long | short
    entry_ts: int
    exit_ts: int
    entry_price: float
    exit_price: float
    qty: float
    pnl: float
    #: ``pnl`` as a fraction of the entry cost.
    return_pct: float
    bars_held: int
    exit_reason: str
    commission: float = 0.0
    open: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "entry_t": self.entry_ts,
            "exit_t": self.exit_ts,
            "entry_price": round(self.entry_price, 6),
            "exit_price": round(self.exit_price, 6),
            "qty": round(self.qty, 8),
            "pnl": round(self.pnl, 2),
            "return": round(self.return_pct, 6),
            "bars_held": self.bars_held,
            "exit_reason": self.exit_reason,
            "commission": round(self.commission, 2),
            "open": self.open,
        }


@dataclass(frozen=True, slots=True)
class OrderRecord:
    id: int
    ts: int
    symbol: str
    side: str
    type: str
    qty: float | None
    notional: float | None
    status: str
    filled_qty: float
    avg_fill_price: float | None
    limit_price: float | None = None
    stop_price: float | None = None
    trail_percent: float | None = None
    parent_id: int | None = None
    #: Why the strategy sent it (``entry_long``, ``exit_signal``, ``rebalance``, a bracket leg name, …).
    tag: str = ""
    #: Rejection or cancellation reason, empty for a normal outcome.
    reason: str = ""
    closed_ts: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "t": self.ts,
            "symbol": self.symbol,
            "side": self.side,
            "type": self.type,
            "status": self.status,
            "filled_qty": round(self.filled_qty, 8),
            "tag": self.tag,
        }
        optional = {
            "qty": _number(self.qty, 8),
            "notional": _number(self.notional, 2),
            "avg_fill_price": _number(self.avg_fill_price, 6),
            "limit_price": _number(self.limit_price, 6),
            "stop_price": _number(self.stop_price, 6),
            "trail_percent": _number(self.trail_percent, 6),
            "parent_id": self.parent_id,
            "reason": self.reason or None,
            "closed_t": self.closed_ts,
        }
        out.update({name: value for name, value in optional.items() if value is not None})
        return out


@dataclass(frozen=True, slots=True)
class FillRecord:
    order_id: int
    ts: int
    symbol: str
    side: str
    qty: float
    price: float
    commission: float
    realized_pnl: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "t": self.ts,
            "symbol": self.symbol,
            "side": self.side,
            "qty": round(self.qty, 8),
            "price": round(self.price, 6),
            "commission": round(self.commission, 2),
            "realized_pnl": round(self.realized_pnl, 2),
        }


@dataclass(frozen=True, slots=True)
class SymbolSummary:
    symbol: str
    trades: int = 0
    wins: int = 0
    #: Net result of the symbol: trade P&L (closed and open) plus dividends.
    pnl: float = 0.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    dividends: float = 0.0
    fees: float = 0.0
    #: ``pnl`` as a fraction of the starting capital.
    contribution: float = 0.0
    bars: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "trades": self.trades,
            "wins": self.wins,
            "win_rate": round(self.wins / self.trades, 6) if self.trades >= MIN_RATIO_TRADES else None,
            "pnl": round(self.pnl, 2),
            "realized_pnl": round(self.realized_pnl, 2),
            "unrealized_pnl": round(self.unrealized_pnl, 2),
            "dividends": round(self.dividends, 2),
            "fees": round(self.fees, 2),
            "contribution": round(self.contribution, 6),
            "bars": self.bars,
        }


@dataclass(frozen=True, slots=True)
class Marker:
    """A fill drawn on the price chart."""

    ts: int
    side: str
    price: float
    qty: float
    tag: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "t": self.ts,
            "side": self.side,
            "price": round(self.price, 6),
            "qty": round(self.qty, 8),
            "tag": self.tag,
        }


@dataclass(frozen=True, slots=True)
class SymbolSeries:
    """Chart data of one symbol: closes and plotted indicators (downsampled together) and trade markers."""

    symbol: str
    ts: IntArray
    close: FloatArray
    indicators: dict[str, FloatArray] = field(default_factory=dict)
    markers: tuple[Marker, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "t": [int(t) for t in self.ts],
            "close": _rounded(self.close, 6),
            "indicators": {name: _rounded(values, 6) for name, values in self.indicators.items()},
            "markers": [marker.to_dict() for marker in self.markers],
        }


@dataclass(frozen=True, slots=True)
class BacktestResult:
    name: str
    mode: str
    symbols: tuple[str, ...]
    params: dict[str, float]
    start: date
    end: date
    initial_capital: float
    account_kind: str
    metrics: Metrics
    equity: EquityCurve
    trades: tuple[Trade, ...]
    #: The order log, rejections included (the first ``len(orders)`` of ``orders_total``).
    orders: tuple[OrderRecord, ...]
    fills: tuple[FillRecord, ...]
    per_symbol: tuple[SymbolSummary, ...]
    monthly_returns: list[dict[str, Any]]
    series: dict[str, SymbolSeries]
    warnings: tuple[str, ...]
    orders_total: int = 0
    fills_total: int = 0
    #: The strategy state after the last decision (drawdown halt, last rebalance).
    final_state: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        """The identifying header and the metrics, without the bulky parts."""
        return {
            "name": self.name,
            "mode": self.mode,
            "symbols": list(self.symbols),
            "params": dict(self.params),
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "initial_capital": round(self.initial_capital, 2),
            "account_kind": self.account_kind,
            "metrics": self.metrics.to_dict(),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.summary(),
            "equity": self.equity.to_dict(),
            "trades": [trade.to_dict() for trade in self.trades],
            "orders": [order.to_dict() for order in self.orders],
            "orders_total": self.orders_total,
            "fills": [fill.to_dict() for fill in self.fills],
            "fills_total": self.fills_total,
            "per_symbol": [row.to_dict() for row in self.per_symbol],
            "monthly_returns": self.monthly_returns,
            "series": {symbol: series.to_dict() for symbol, series in self.series.items()},
            "warnings": list(self.warnings),
            "final_state": dict(self.final_state),
        }
