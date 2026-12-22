"""The strategy expression language: parser, type checker, function catalogue and evaluator.

Typical use::

    node = parse_expression("crossover(sma(close, fast), sma(close, slow))")
    info = analyze(node, TypeEnv(params={"fast": 20, "slow": 100}))   # type, warm-up, names used
    signal = evaluate(node, EvalContext.from_bars(bars, params={"fast": 20, "slow": 100}))

The package is pure (NumPy and the standard library, no I/O). Expressions are data: the text is parsed with
Python's ``ast`` module, converted through a whitelist and interpreted; nothing is compiled or executed.
Every failure is an :class:`ExprError` with a message and a position in the expression text.
"""

from app.quant.expr.catalog import (
    CATALOG,
    FUNCTIONS,
    GROUPS,
    MAX_WINDOW,
    PRICE_FIELD_NAMES,
    PRICE_FIELDS,
    RESERVED_NAMES,
    FunctionDef,
    Param,
    ParamKind,
    PriceField,
    Returns,
    catalog_json,
    catalog_markdown,
    returns_label,
)
from app.quant.expr.errors import EvaluationStopped, ExprError
from app.quant.expr.evaluator import Bars, EvalContext, evaluate
from app.quant.expr.nodes import Binary, Bool, BoolOp, Call, Compare, Name, Node, Num, Unary, children, unparse, walk
from app.quant.expr.parser import MAX_DEPTH, MAX_LENGTH, MAX_NODES, parse_expression
from app.quant.expr.typecheck import ExprInfo, ExprType, TypeEnv, analyze

__all__ = [
    "CATALOG",
    "FUNCTIONS",
    "GROUPS",
    "MAX_DEPTH",
    "MAX_LENGTH",
    "MAX_NODES",
    "MAX_WINDOW",
    "PRICE_FIELDS",
    "PRICE_FIELD_NAMES",
    "RESERVED_NAMES",
    "Bars",
    "Binary",
    "Bool",
    "BoolOp",
    "Call",
    "Compare",
    "EvalContext",
    "EvaluationStopped",
    "ExprError",
    "ExprInfo",
    "ExprType",
    "FunctionDef",
    "Name",
    "Node",
    "Num",
    "Param",
    "ParamKind",
    "PriceField",
    "Returns",
    "TypeEnv",
    "Unary",
    "analyze",
    "catalog_json",
    "catalog_markdown",
    "children",
    "evaluate",
    "parse_expression",
    "returns_label",
    "unparse",
    "walk",
]
