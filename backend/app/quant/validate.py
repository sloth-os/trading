"""Validation of strategy specs (design ``04-quant.md`` §1.4).

``validate_spec`` never raises for a bad spec: it returns issues, each with a level, a JSON path and a
message that says what is wrong and how to repair it. Errors make a spec unusable; warnings point at
likely mistakes (no exit, a rule that never fires on sample data, parameter ranges that break the spec).
"""

from __future__ import annotations

import time
from collections.abc import Collection, Mapping
from typing import Any

import numpy as np

from app.core.text import counted
from app.marketdata.types import SECONDS_PER_DAY, BarData
from app.quant.compiler import Compiled, Issue, SpecError, compile_strategy, load_spec
from app.quant.expr import EvaluationStopped, ExprError, Name, walk
from app.quant.runner import StrategyRunner
from app.quant.spec import IndicatorDef, StrategySpec

__all__ = ["Issue", "SpecError", "has_errors", "sample_bars", "validate_spec"]

#: A warm-up longer than this many bars (about three years of daily data) earns a warning.
LONG_WARMUP_BARS = 750
_SAMPLE_MIN_BARS = 1500
_SAMPLE_MAX_BARS = 6500
#: The dry run looks at this many symbols of the universe and ends after this many seconds.
_SAMPLE_MAX_SYMBOLS = 5
SAMPLE_SECONDS = 1.0
_SAMPLE_START = 946_857_600  # Monday 2000-01-03, 00:00 UTC


def has_errors(issues: Collection[Issue]) -> bool:
    return any(issue.level == "error" for issue in issues)


def validate_spec(
    spec: StrategySpec | Mapping[str, Any], *, known_symbols: Collection[str] | None = None
) -> list[Issue]:
    """Check a strategy spec and return every issue found (an empty list means the spec is clean).

    ``known_symbols`` are the symbols the platform has data for; when given, any other symbol in the
    spec is an error.
    """
    parsed, issues = load_spec(spec)
    if parsed is None:
        return issues
    compiled = compile_strategy(parsed)
    issues.extend(compiled.issues)
    issues.extend(_symbol_issues(parsed, known_symbols))
    issues.extend(_consistency_issues(parsed))
    if compiled.ok:
        issues.extend(_usage_warnings(parsed, compiled))
        issues.extend(_range_warnings(parsed))
        if compiled.warmup_bars > LONG_WARMUP_BARS:
            years = compiled.warmup_bars / 252
            issues.append(
                Issue(
                    "warning",
                    "$.indicators",
                    f"the longest lookback needs {compiled.warmup_bars} bars (about {years:.1f} years of daily "
                    "data) before the first decision; a backtest must load that much history before its start",
                )
            )
        if not has_errors(issues):
            issues.extend(_dry_run_warnings(parsed, compiled))
    return issues


# --------------------------------------------------------------------------------------------------
# Symbols and cross-field consistency
# --------------------------------------------------------------------------------------------------


def _symbol_issues(spec: StrategySpec, known_symbols: Collection[str] | None) -> list[Issue]:
    issues: list[Issue] = []
    known = None if known_symbols is None else set(known_symbols)

    def check(symbol: str, path: str) -> None:
        if known is not None and symbol not in known:
            issues.append(
                Issue("error", path, f"unknown symbol {symbol!r}: the platform has no instrument with this symbol")
            )

    for index, symbol in enumerate(spec.universe):
        check(symbol, f"$.universe[{index}]")
    for name, definition in spec.indicators.items():
        if isinstance(definition, IndicatorDef) and definition.symbol is not None:
            check(definition.symbol, f"$.indicators.{name}.symbol")
    rebalance = spec.rebalance
    if rebalance is not None:
        if rebalance.fallback_symbol is not None:
            check(rebalance.fallback_symbol, "$.rebalance.fallback_symbol")
        for symbol in rebalance.weights or {}:
            if symbol not in spec.universe:
                issues.append(
                    Issue(
                        "error",
                        f"$.rebalance.weights.{symbol}",
                        f"{symbol!r} has a weight but is not in the universe {spec.universe}; add it to the "
                        "universe or remove the weight",
                    )
                )
    return issues


