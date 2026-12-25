"""Turns a strategy spec into checked expression trees.

``compile_strategy`` parses every expression of a spec, orders the indicators by their dependencies,
type-checks everything for one set of parameter values and reports problems as :class:`Issue` values with
JSON paths instead of raising. The validator shows the issues; the runner refuses to start when there is
an error.
"""

from __future__ import annotations

import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, Union, get_args, get_origin

from pydantic import BaseModel, ValidationError

from app.quant.expr import (
    RESERVED_NAMES,
    ExprError,
    ExprInfo,
    ExprType,
    Name,
    Node,
    TypeEnv,
    analyze,
    parse_expression,
    walk,
)
from app.quant.spec import IndicatorDef, StrategySpec

#: Most bars loaded beyond the warm-up so that recursive averages settle (ten years of daily bars).
MAX_SETTLING_BARS: Final = 2520

IssueLevel = Literal["error", "warning"]

#: Rules that must be conditions, and the rule that must be a number or a numeric series.
CONDITION_RULES = ("long_entry", "long_exit", "short_entry", "short_exit", "filter")
RANK_RULE = "rank_by"


@dataclass(frozen=True, slots=True)
class Issue:
    """One finding of the validator. ``path`` is a JSON path into the spec (``$.signals.long_entry``)."""

    level: IssueLevel
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"level": self.level, "path": self.path, "message": self.message}


class SpecError(ValueError):
    """A strategy spec cannot be used; ``issues`` says why (at least one has level ``error``)."""

    def __init__(self, issues: Sequence[Issue]) -> None:
        self.issues: tuple[Issue, ...] = tuple(issues)
        errors = [issue for issue in self.issues if issue.level == "error"] or list(self.issues)
        summary = "; ".join(f"{issue.path}: {issue.message}" for issue in errors[:5])
        if len(errors) > 5:
            summary += f"; and {len(errors) - 5} more"
        super().__init__(f"invalid strategy spec: {summary}" if summary else "invalid strategy spec")

    def __reduce__(self) -> tuple[type[SpecError], tuple[tuple[Issue, ...]]]:
        return (SpecError, (self.issues,))


@dataclass(frozen=True, slots=True)
class CompiledIndicator:
    name: str
    node: Node
    #: Fixed symbol the indicator is evaluated on, or ``None`` for "each traded symbol".
    symbol: str | None
    info: ExprInfo
    #: Names of other indicators this one uses directly.
    depends_on: frozenset[str]
    path: str


@dataclass(frozen=True, slots=True)
class CompiledRule:
    key: str
    node: Node
    info: ExprInfo
    path: str


@dataclass(frozen=True, slots=True)
class Compiled:
    """The checked expressions of one spec for one set of parameter values."""

    spec: StrategySpec
    params: dict[str, float]
    #: Usable indicators in dependency order (an indicator comes after everything it refers to).
    indicators: tuple[CompiledIndicator, ...]
    #: The rules of the spec's mode by key: ``long_entry`` … ``short_exit``, ``rank_by``, ``filter``.
    rules: dict[str, CompiledRule]
    #: ATR used for volatility stops and risk-based sizing (``None`` when the spec has no ATR stop).
    atr: Node | None
    #: Daily-return volatility used by inverse-volatility weighting.
    volatility: Node | None
    #: Bars needed before every expression can be defined (on the symbol's own bars).
    warmup_bars: int
    #: Bars after which no value depends on where the loaded history starts (at least ``warmup_bars``, at most
    #: ``warmup_bars`` + :data:`MAX_SETTLING_BARS`).
    history_bars: int
    issues: tuple[Issue, ...]

    @property
    def ok(self) -> bool:
        return not any(issue.level == "error" for issue in self.issues)

    def type_env(self) -> TypeEnv:
        """Parameters plus every usable indicator (types and warm-ups on the indicator's own bars)."""
        return TypeEnv(self.params, {indicator.name: indicator.info for indicator in self.indicators})


# --------------------------------------------------------------------------------------------------
# Schema
# --------------------------------------------------------------------------------------------------

#: Where a spec-wide rule violation belongs, by a fragment of its message.
_ROOT_PATHS = (
    ("signals mode needs", "$.signals"),
    ("rebalance mode needs", "$.rebalance"),
    ("risk_based sizing needs", "$.risk"),
    ("plots reference", "$.plots"),
    ("parameters", "$.params"),
    ("indicators", "$.indicators"),
    ("names used for both", "$.indicators"),
)
_UNION_BRANCHES = frozenset({"constrained-str", "str", "IndicatorDef"})
_LIMITS = frozenset({"greater_than", "greater_than_equal", "less_than", "less_than_equal"})


