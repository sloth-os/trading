"""Static analysis of an expression tree: types, warm-up, references.

Types
-----
``number``  a scalar known before evaluation (literals, parameters and arithmetic over them);
``series``  one float per bar;
``bool``    one truth value per bar (a constant condition such as ``fast < slow`` is also ``bool``).

Because every number is known statically, window and period arguments can be checked here and the warm-up
of an expression — the index of the first bar at which it can be defined — is exact for a given set of
parameter values. Analysis therefore needs the parameter *values*, not just their names; run it again after
parameters change.
"""

from __future__ import annotations

import difflib
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache

from app.quant.expr import ops
from app.quant.expr.catalog import (
    CATALOG,
    MAX_WINDOW,
    PRICE_FIELD_NAMES,
    RESERVED_NAMES,
    FunctionDef,
    Param,
    ParamKind,
    Returns,
    kind_label,
)
from app.quant.expr.errors import ExprError
from app.quant.expr.functions import IMPLEMENTATIONS
from app.quant.expr.nodes import Binary, Bool, BoolOp, Call, Compare, Name, Node, Num, Unary, unparse
from app.quant.expr.parser import parse_expression, unknown_function_message


class ExprType(StrEnum):
    NUMBER = "number"
    SERIES = "series"
    BOOL = "bool"


@dataclass(frozen=True, slots=True)
class ExprInfo:
    """What is statically known about an expression."""

    type: ExprType
    #: Index of the first bar at which the expression can be defined (0 for constants).
    warmup: int = 0
    #: Every name the expression refers to: price fields, parameters, indicators.
    names: frozenset[str] = field(default_factory=frozenset)
    #: Every catalogue function the expression calls.
    functions: frozenset[str] = field(default_factory=frozenset)
    #: The value, when the expression does not depend on bar data (always set for ``number``).
    value: float | bool | None = None
    #: Bars after which the value no longer depends on where the price history starts: the warm-up plus the
    #: time recursive averages take to forget their first value.
    history: int = 0

    @property
    def is_constant(self) -> bool:
        return self.value is not None


class TypeEnv:
    """The names an expression may use besides the price fields.

    ``params`` maps parameter names to their current values. ``names`` maps previously defined indicators
    to their :class:`ExprInfo` (their type and warm-up carry over into expressions that use them).
    """

    __slots__ = ("_names", "_params")

    def __init__(
        self,
        params: Mapping[str, float] | None = None,
        names: Mapping[str, ExprInfo] | None = None,
    ) -> None:
        self._params: dict[str, float] = {}
        for name, value in (params or {}).items():
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
                raise ValueError(f"parameter {name!r} must be a finite number")
            self._check_free(name)
            self._params[name] = float(value)
        self._names: dict[str, ExprInfo] = {}
        for name, info in (names or {}).items():
            self._check_free(name)
            if name in self._params:
                raise ValueError(f"{name!r} is both a parameter and an indicator")
            self._names[name] = info

    @staticmethod
    def _check_free(name: str) -> None:
        if name in RESERVED_NAMES:
            raise ValueError(f"{name!r} is a reserved name of the expression language")

    @property
    def params(self) -> Mapping[str, float]:
        return self._params

    @property
    def names(self) -> Mapping[str, ExprInfo]:
        return self._names

    def with_name(self, name: str, info: ExprInfo) -> TypeEnv:
        """A new environment in which the indicator ``name`` is defined."""
        return TypeEnv(self._params, {**self._names, name: info})

    def known_names(self) -> list[str]:
        return [*sorted(PRICE_FIELD_NAMES), *self._params, *self._names]


@dataclass(frozen=True, slots=True)
class _Typed:
    type: ExprType
    warmup: int = 0
    value: float | bool | None = None
    history: int = 0

    @property
    def is_numeric(self) -> bool:
        return self.type is not ExprType.BOOL


