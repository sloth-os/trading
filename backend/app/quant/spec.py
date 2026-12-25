"""The strategy specification: a declarative, validated JSON document (schema version 1).

This module is the contract between the strategy editor, the AI strategy builder, the backtester and the
bots. It only checks *shape*; expressions are parsed and type-checked by ``app.quant.validate``.
See ``docs/design/04-quant.md``.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationInfo, field_validator, model_validator
from pydantic_core import PydanticKnownError

SYMBOL_PATTERN = r"^[A-Z0-9^][A-Z0-9.\-=^]{0,31}$"
NAME_PATTERN = r"^[a-z_][a-z0-9_]{0,39}$"

Symbol = Annotated[str, StringConstraints(pattern=SYMBOL_PATTERN)]
Expr = Annotated[str, StringConstraints(min_length=1, max_length=500, strip_whitespace=True)]
Fraction = Annotated[float, Field(gt=0, lt=1)]

MAX_SYMBOLS = 50
MAX_PARAMS = 20
MAX_INDICATORS = 40

_NAME_RE = re.compile(NAME_PATTERN)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ParamSpec(_Model):
    """A named numeric constant, optionally with a search range for the optimizer."""

    value: float
    type: Literal["int", "float"] = "float"
    min: float | None = None
    max: float | None = None
    step: float | None = Field(default=None, gt=0)
    description: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def _check(self) -> ParamSpec:
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min must not exceed max")
        if self.min is not None and self.value < self.min:
            raise ValueError("value is below min")
        if self.max is not None and self.value > self.max:
            raise ValueError("value is above max")
        if self.type == "int":
            for name in ("value", "min", "max", "step"):
                number = getattr(self, name)
                if number is not None and float(number) != int(number):
                    raise ValueError(f"{name} must be a whole number for an int parameter")
        return self


class IndicatorDef(_Model):
    """An indicator evaluated on one fixed symbol (market filters, inter-market signals)."""

    expr: Expr
    symbol: Symbol | None = None


Indicator = Expr | IndicatorDef


class SignalRules(_Model):
    long_entry: Expr | None = None
    long_exit: Expr | None = None
    short_entry: Expr | None = None
    short_exit: Expr | None = None
    #: Orders simultaneous entry candidates (highest first).
    rank_by: Expr | None = None


class Sizing(_Model):
    #: ``percent_equity``: ``value`` = fraction of equity per position;
    #: ``fixed_notional``: ``value`` = money per position; ``fixed_qty``: ``value`` = shares;
    #: ``risk_based``: ``risk_pct`` of equity divided by the stop distance.
    method: Literal["percent_equity", "fixed_notional", "fixed_qty", "risk_based"] = "percent_equity"
    value: float = Field(default=0.1, gt=0)
    risk_pct: Fraction | None = None
    max_positions: int = Field(default=5, ge=1, le=MAX_SYMBOLS)
    max_position_pct: float | None = Field(default=None, gt=0, le=1)

    @field_validator("value")
    @classmethod
    def _share(cls, value: float, info: ValidationInfo) -> float:
        if info.data.get("method") == "percent_equity" and value > 1:
            raise PydanticKnownError("less_than_equal", {"le": 1.0})
        return value

    @model_validator(mode="after")
    def _check(self) -> Sizing:
        if self.method == "risk_based" and self.risk_pct is None:
            raise ValueError("risk_based sizing needs risk_pct")
        return self


class Risk(_Model):
    stop_loss_pct: Fraction | None = None
    take_profit_pct: float | None = Field(default=None, gt=0, le=10)
    trailing_stop_pct: Fraction | None = None
    #: Stop distance as a multiple of ATR(atr_period) at entry (alternative to ``stop_loss_pct``).
    atr_stop_multiple: float | None = Field(default=None, gt=0, le=20)
    atr_period: int = Field(default=14, ge=2, le=200)
    max_holding_bars: int | None = Field(default=None, ge=1, le=5000)
    #: Flatten and halt the strategy when its equity falls this far below its peak.
    max_drawdown_stop_pct: Fraction | None = None

    @model_validator(mode="after")
    def _check(self) -> Risk:
        if self.stop_loss_pct is not None and self.atr_stop_multiple is not None:
            raise ValueError("use either stop_loss_pct or atr_stop_multiple, not both")
        if self.trailing_stop_pct is not None and (
            self.stop_loss_pct is not None or self.atr_stop_multiple is not None
        ):
            raise ValueError("a trailing stop replaces the fixed stop; configure only one of them")
        return self

    @property
    def has_stop(self) -> bool:
        return any(v is not None for v in (self.stop_loss_pct, self.atr_stop_multiple, self.trailing_stop_pct))


class Rebalance(_Model):
    schedule: Literal["daily", "weekly", "monthly", "quarterly", "every_n_bars"] = "monthly"
    every_n_bars: int | None = Field(default=None, ge=1, le=1000)
    filter: Expr | None = None
    rank_by: Expr | None = None
    rank_order: Literal["desc", "asc"] = "desc"
    top_n: int | None = Field(default=None, ge=1, le=MAX_SYMBOLS)
    weighting: Literal["equal", "inverse_volatility", "score", "fixed"] = "equal"
    weights: dict[Symbol, float] | None = None
    vol_window: int = Field(default=60, ge=5, le=500)
    max_weight: float = Field(default=1.0, gt=0, le=1)
    cash_buffer: float = Field(default=0.02, ge=0, lt=1)
    drift_threshold: float = Field(default=0.0, ge=0, lt=1)
    #: Receives any weight left unallocated (for example a bond ETF in a risk-off regime).
    fallback_symbol: Symbol | None = None

    @model_validator(mode="after")
    def _check(self) -> Rebalance:
        if self.schedule == "every_n_bars" and self.every_n_bars is None:
            raise ValueError("every_n_bars is required for this schedule")
        if self.weighting == "fixed":
            if not self.weights:
                raise ValueError("fixed weighting needs a weights map")
            if any(w < 0 for w in self.weights.values()):
                raise ValueError("weights must not be negative")
            if (total := sum(self.weights.values())) > 1.0 + 1e-9:
                raise ValueError(f"weights must sum to at most 100% (they sum to {100 * total:g}%)")
        elif self.weighting == "score" and self.rank_by is None:
            raise ValueError("score weighting needs rank_by")
        if self.top_n is not None and self.rank_by is None and self.weighting != "fixed":
            raise ValueError("top_n needs rank_by")
        return self


class StrategySpec(_Model):
    schema_version: Literal[1] = 1
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    mode: Literal["signals", "rebalance"] = "signals"
    timeframe: Literal["1d"] = "1d"
    universe: list[Symbol] = Field(min_length=1, max_length=MAX_SYMBOLS)
    params: dict[str, ParamSpec] = Field(default_factory=dict)
    indicators: dict[str, Indicator] = Field(default_factory=dict)
    signals: SignalRules | None = None
    sizing: Sizing = Field(default_factory=Sizing)
    risk: Risk = Field(default_factory=Risk)
    rebalance: Rebalance | None = None
    plots: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("universe")
    @classmethod
    def _unique_symbols(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("universe contains duplicate symbols")
        return value

    @model_validator(mode="after")
    def _check(self) -> StrategySpec:
        if len(self.params) > MAX_PARAMS:
            raise ValueError(f"at most {MAX_PARAMS} parameters")
        if len(self.indicators) > MAX_INDICATORS:
            raise ValueError(f"at most {MAX_INDICATORS} indicators")
        for name in list(self.params) + list(self.indicators):
            if not _NAME_RE.match(name):
                raise ValueError(f"invalid name {name!r}: use lower-case letters, digits and underscores")
        clash = set(self.params) & set(self.indicators)
        if clash:
            raise ValueError(f"names used for both a parameter and an indicator: {sorted(clash)}")
        if self.mode == "signals":
            if self.signals is None or (self.signals.long_entry is None and self.signals.short_entry is None):
                raise ValueError("signals mode needs signals.long_entry or signals.short_entry")
            if self.sizing.method == "risk_based" and not (
                self.risk.stop_loss_pct is not None or self.risk.atr_stop_multiple is not None
            ):
                raise ValueError("risk_based sizing needs stop_loss_pct or atr_stop_multiple")
        else:
            if self.rebalance is None:
                raise ValueError("rebalance mode needs a rebalance block")
        unknown = [p for p in self.plots if p not in self.indicators]
        if unknown:
            raise ValueError(f"plots reference unknown indicators: {unknown}")
        return self

    def param_values(self, overrides: dict[str, float] | None = None) -> dict[str, float]:
        """Parameter values with ``overrides`` applied (unknown override names are an error)."""
        values = {name: (int(p.value) if p.type == "int" else float(p.value)) for name, p in self.params.items()}
        for name, number in (overrides or {}).items():
            if name not in self.params:
                raise ValueError(f"unknown parameter: {name}")
            values[name] = int(number) if self.params[name].type == "int" else float(number)
        return values

    def data_symbols(self) -> list[str]:
        """Every symbol whose bars are needed: the universe plus indicator and fallback symbols."""
        out = list(self.universe)
        for indicator in self.indicators.values():
            if isinstance(indicator, IndicatorDef) and indicator.symbol and indicator.symbol not in out:
                out.append(indicator.symbol)
        if self.rebalance is not None and self.rebalance.fallback_symbol and self.rebalance.fallback_symbol not in out:
            out.append(self.rebalance.fallback_symbol)
        return out


# --------------------------------------------------------------------------------------------------
# Run configuration
# --------------------------------------------------------------------------------------------------


class BacktestConfig(_Model):
    #: Overrides ``spec.universe`` when given.
    symbols: list[Symbol] | None = Field(default=None, min_length=1, max_length=MAX_SYMBOLS)
    start: date
    #: ``None`` = up to the latest available bar.
    end: date | None = None
    initial_capital: Decimal = Field(default=Decimal("100000"), gt=0, le=Decimal("1000000000"))
    account_kind: Literal["cash", "margin"] = "cash"
    benchmark: Symbol | None = "SPY"
    params: dict[str, float] = Field(default_factory=dict)
    #: Account trading rules (``AccountSettings`` fields: commission, slippage_bps, allow_short, …).
    settings: dict[str, Any] = Field(default_factory=dict)
    data_mode: Literal["market", "synthetic"] = "market"
    risk_free_rate: float = Field(default=0.0, ge=-0.05, le=0.25)

    @model_validator(mode="after")
    def _check(self) -> BacktestConfig:
        if self.end is not None and self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class ParamRange(_Model):
    min: float
    max: float
    step: float = Field(gt=0)

    @model_validator(mode="after")
    def _check(self) -> ParamRange:
        if self.min > self.max:
            raise ValueError("min must not exceed max")
        return self


class WalkForward(_Model):
    #: Sessions of a training part and of the test part after it.
    train_bars: int = Field(ge=60, le=5000)
    test_bars: int = Field(ge=20, le=2500)
    #: Anchored: the training window always starts at the beginning; otherwise it rolls.
    anchored: bool = False


class OptimizationConfig(_Model):
    backtest: BacktestConfig
    method: Literal["grid", "random"] = "grid"
    max_trials: int = Field(default=200, ge=1, le=1000)
    objective: Literal["sharpe", "sortino", "cagr", "calmar", "total_return", "profit_factor"] = "sharpe"
    min_trades: int = Field(default=10, ge=0, le=10000)
    #: Search ranges per parameter; defaults to the ranges declared in the spec.
    params: dict[str, ParamRange] | None = None
    #: Share of the window held out for out-of-sample evaluation (0 = none); no effect with ``walk_forward``.
    oos_fraction: float = Field(default=0.3, ge=0, le=0.5)
    #: Search again in every window of a walk-forward analysis instead of once.
    walk_forward: WalkForward | None = None
    seed: int = 0