def load_spec(raw: StrategySpec | Mapping[str, Any]) -> tuple[StrategySpec | None, list[Issue]]:
    """Validate the shape of a spec document. Returns the spec, or ``None`` with the schema errors."""
    if isinstance(raw, StrategySpec):
        return raw, []
    if not isinstance(raw, Mapping):
        return None, [Issue("error", "$", "a strategy spec must be a JSON object")]
    try:
        return StrategySpec.model_validate(dict(raw)), []
    except ValidationError as exc:
        return None, _schema_issues(exc, raw)


def require_spec(raw: StrategySpec | Mapping[str, Any]) -> StrategySpec:
    """The validated spec, or :class:`SpecError` with the schema errors."""
    spec, issues = load_spec(raw)
    if spec is None:
        raise SpecError(issues)
    return spec


def _schema_issues(exc: ValidationError, raw: Mapping[str, Any]) -> list[Issue]:
    issues: list[Issue] = []
    seen: set[tuple[str, str]] = set()
    indicators = raw.get("indicators")
    for error in exc.errors():
        loc = tuple(error["loc"])
        kind = str(error["type"])
        message = str(error["msg"]).removeprefix("Value error, ")
        if len(loc) >= 3 and loc[0] == "indicators" and loc[2] in _UNION_BRANCHES:
            # An indicator is a string or an object; report only the branch that matches the input.
            given = indicators.get(loc[1]) if isinstance(indicators, Mapping) else None
            branch = "IndicatorDef" if isinstance(given, Mapping) else "constrained-str"
            if not isinstance(given, str | Mapping):
                loc, kind = loc[:2], "indicator_shape"
                message = 'an indicator is an expression string or an object {"expr": "...", "symbol": "..."}'
            elif loc[2] != branch:
                continue
            else:
                loc = loc[:2] + loc[3:]
        path = "$" + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in loc)
        if kind == "extra_forbidden":
            allowed = _allowed_fields(loc[:-1])
            message = f"unknown field {str(loc[-1])!r}" + (f"; allowed fields: {', '.join(allowed)}" if allowed else "")
        elif kind == "missing":
            message = "this required field is missing"
        elif kind == "too_short" and loc in (("universe",), ("symbols",)):
            message = "choose at least one symbol"
        elif kind == "string_pattern_mismatch" and loc and loc[0] in ("universe", "symbols"):
            message = "not a valid symbol: use upper-case letters, digits and . - = ^ (for example AAPL or BRK.B)"
        elif kind not in ("value_error", "indicator_shape"):
            given = error.get("input")
            if kind in _LIMITS and isinstance(given, int | float) and _is_fraction(loc, raw):
                # In percent, as the form shows it. It also tells who wrote 8 for 8% how the number is read: as 800%.
                limit = next(iter(error["ctx"].values()))
                message = f"{message.removesuffix(f'{limit:g}')}{100 * limit:g}% (got {100 * given:g}%)"
            elif isinstance(given, str | int | float | bool) and len(repr(given)) <= 40:
                message = f"{message} (got {given!r})"
        if not loc:
            path = next((target for fragment, target in _ROOT_PATHS if fragment in message), "$")
            if message.startswith("invalid name"):
                name = message.split("'")[1] if "'" in message else ""
                params = raw.get("params")
                path = f"$.params.{name}" if isinstance(params, Mapping) and name in params else f"$.indicators.{name}"
        if (path, message) not in seen:
            seen.add((path, message))
            issues.append(Issue("error", path, message))
    return issues


def _is_fraction(loc: tuple[Any, ...], raw: Mapping[str, Any]) -> bool:
    """Whether the number at ``loc`` is a part of a whole, which people read and type as a percentage."""
    if loc == ("sizing", "value"):
        sizing = raw.get("sizing")
        return isinstance(sizing, Mapping) and sizing.get("method", "percent_equity") in (
            "percent_equity",
            "risk_based",
        )
    field = str(loc[-1]) if loc else ""
    return field.endswith("_pct") or field in ("max_weight", "cash_buffer", "drift_threshold")


def _allowed_fields(loc: tuple[Any, ...]) -> list[str]:
    """Field names of the spec model addressed by ``loc`` (empty when it is not a model)."""
    model: type[BaseModel] = StrategySpec
    index = 0
    while index < len(loc):
        field = model.model_fields.get(loc[index]) if isinstance(loc[index], str) else None
        if field is None:
            return []
        nested, keyed = _nested_model(field.annotation)
        if nested is None:
            return []
        model = nested
        index += 2 if keyed else 1
    return list(model.model_fields)


