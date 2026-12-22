"""A tree-walking interpreter over NumPy arrays.

One :class:`EvalContext` holds the data of one symbol: its price arrays, the bar timestamps, the parameter
values and the named series (indicators) computed so far. Results are cached per context by expression
structure, so a sub-expression shared by several indicators and signals is computed once.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Protocol

import numpy as np
from numpy.typing import ArrayLike, NDArray

from app.quant.expr import ops
from app.quant.expr.catalog import CATALOG, PRICE_FIELD_NAMES, RESERVED_NAMES, TIMESTAMP_FIELD, ParamKind
from app.quant.expr.errors import EvaluationStopped, ExprError
from app.quant.expr.functions import IMPLEMENTATIONS
from app.quant.expr.nodes import Binary, Bool, BoolOp, Call, Compare, Name, Node, Num, Unary
from app.quant.expr.ops import BoolArray, FloatArray, Value
from app.quant.expr.typecheck import ExprInfo, ExprType, TypeEnv, analyze

IntArray = NDArray[np.int64]


class Bars(Protocol):
    """The columns of an OHLCV series (``app.marketdata.types.BarData`` satisfies this)."""

    @property
    def ts(self) -> IntArray: ...
    @property
    def open(self) -> FloatArray: ...
    @property
    def high(self) -> FloatArray: ...
    @property
    def low(self) -> FloatArray: ...
    @property
    def close(self) -> FloatArray: ...
    @property
    def volume(self) -> FloatArray: ...


class EvalContext:
    """The data one expression is evaluated on, plus the cache of everything evaluated so far.

    All arrays are copied, made read-only and stripped of infinities (which become ``NaN``); arrays returned
    by :func:`evaluate` are read-only as well because they are shared with the cache. A context is not
    thread-safe; use one per symbol and worker.
    """

    __slots__ = ("_cache", "_checked", "_fields", "_named", "_params", "_should_stop", "_ts", "size")

    def __init__(
        self,
        *,
        open: ArrayLike,
        high: ArrayLike,
        low: ArrayLike,
        close: ArrayLike,
        volume: ArrayLike,
        ts: ArrayLike | None = None,
        params: Mapping[str, float] | None = None,
        series: Mapping[str, ArrayLike] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        self._should_stop = should_stop
        columns = {"open": open, "high": high, "low": low, "close": close, "volume": volume}
        self._fields: dict[str, FloatArray] = {name: _float_column(name, values) for name, values in columns.items()}
        self.size: int = self._fields["close"].shape[0]
        for name, column in self._fields.items():
            if column.shape[0] != self.size:
                raise ValueError(f"price column {name!r} has {column.shape[0]} bars, expected {self.size}")
        self._ts: IntArray | None = None
        if ts is not None:
            stamps = np.array(ts, dtype=np.int64, copy=True)
            if stamps.shape != (self.size,):
                raise ValueError(f"ts has shape {stamps.shape}, expected ({self.size},)")
            stamps.flags.writeable = False
            self._ts = stamps
        # Parameter values are validated by the type environment built from them.
        self._params: dict[str, float] = dict(TypeEnv(params).params)
        self._named: dict[str, FloatArray | BoolArray] = {}
        self._cache: dict[Node, Value] = {}
        self._checked: dict[Node, ExprInfo] = {}
        for name, values in (series or {}).items():
            self.define(name, values)

    @classmethod
    def from_bars(
        cls,
        bars: Bars,
        params: Mapping[str, float] | None = None,
        series: Mapping[str, ArrayLike] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> EvalContext:
        """The context of one symbol's bars. ``should_stop`` is asked before every function call; when it
        returns true the evaluation ends with :class:`EvaluationStopped`."""
        return cls(
            open=bars.open,
            high=bars.high,
            low=bars.low,
            close=bars.close,
            volume=bars.volume,
            ts=bars.ts,
            params=params,
            series=series,
            should_stop=should_stop,
        )

    @property
    def params(self) -> Mapping[str, float]:
        return self._params

    def define(self, name: str, values: ArrayLike) -> None:
        """Make a computed indicator available to later expressions under ``name``.

        ``values`` is a float series or a boolean series of the context's length. A name can be defined
        once: results that depend on it may already be cached.
        """
        if name in RESERVED_NAMES:
            raise ValueError(f"{name!r} is a reserved name of the expression language")
        if name in self._params or name in self._named:
            raise ValueError(f"{name!r} is already defined in this context")
        array = np.asarray(values)
        column: FloatArray | BoolArray
        if array.dtype == np.bool_:
            column = np.array(array, dtype=np.bool_, copy=True)
            column.flags.writeable = False
        else:
            column = _float_column(name, values)
        if column.shape != (self.size,):
            raise ValueError(f"series {name!r} has shape {column.shape}, expected ({self.size},)")
        self._named[name] = column

    def type_env(self) -> TypeEnv:
        """The names of this context as a type environment (warm-ups of named series are not tracked)."""
        names = {
            name: ExprInfo(ExprType.BOOL if column.dtype == np.bool_ else ExprType.SERIES)
            for name, column in self._named.items()
        }
        return TypeEnv(self._params, names)

    def check(self, node: Node) -> ExprInfo:
        """Type-check ``node`` against this context (once per distinct expression)."""
        info = self._checked.get(node)
        if info is None:
            info = analyze(node, self.type_env())
            self._checked[node] = info
        return info

    def field(self, name: str) -> FloatArray:
        """A price field, including the derived ``hl2``, ``hlc3`` and ``ohlc4``."""
        column = self._fields.get(name)
        if column is None:
            if name == "hl2":
                column = (self._fields["high"] + self._fields["low"]) / 2.0
            elif name == "hlc3":
                column = (self._fields["high"] + self._fields["low"] + self._fields["close"]) / 3.0
            elif name == "ohlc4":
                total = self._fields["open"] + self._fields["high"] + self._fields["low"] + self._fields["close"]
                column = total / 4.0
            else:
                raise KeyError(name)
            column = _freeze(ops.finite_or_nan(column))
            self._fields[name] = column
        return column

    def timestamps(self, node: Node) -> IntArray:
        if self._ts is None:
            raise ExprError("calendar functions need bar timestamps, and this data has none", node.pos)
        return self._ts

    def lookup(self, node: Name) -> Value:
        identifier = node.id
        if identifier in self._params:
            return self._params[identifier]
        named = self._named.get(identifier)
        if named is not None:
            return named
        if identifier in PRICE_FIELD_NAMES:
            return self.field(identifier)
        raise ExprError(f"unknown name {identifier!r}", node.pos)

    def raise_if_stopped(self) -> None:
        if self._should_stop is not None and self._should_stop():
            raise EvaluationStopped()

    def cached(self, node: Node) -> Value | None:
        return self._cache.get(node)

    def remember(self, node: Node, value: Value) -> Value:
        if isinstance(value, np.ndarray):
            value = _freeze(value)
        self._cache[node] = value
        return value


def evaluate(node: Node, ctx: EvalContext) -> FloatArray | BoolArray | float:
    """Evaluate ``node`` on the data of ``ctx``.

    Returns a ``float`` for a ``number`` expression, a ``float64`` array for a ``series`` and a boolean
    array for a ``bool`` expression (a constant condition is repeated for every bar). The expression is
    type-checked first; :class:`ExprError` is raised when it is ill-typed for this context.
    """
    ctx.check(node)
    value = _evaluate(node, ctx)
    if isinstance(value, bool):
        constant = np.full(ctx.size, value, dtype=np.bool_)
        constant.flags.writeable = False
        return constant
    return value


def _evaluate(node: Node, ctx: EvalContext) -> Value:
    match node:
        case Num(value=number):
            return number
        case Bool(value=flag):
            return flag
        case Name():
            return ctx.lookup(node)
    known = ctx.cached(node)
    if known is not None:
        return known
    return ctx.remember(node, _compute(node, ctx))


def _compute(node: Node, ctx: EvalContext) -> Value:
    match node:
        case Unary(op="not", operand=operand):
            return ops.logical_not(_truth(_evaluate(operand, ctx)))
        case Unary(op="-", operand=operand):
            return ops.negate(_numeric(_evaluate(operand, ctx)))
        case Unary(operand=operand):
            return _evaluate(operand, ctx)
        case Binary(op=op, left=left, right=right):
            return ops.arithmetic(op, _numeric(_evaluate(left, ctx)), _numeric(_evaluate(right, ctx)))
        case Compare(ops=operators, operands=operands):
            values = [_numeric(_evaluate(operand, ctx)) for operand in operands]
            result = ops.compare(operators[0], values[0], values[1])
            for index in range(1, len(operators)):
                result = ops.logical("and", result, ops.compare(operators[index], values[index], values[index + 1]))
            return result
        case BoolOp(op=bool_op, operands=operands):
            result = _truth(_evaluate(operands[0], ctx))
            for operand in operands[1:]:
                result = ops.logical(bool_op, result, _truth(_evaluate(operand, ctx)))
            return result
        case Call():
            return _call(node, ctx)
    raise TypeError(f"not an expression node: {node!r}")


def _call(node: Call, ctx: EvalContext) -> Value:
    ctx.raise_if_stopped()
    fn = CATALOG[node.name]
    arguments: list[Any] = [ctx.timestamps(node) if name == TIMESTAMP_FIELD else ctx.field(name) for name in fn.fields]
    for param, arg in zip(fn.params, node.args, strict=False):
        arguments.append(_argument(param.kind, _evaluate(arg, ctx), ctx.size, fn.elementwise))
    result = IMPLEMENTATIONS[fn.name](*arguments)
    if isinstance(result, np.ndarray) and result.dtype != np.bool_:
        return ops.finite_or_nan(result)
    return result  # type: ignore[no-any-return]


def _argument(kind: ParamKind, value: Value, size: int, elementwise: bool) -> Any:
    """Convert an evaluated argument to what the implementation expects for a parameter of ``kind``."""
    if kind is ParamKind.INT:
        return round(_number(value))
    if kind is ParamKind.NUMBER:
        return _number(value)
    if isinstance(value, np.ndarray) or elementwise:
        # Bar-by-bar functions broadcast scalars themselves and return a scalar for scalar arguments.
        return value
    return np.full(size, value, dtype=np.bool_ if isinstance(value, bool) else np.float64)


def _number(value: Value) -> float:
    if isinstance(value, bool) or not isinstance(value, float):
        raise TypeError("a number was expected")
    return value


def _numeric(value: Value) -> ops.Numeric:
    if isinstance(value, bool) or (isinstance(value, np.ndarray) and value.dtype == np.bool_):
        raise TypeError("a number or a series was expected")
    return value  # type: ignore[return-value]


def _truth(value: Value) -> ops.Truth:
    if isinstance(value, bool):
        return value
    if isinstance(value, np.ndarray) and value.dtype == np.bool_:
        return value  # type: ignore[return-value]
    raise TypeError("a condition was expected")


def _float_column(name: str, values: ArrayLike) -> FloatArray:
    column = np.array(values, dtype=np.float64, copy=True)
    if column.ndim != 1:
        raise ValueError(f"{name!r} must be a one-dimensional array")
    column[np.isinf(column)] = np.nan
    column.flags.writeable = False
    return column


def _freeze(array: Any) -> Any:
    array.flags.writeable = False
    return array
