"""Operator semantics shared by constant folding (type checker) and evaluation.

Every function accepts numbers and arrays alike and returns a plain Python scalar when all operands are
scalars. The rules of the language are implemented here once:

* arithmetic propagates ``NaN``;
* a division (or modulo) by zero yields ``NaN``;
* results are finite or ``NaN``: an overflow becomes ``NaN``, never an infinity;
* comparisons involving ``NaN`` are false, ``!=`` included.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from numpy.typing import NDArray

from app.quant.expr.nodes import BinaryOperator, BoolOperator, CompareOperator

FloatArray = NDArray[np.float64]
BoolArray = NDArray[np.bool_]
Numeric = float | FloatArray
Truth = bool | BoolArray
Value = float | bool | FloatArray | BoolArray


def finite_or_nan(value: Any) -> Numeric:
    """Normalize an arithmetic result: arrays stay arrays with infinities replaced, scalars become floats."""
    if isinstance(value, np.ndarray) and value.ndim > 0:
        infinite = np.isinf(value)
        if infinite.any():
            value = np.where(infinite, np.nan, value)
        return np.asarray(value, dtype=np.float64)
    number = float(value)
    return number if math.isfinite(number) else math.nan


def truth(value: Any) -> Truth:
    """Normalize a logical result: arrays stay boolean arrays, scalars become ``bool``."""
    if isinstance(value, np.ndarray) and value.ndim > 0:
        return np.asarray(value, dtype=np.bool_)
    return bool(value)


def divide(a: Numeric, b: Numeric) -> Numeric:
    """``a / b`` with ``NaN`` where ``b`` is zero."""
    with np.errstate(all="ignore"):
        quotient = np.true_divide(a, b)
        return finite_or_nan(np.where(np.equal(b, 0.0), np.nan, quotient))


def arithmetic(op: BinaryOperator, a: Numeric, b: Numeric) -> Numeric:
    if op == "/":
        return divide(a, b)
    with np.errstate(all="ignore"):
        if op == "+":
            return finite_or_nan(np.add(a, b))
        if op == "-":
            return finite_or_nan(np.subtract(a, b))
        if op == "*":
            return finite_or_nan(np.multiply(a, b))
        if op == "%":
            return finite_or_nan(np.mod(a, b))
        return finite_or_nan(np.power(a, b))


def negate(a: Numeric) -> Numeric:
    return finite_or_nan(np.negative(a))


def compare(op: CompareOperator, a: Numeric, b: Numeric) -> Truth:
    with np.errstate(invalid="ignore"):
        if op == "<":
            return truth(np.less(a, b))
        if op == "<=":
            return truth(np.less_equal(a, b))
        if op == ">":
            return truth(np.greater(a, b))
        if op == ">=":
            return truth(np.greater_equal(a, b))
        if op == "==":
            return truth(np.equal(a, b))
        return truth(np.less(a, b) | np.greater(a, b))


def logical(op: BoolOperator, a: Truth, b: Truth) -> Truth:
    return truth(np.logical_and(a, b) if op == "and" else np.logical_or(a, b))


def logical_not(a: Truth) -> Truth:
    return truth(np.logical_not(a))