def _nested_model(annotation: Any) -> tuple[type[BaseModel] | None, bool]:
    """The model class inside a field annotation and whether it sits behind a mapping key."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, False
    origin = get_origin(annotation)
    if origin is dict:
        return _nested_model(get_args(annotation)[1])[0], True
    if origin is Union or origin is types.UnionType:
        for option in get_args(annotation):
            nested, keyed = _nested_model(option)
            if nested is not None:
                return nested, keyed
    return None, False


# --------------------------------------------------------------------------------------------------
# Expressions
# --------------------------------------------------------------------------------------------------


def expression_message(error: ExprError, text: str) -> str:
    """The error with the place it refers to, quoted from the expression text."""
    if error.position is None or not 0 <= error.position < len(text):
        return error.message
    return f"{error.message} (at position {error.position}, near {text[error.position : error.position + 24]!r})"


def indicator_path(name: str, definition: str | IndicatorDef) -> str:
    return f"$.indicators.{name}.expr" if isinstance(definition, IndicatorDef) else f"$.indicators.{name}"


def compile_strategy(spec: StrategySpec, params: Mapping[str, float] | None = None) -> Compiled:
    """Parse and type-check all expressions of ``spec`` with ``params`` applied over its defaults."""
    issues: list[Issue] = []
    try:
        values = {name: float(value) for name, value in spec.param_values(dict(params or {})).items()}
    except (ValueError, OverflowError) as exc:
        issues.append(Issue("error", "$.params", f"parameter overrides are not usable: {exc}"))
        values = {name: float(value) for name, value in spec.param_values().items()}

    reserved_params = {name for name in values if name in RESERVED_NAMES}
    for name in sorted(reserved_params):
        issues.append(Issue("error", f"$.params.{name}", _reserved_message("parameter", name)))
    for name, value in values.items():
        if value != value or value in (float("inf"), float("-inf")):
            issues.append(Issue("error", f"$.params.{name}.value", "the parameter value must be a finite number"))
            reserved_params.add(name)
    env = TypeEnv({name: value for name, value in values.items() if name not in reserved_params})

    # ---- indicators: parse, order by dependency, analyze --------------------------------------------
    parsed: dict[str, Node] = {}
    broken: set[str] = set()
    for name, definition in spec.indicators.items():
        path = indicator_path(name, definition)
        if name in RESERVED_NAMES:
            issues.append(Issue("error", f"$.indicators.{name}", _reserved_message("indicator", name)))
            broken.add(name)
            continue
        text = definition.expr if isinstance(definition, IndicatorDef) else definition
        try:
            parsed[name] = parse_expression(text)
        except ExprError as exc:
            issues.append(Issue("error", path, expression_message(exc, text)))
            broken.add(name)

    # Direct references to other indicators (an indicator that names itself depends on itself).
    depends: dict[str, frozenset[str]] = {
        name: frozenset(n.id for n in walk(node) if isinstance(n, Name) and n.id in spec.indicators)
        for name, node in parsed.items()
    }
    order, cyclic = _dependency_order(list(parsed), depends)
    for name in cyclic:
        cycle = " → ".join([*_cycle_through(name, depends), name])
        issues.append(
            Issue(
                "error",
                indicator_path(name, spec.indicators[name]),
                f"indicator {name!r} is part of a reference cycle ({cycle}); "
                "an indicator may only use indicators that do not depend on it",
            )
        )
        broken.add(name)

    indicators: list[CompiledIndicator] = []
    for name in order:
        definition = spec.indicators[name]
        if depends[name] & broken:
            broken.add(name)  # the cause is reported on the indicator it depends on
            continue
        text = definition.expr if isinstance(definition, IndicatorDef) else definition
        try:
            info = analyze(parsed[name], env)
        except ExprError as exc:
            issues.append(Issue("error", indicator_path(name, definition), expression_message(exc, text)))
            broken.add(name)
            continue
        if info.type is ExprType.NUMBER:
            issues.append(
                Issue(
                    "error",
                    indicator_path(name, definition),
                    f"indicator {name!r} is a constant ({info.value:g}), not a series; "
                    "declare constants under params instead",
                )
            )
            broken.add(name)
            continue
        symbol = definition.symbol if isinstance(definition, IndicatorDef) else None
        indicators.append(
            CompiledIndicator(name, parsed[name], symbol, info, depends[name], indicator_path(name, definition))
        )
        env = env.with_name(name, info)

    # ---- rules of the active mode -------------------------------------------------------------------
    rules: dict[str, CompiledRule] = {}
    for key, path, text in _rule_texts(spec):
        try:
            node = parse_expression(text)
        except ExprError as exc:
            issues.append(Issue("error", path, expression_message(exc, text)))
            continue
        used = {n.id for n in walk(node) if isinstance(n, Name)}
        if used & broken:
            continue  # depends on an indicator that already carries an error
        try:
            info = analyze(node, env)
        except ExprError as exc:
            issues.append(Issue("error", path, expression_message(exc, text)))
            continue
        problem = _rule_type_problem(key, info)
        if problem is not None:
            issues.append(Issue("error", path, problem))
            continue
        rules[key] = CompiledRule(key, node, info, path)

    # ---- built-in series ----------------------------------------------------------------------------
    atr: Node | None = None
    volatility: Node | None = None
    infos = [indicator.info for indicator in indicators] + [rule.info for rule in rules.values()]
    if spec.mode == "signals" and spec.risk.atr_stop_multiple is not None:
        atr = parse_expression(f"atr({spec.risk.atr_period})")
        infos.append(analyze(atr))
    if spec.mode == "rebalance" and spec.rebalance is not None and spec.rebalance.weighting == "inverse_volatility":
        volatility = parse_expression(f"stdev(returns(close, 1), {spec.rebalance.vol_window})")
        infos.append(analyze(volatility))
    warmup = max((info.warmup for info in infos), default=0)
    history = max((info.history for info in infos), default=0)

    return Compiled(
        spec=spec,
        params=values,
        indicators=tuple(indicators),
        rules=rules,
        atr=atr,
        volatility=volatility,
        warmup_bars=warmup,
        history_bars=min(history, warmup + MAX_SETTLING_BARS),
        issues=tuple(issues),
    )


def _reserved_message(kind: str, name: str) -> str:
    return (
        f"{name!r} is a reserved name of the expression language (a price field or a function); "
        f"rename the {kind}, for example to {name + '_value'!r}"
    )


def _rule_texts(spec: StrategySpec) -> list[tuple[str, str, str]]:
    """``(key, path, text)`` of the rules the spec's mode uses."""
    out: list[tuple[str, str, str]] = []
    if spec.mode == "signals" and spec.signals is not None:
        for key in ("long_entry", "long_exit", "short_entry", "short_exit", RANK_RULE):
            text = getattr(spec.signals, key)
            if text is not None:
                out.append((key, f"$.signals.{key}", text))
    elif spec.mode == "rebalance" and spec.rebalance is not None:
        if spec.rebalance.filter is not None:
            out.append(("filter", "$.rebalance.filter", spec.rebalance.filter))
        if spec.rebalance.rank_by is not None:
            out.append((RANK_RULE, "$.rebalance.rank_by", spec.rebalance.rank_by))
    return out