_DESCRIBE: dict[ExprType, str] = {
    ExprType.NUMBER: "a number",
    ExprType.SERIES: "a series",
    ExprType.BOOL: "a condition (true/false)",
}
_STATIC_KINDS = (ParamKind.INT, ParamKind.NUMBER)
_TO_NUMBER_HINT = "; convert a condition with if(cond, 1, 0)"
_TO_BOOL_HINT = "; turn a value into a condition with a comparison such as x > 0"


def analyze(node: Node, env: TypeEnv | None = None) -> ExprInfo:
    """Type-check ``node`` against ``env`` or raise :class:`ExprError` at the offending sub-expression."""
    analyzer = _Analyzer(env or TypeEnv())
    typed = analyzer.visit(node)
    return ExprInfo(
        type=typed.type,
        warmup=typed.warmup,
        names=frozenset(analyzer.names),
        functions=frozenset(analyzer.functions),
        value=typed.value,
        history=typed.history,
    )


class _Analyzer:
    def __init__(self, env: TypeEnv) -> None:
        self._env = env
        self.names: set[str] = set()
        self.functions: set[str] = set()

    def visit(self, node: Node) -> _Typed:
        match node:
            case Num(value=value):
                return _Typed(ExprType.NUMBER, value=value)
            case Bool(value=flag):
                return _Typed(ExprType.BOOL, value=flag)
            case Name():
                return self._name(node)
            case Unary():
                return self._unary(node)
            case Binary():
                return self._binary(node)
            case Compare():
                return self._compare(node)
            case BoolOp():
                return self._bool_op(node)
            case Call():
                return self._call(node)
        raise TypeError(f"not an expression node: {node!r}")

    def _name(self, node: Name) -> _Typed:
        identifier = node.id
        self.names.add(identifier)
        if identifier in self._env.params:
            return _Typed(ExprType.NUMBER, value=self._env.params[identifier])
        info = self._env.names.get(identifier)
        if info is not None:
            return _Typed(info.type, info.warmup, info.value, info.history)
        if identifier in PRICE_FIELD_NAMES:
            return _Typed(ExprType.SERIES)
        known = self._env.known_names()
        if identifier in CATALOG:
            fn = CATALOG[identifier]
            raise ExprError(f"{identifier!r} is a function: call it as {fn.signature}", node.pos)
        if identifier in ("true", "false"):
            raise ExprError(f"unknown name {identifier!r}; booleans are written True and False", node.pos)
        close = difflib.get_close_matches(identifier, known, n=3, cutoff=0.6)
        hint = f" (did you mean {' or '.join(repr(match) for match in close)}?)" if close else ""
        raise ExprError(f"unknown name {identifier!r}{hint}; known names: {', '.join(known)}", node.pos)

    def _unary(self, node: Unary) -> _Typed:
        operand = self.visit(node.operand)
        if node.op == "not":
            if operand.type is not ExprType.BOOL:
                raise ExprError(
                    f"'not' needs a condition, but its operand is {_DESCRIBE[operand.type]}{_TO_BOOL_HINT}",
                    node.operand.pos,
                )
            negated = None if operand.value is None else not operand.value
            return _Typed(ExprType.BOOL, operand.warmup, negated, operand.history)
        if not operand.is_numeric:
            raise ExprError(
                f"unary '{node.op}' needs a number or a series, but its operand is a condition{_TO_NUMBER_HINT}",
                node.operand.pos,
            )
        if operand.value is None:
            return _Typed(ExprType.SERIES, operand.warmup, history=operand.history)
        number = float(operand.value)
        return _Typed(ExprType.NUMBER, value=_scalar(ops.negate(number)) if node.op == "-" else number)

    def _binary(self, node: Binary) -> _Typed:
        left, right = self.visit(node.left), self.visit(node.right)
        for side, operand, typed in (("left", node.left, left), ("right", node.right, right)):
            if not typed.is_numeric:
                raise ExprError(
                    f"operator '{node.op}' needs numbers or series, but its {side} operand is a condition"
                    f"{_TO_NUMBER_HINT}",
                    operand.pos,
                )
        if left.value is not None and right.value is not None:
            folded = ops.arithmetic(node.op, float(left.value), float(right.value))
            return _Typed(ExprType.NUMBER, value=_scalar(folded))
        return _Typed(ExprType.SERIES, max(left.warmup, right.warmup), history=max(left.history, right.history))

    def _compare(self, node: Compare) -> _Typed:
        operands = [self.visit(operand) for operand in node.operands]
        for operand, typed in zip(node.operands, operands, strict=True):
            if not typed.is_numeric:
                raise ExprError(
                    "comparisons need numbers or series, but this operand is a condition; combine conditions "
                    "with and / or / not",
                    operand.pos,
                )
        value: float | bool | None = None
        if all(typed.value is not None for typed in operands):
            value = all(
                ops.compare(op, float(_known(left.value)), float(_known(right.value)))
                for op, left, right in zip(node.ops, operands[:-1], operands[1:], strict=True)
            )
        return _Typed(
            ExprType.BOOL,
            max(typed.warmup for typed in operands),
            value,
            max(typed.history for typed in operands),
        )

    def _bool_op(self, node: BoolOp) -> _Typed:
        operands = [self.visit(operand) for operand in node.operands]
        for operand, typed in zip(node.operands, operands, strict=True):
            if typed.type is not ExprType.BOOL:
                raise ExprError(
                    f"'{node.op}' needs conditions, but this operand is {_DESCRIBE[typed.type]}{_TO_BOOL_HINT}",
                    operand.pos,
                )
        value: float | bool | None = None
        if all(typed.value is not None for typed in operands):
            flags = [bool(typed.value) for typed in operands]
            value = all(flags) if node.op == "and" else any(flags)
        return _Typed(
            ExprType.BOOL,
            max(typed.warmup for typed in operands),
            value,
            max(typed.history for typed in operands),
        )

    def _call(self, node: Call) -> _Typed:
        fn = CATALOG.get(node.name)
        if fn is None:
            raise ExprError(unknown_function_message(node.name), node.pos)
        self.functions.add(fn.name)
        if not fn.min_args <= len(node.args) <= fn.max_args:
            expected = str(fn.max_args) if fn.min_args == fn.max_args else f"{fn.min_args} to {fn.max_args}"
            raise ExprError(
                f"{fn.name}() takes {expected} argument{'' if expected == '1' else 's'} as in {fn.signature}, "
                f"but {len(node.args)} {'was' if len(node.args) == 1 else 'were'} given",
                node.pos,
            )
        typed_args = [self.visit(arg) for arg in node.args]
        windows: dict[str, float] = {}
        for index, (param, arg, typed) in enumerate(zip(fn.params, node.args, typed_args, strict=False), start=1):
            label = f"argument {index} ({param.name!r}) of {fn.name}()"
            if param.kind in _STATIC_KINDS:
                number = _static_number(param, arg, typed, label)
                if param.kind is ParamKind.INT:
                    windows[param.name] = number
            elif param.kind is ParamKind.BOOL:
                if typed.type is not ExprType.BOOL:
                    raise ExprError(
                        f"{label} must be a condition, but {unparse(arg)!r} is {_DESCRIBE[typed.type]}{_TO_BOOL_HINT}",
                        arg.pos,
                    )
            elif param.kind is not ParamKind.ANY and not typed.is_numeric:
                raise ExprError(
                    f"{label} must be a {kind_label(param.kind)}, but {unparse(arg)!r} is a condition{_TO_NUMBER_HINT}",
                    arg.pos,
                )

        result_type = self._result_type(fn, node, typed_args)
        constant = fn.elementwise and all(typed.value is not None for typed in typed_args)
        if constant:
            values = [_known(typed.value) for typed in typed_args]
            return _Typed(result_type, value=_scalar(IMPLEMENTATIONS[fn.name](*values)))
        if result_type is ExprType.NUMBER:
            result_type = ExprType.SERIES

        data_params = [param for param in fn.params if param.kind not in _STATIC_KINDS]
        varying = [
            typed.warmup
            for param, typed in zip(fn.params, typed_args, strict=False)
            if param.kind not in _STATIC_KINDS and typed.value is None
        ]
        if fn.warmup_of_args == "max":
            inherited = max(varying, default=0)
        else:
            # A fallback is defined as soon as one of its inputs is; a constant or omitted input always is.
            inherited = min(varying) if len(varying) == len(data_params) else 0
        own = own_warmup(fn, windows)
        settled = max((typed.history for typed in typed_args), default=0) + own + own_settling(fn, windows)
        return _Typed(result_type, inherited + own, history=settled)

    @staticmethod
    def _result_type(fn: FunctionDef, node: Call, typed_args: list[_Typed]) -> ExprType:
        if fn.returns is Returns.SERIES:
            return ExprType.SERIES
        if fn.returns is Returns.BOOL:
            return ExprType.BOOL
        if fn.returns is Returns.NUMERIC:
            return ExprType.NUMBER
        matched = [
            (arg, typed)
            for param, arg, typed in zip(fn.params, node.args, typed_args, strict=False)
            if param.kind is ParamKind.ANY
        ]
        kinds = {typed.type is ExprType.BOOL for _, typed in matched}
        if len(kinds) > 1:
            arg, typed = matched[-1]
            raise ExprError(
                f"the value arguments of {fn.name}() must be all numeric or all conditions, but "
                f"{unparse(arg)!r} is {_DESCRIBE[typed.type]} while {unparse(matched[0][0])!r} is "
                f"{_DESCRIBE[matched[0][1].type]}",
                arg.pos,
            )
        return ExprType.BOOL if kinds == {True} else ExprType.NUMBER