def _consistency_issues(spec: StrategySpec) -> list[Issue]:
    issues: list[Issue] = []
    risk, sizing, signals, rebalance = spec.risk, spec.sizing, spec.signals, spec.rebalance

    if spec.mode == "signals":
        if rebalance is not None:
            issues.append(Issue("warning", "$.rebalance", "the rebalance block is ignored in signals mode"))
        if signals is not None:
            for side in ("long", "short"):
                entry, exit_rule = getattr(signals, f"{side}_entry"), getattr(signals, f"{side}_exit")
                if entry is None and exit_rule is not None:
                    issues.append(
                        Issue("warning", f"$.signals.{side}_exit", f"{side}_exit has no effect without {side}_entry")
                    )
                if entry is not None and exit_rule is None and not risk.has_stop and risk.max_holding_bars is None:
                    issues.append(
                        Issue(
                            "warning",
                            f"$.signals.{side}_exit",
                            f"{side} positions have no exit rule and no protective stop, so they are held until "
                            f"the end; add {side}_exit, a stop under risk, or risk.max_holding_bars",
                        )
                    )
            if signals.short_entry is not None and risk.take_profit_pct is not None and risk.take_profit_pct >= 1:
                issues.append(
                    Issue(
                        "error",
                        "$.risk.take_profit_pct",
                        "a short position cannot gain 100% or more; with short_entry the take-profit must be "
                        "less than 100%",
                    )
                )
        if sizing.method == "percent_equity" and sizing.value * sizing.max_positions > 1.0 + 1e-9:
            issues.append(
                Issue(
                    "warning",
                    "$.sizing",
                    f"{sizing.max_positions} positions of {100 * sizing.value:g}% of equity need "
                    f"{100 * sizing.value * sizing.max_positions:g}% of equity; on a cash account later entries are "
                    "reduced or skipped. Lower value or max_positions",
                )
            )
        if (
            sizing.method == "percent_equity"
            and sizing.max_position_pct is not None
            and sizing.max_position_pct < sizing.value
        ):
            issues.append(
                Issue(
                    "warning",
                    "$.sizing.max_position_pct",
                    f"max_position_pct ({100 * sizing.max_position_pct:g}%) is below the position size "
                    f"({100 * sizing.value:g}%), so every position is cut to the cap",
                )
            )
    else:
        if signals is not None:
            issues.append(Issue("warning", "$.signals", "the signals block is ignored in rebalance mode"))
        unused = [
            name
            for name in (
                "stop_loss_pct",
                "take_profit_pct",
                "trailing_stop_pct",
                "atr_stop_multiple",
                "max_holding_bars",
            )
            if getattr(risk, name) is not None
        ]
        if unused:
            issues.append(
                Issue(
                    "warning",
                    "$.risk",
                    f"rebalance mode ignores {', '.join(unused)}; only risk.max_drawdown_stop_pct applies",
                )
            )
        if rebalance is not None:
            if rebalance.top_n is not None and rebalance.top_n > len(spec.universe):
                issues.append(
                    Issue(
                        "warning",
                        "$.rebalance.top_n",
                        f"top_n ({rebalance.top_n}) exceeds the universe ({len(spec.universe)} symbols); part of "
                        "the portfolio can never be invested",
                    )
                )
            if rebalance.weighting != "fixed" and rebalance.weights:
                issues.append(
                    Issue("warning", "$.rebalance.weights", f"weights are ignored with {rebalance.weighting} weighting")
                )
    return issues


def _usage_warnings(spec: StrategySpec, compiled: Compiled) -> list[Issue]:
    """Parameters and indicators nothing refers to, and rules that are constant."""
    issues: list[Issue] = []
    used: set[str] = set(spec.plots)
    for indicator in compiled.indicators:
        used |= {node.id for node in walk(indicator.node) if isinstance(node, Name)}
    for rule in compiled.rules.values():
        used |= {node.id for node in walk(rule.node) if isinstance(node, Name)}
        if rule.info.is_constant and rule.key != "rank_by":
            state = "always true" if rule.info.value else "never true"
            issues.append(Issue("warning", rule.path, f"this condition does not depend on market data: it is {state}"))
        elif rule.info.is_constant:
            issues.append(Issue("warning", rule.path, "rank_by is a constant, so it ranks every symbol equally"))
    for name in spec.params:
        if name not in used:
            issues.append(Issue("warning", f"$.params.{name}", f"parameter {name!r} is not used by any expression"))
    for name in spec.indicators:
        if name not in used:
            issues.append(
                Issue(
                    "warning",
                    f"$.indicators.{name}",
                    f"indicator {name!r} is not used by any rule, other indicator or plot",
                )
            )
    return issues