def _rule_type_problem(key: str, info: ExprInfo) -> str | None:
    if key == RANK_RULE:
        if info.type is ExprType.BOOL:
            return (
                "rank_by must be a number or a numeric series, but it is a condition (true/false); "
                "rank by a value such as roc(close, 60), or convert the condition with if(cond, 1, 0)"
            )
        return None
    if info.type is not ExprType.BOOL:
        what = "a number" if info.type is ExprType.NUMBER else "a numeric series"
        return (
            f"{key} must be a condition (true/false) evaluated on every bar, but it is {what}; "
            "turn it into a condition with a comparison such as `... > 0` or with crossover(a, b)"
        )
    return None


def _dependency_order(names: list[str], depends: Mapping[str, frozenset[str]]) -> tuple[list[str], list[str]]:
    """Topological order of ``names`` (stable: declaration order where possible) and the names that
    lie on a cycle."""
    known = set(names)
    remaining = {name: set(depends[name] & known) for name in names}
    order: list[str] = []
    progressed = True
    while remaining and progressed:
        progressed = False
        for name in names:
            if name in remaining and not remaining[name]:
                order.append(name)
                del remaining[name]
                for other in remaining.values():
                    other.discard(name)
                progressed = True
    on_cycle = [name for name in names if name in remaining and _reaches(name, name, depends, known)]
    blocked = [name for name in names if name in remaining and name not in on_cycle]
    # Indicators that merely depend on a cycle are ordered after it; the caller skips them as broken.
    return order + blocked, on_cycle


def _reaches(start: str, target: str, depends: Mapping[str, frozenset[str]], known: set[str]) -> bool:
    seen: set[str] = set()
    stack = [d for d in depends[start] if d in known]
    while stack:
        name = stack.pop()
        if name == target:
            return True
        if name in seen:
            continue
        seen.add(name)
        stack.extend(d for d in depends[name] if d in known)
    return False


def _cycle_through(name: str, depends: Mapping[str, frozenset[str]]) -> list[str]:
    """A shortest reference path from ``name`` back to itself (without the closing repetition)."""
    paths: list[list[str]] = [[name]]
    seen = {name}
    while paths:
        path = paths.pop(0)
        for nxt in sorted(depends.get(path[-1], frozenset())):
            if nxt == name:
                return path
            if nxt in depends and nxt not in seen:
                seen.add(nxt)
                paths.append([*path, nxt])
    return [name]