def _known(value: float | bool | None) -> float | bool:
    if value is None:
        raise TypeError("a constant value was expected")
    return value


def _scalar(value: object) -> float | bool:
    """A folded result as a plain ``bool`` or ``float``."""
    if isinstance(value, bool):
        return value
    item = getattr(value, "item", None)
    plain = item() if callable(item) else value
    if isinstance(plain, bool):
        return plain
    if isinstance(plain, int | float):
        return float(plain)
    raise TypeError(f"not a scalar: {value!r}")


def _static_number(param: Param, arg: Node, typed: _Typed, label: str) -> float:
    whole = param.kind is ParamKind.INT
    wanted = "a whole number" if whole else "a number"
    if typed.type is not ExprType.NUMBER or typed.value is None:
        raise ExprError(
            f"{label} must be {wanted} known before evaluation (a literal, a parameter or arithmetic over "
            f"them), but {unparse(arg)!r} is {_DESCRIBE[typed.type]}",
            arg.pos,
        )
    number = float(typed.value)
    source = "" if isinstance(arg, Num) else f" (from {unparse(arg)!r})"
    if not math.isfinite(number):
        raise ExprError(f"{label} must be {wanted}, but it is undefined{source}", arg.pos)
    if whole and number != round(number):
        raise ExprError(f"{label} must be a whole number, but it is {number:g}{source}", arg.pos)
    if param.min is not None and number < param.min:
        raise ExprError(f"{label} must be at least {param.min:g}, but it is {number:g}{source}", arg.pos)
    if whole and number > MAX_WINDOW:
        raise ExprError(f"{label} must be at most {MAX_WINDOW}, but it is {number:g}{source}", arg.pos)
    return number


@cache
def _window_rule(rule: str) -> Node:
    return parse_expression(rule)


def own_warmup(fn: FunctionDef, windows: Mapping[str, float]) -> int:
    """Evaluate the warm-up rule of ``fn`` for the given values of its ``int`` parameters."""
    return _bars(fn, fn.warmup, windows)


def own_settling(fn: FunctionDef, windows: Mapping[str, float]) -> int:
    """Evaluate the settling rule of ``fn`` for the given values of its ``int`` parameters."""
    return _bars(fn, fn.settling, windows)


def _bars(fn: FunctionDef, rule: str, windows: Mapping[str, float]) -> int:
    if rule == "0":
        return 0
    info = analyze(_window_rule(rule), TypeEnv(windows))
    if info.type is not ExprType.NUMBER or info.value is None:
        raise ValueError(f"a rule of {fn.name}() is not a number of bars: {rule!r}")
    return max(0, round(float(info.value)))