def _range_warnings(spec: StrategySpec) -> list[Issue]:
    """Parameter ranges whose ends make an expression invalid (the optimizer would hit them)."""
    issues: list[Issue] = []
    for name, param in spec.params.items():
        for bound in ("min", "max"):
            value = getattr(param, bound)
            if value is None or value == param.value:
                continue
            errors = [issue for issue in compile_strategy(spec, {name: value}).issues if issue.level == "error"]
            if errors:
                issues.append(
                    Issue(
                        "warning",
                        f"$.params.{name}.{bound}",
                        f"with {name} = {value:g} (its {bound}imum) the spec is invalid — {errors[0].path}: "
                        f"{errors[0].message}. Narrow the range",
                    )
                )
    return issues


# --------------------------------------------------------------------------------------------------
# Dry run on sample data
# --------------------------------------------------------------------------------------------------


def sample_bars(symbol: str, bars: int, seed: int) -> BarData:
    """Deterministic artificial daily bars (weekdays from 2000-01-03) with alternating trend regimes.

    They only serve to see whether a rule can fire at all; they resemble no real instrument.
    """
    rng = np.random.default_rng(seed)
    drift = np.empty(bars, dtype=np.float64)
    position = 0
    direction = 1.0 if seed % 2 == 0 else -1.0
    while position < bars:
        length = int(rng.integers(60, 260))
        drift[position : position + length] = direction * float(rng.uniform(0.0004, 0.0016))
        direction = -direction
        position += length
    returns = drift + rng.normal(0.0, 0.014, bars)
    close = 50.0 * np.exp(np.cumsum(returns))
    previous = np.concatenate(([50.0], close[:-1]))
    opened = previous * (1.0 + rng.normal(0.0, 0.003, bars))
    spread = np.abs(rng.normal(0.0, 0.006, bars))
    high = np.maximum(opened, close) * (1.0 + spread)
    low = np.minimum(opened, close) * (1.0 - spread)
    volume = np.round(1_000_000.0 * np.exp(rng.normal(0.0, 0.4, bars)))
    weekday = np.arange(bars, dtype=np.int64)
    ts = _SAMPLE_START + (weekday // 5 * 7 + weekday % 5) * SECONDS_PER_DAY
    return BarData(symbol=symbol, ts=ts, open=opened, high=high, low=low, close=close, volume=volume, source="sample")


def _dry_run_warnings(spec: StrategySpec, compiled: Compiled) -> list[Issue]:
    """Evaluate the rules on sample data and warn about rules that never (or always) fire."""
    try:
        tried = spec.universe[:_SAMPLE_MAX_SYMBOLS]
        runner = StrategyRunner(spec, symbols=tried)
        deadline = time.monotonic() + SAMPLE_SECONDS
        size = min(_SAMPLE_MAX_BARS, max(_SAMPLE_MIN_BARS, 2 * compiled.warmup_bars + 750))
        prepared = runner.prepare(
            {symbol: sample_bars(symbol, size, seed) for seed, symbol in enumerate(runner.data_symbols)},
            should_stop=lambda: time.monotonic() > deadline,
        )
    except EvaluationStopped:
        return [
            Issue(
                "warning",
                "$",
                "the rules take too long to evaluate to try them on sample data; backtests will be slow. Use "
                "shorter windows for cci and pct_rank, or fewer function calls",
            )
        ]
    except (SpecError, ExprError, ValueError, ArithmeticError) as exc:
        return [Issue("warning", "$", f"the rules could not be evaluated on sample data: {exc}")]
    if size <= compiled.warmup_bars + 250:
        return []  # the lookback leaves too few sample bars to judge the rules

    issues: list[Issue] = []
    hint = (
        "check for conditions that cannot hold together or for inverted settings "
        "(for example a fast average that is not shorter than the slow one)"
    )
    for key, rule in compiled.rules.items():
        if key == "rank_by":
            continue
        ready = sum(int(prepared.data[symbol].ready.sum()) for symbol in prepared.symbols)
        fired = sum(int(prepared.data[symbol].rules[key].sum()) for symbol in prepared.symbols)
        if fired == 0:
            issues.append(
                Issue(
                    "warning",
                    rule.path,
                    f"{key} was never true on {size} bars of sample data for {counted(len(prepared.symbols), 'symbol')}; {hint}",
                )
            )
        elif key.endswith("_entry") and ready and fired == ready and not rule.info.is_constant:
            issues.append(
                Issue(
                    "warning",
                    rule.path,
                    f"{key} was true on every bar of sample data, so it does not select entries; {hint}",
                )
            )
    return issues
