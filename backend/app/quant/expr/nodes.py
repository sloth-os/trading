"""The immutable expression tree.

Nodes compare and hash by structure only: the source positions (``pos`` / ``end``, zero-based character
offsets into the expression text, ``end`` exclusive) are excluded, so the same sub-expression written in two
places is one dictionary key. The evaluator relies on this for common sub-expression caching.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal

UnaryOperator = Literal["-", "+", "not"]
BinaryOperator = Literal["+", "-", "*", "/", "%", "**"]
CompareOperator = Literal["<", "<=", ">", ">=", "==", "!="]
BoolOperator = Literal["and", "or"]


@dataclass(frozen=True, slots=True)
class Num:
    """A numeric literal."""

    value: float
    pos: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class Bool:
    """``True`` or ``False``."""

    value: bool
    pos: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class Name:
    """A price field, a parameter or a previously defined indicator."""

    id: str
    pos: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class Call:
    """A call to a catalogue function with positional arguments."""

    name: str
    args: tuple[Node, ...]
    pos: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class Unary:
    op: UnaryOperator
    operand: Node
    pos: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class Binary:
    op: BinaryOperator
    left: Node
    right: Node
    pos: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class Compare:
    """A comparison chain: ``a < b <= c`` holds ``ops == ("<", "<=")`` and ``operands == (a, b, c)``."""

    ops: tuple[CompareOperator, ...]
    operands: tuple[Node, ...]
    pos: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class BoolOp:
    """``and`` / ``or`` over two or more operands."""

    op: BoolOperator
    operands: tuple[Node, ...]
    pos: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)


Node = Num | Bool | Name | Call | Unary | Binary | Compare | BoolOp


def children(node: Node) -> tuple[Node, ...]:
    """The direct sub-expressions of ``node`` in source order."""
    match node:
        case Call(args=args):
            return args
        case Unary(operand=operand):
            return (operand,)
        case Binary(left=left, right=right):
            return (left, right)
        case Compare(operands=operands) | BoolOp(operands=operands):
            return operands
        case _:
            return ()


def walk(node: Node) -> Iterator[Node]:
    """Every node of the tree, parents before children."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(children(current)))


# Binding strength, weakest first; mirrors Python's grammar.
_OR, _AND, _NOT, _COMPARE, _ADDITIVE, _MULTIPLICATIVE, _UNARY, _POWER, _ATOM = range(1, 10)
_BINARY_PRECEDENCE: dict[str, int] = {
    "+": _ADDITIVE,
    "-": _ADDITIVE,
    "*": _MULTIPLICATIVE,
    "/": _MULTIPLICATIVE,
    "%": _MULTIPLICATIVE,
    "**": _POWER,
}


def _precedence(node: Node) -> int:
    match node:
        case BoolOp(op=op):
            return _OR if op == "or" else _AND
        case Unary(op=op):
            return _NOT if op == "not" else _UNARY
        case Compare():
            return _COMPARE
        case Binary(op=op):
            return _BINARY_PRECEDENCE[op]
        case Num(value=value) if value < 0:
            return _UNARY
        case _:
            return _ATOM


def _format_number(value: float) -> str:
    if value.is_integer() and abs(value) < 1e16:
        return str(int(value))
    return repr(value)


def unparse(node: Node) -> str:
    """Canonical source text of ``node``; parsing it again yields an equal tree."""

    def wrap(child: Node, minimum: int) -> str:
        text = unparse(child)
        return text if _precedence(child) >= minimum else f"({text})"

    match node:
        case Num(value=value):
            return _format_number(value)
        case Bool(value=flag):
            return "True" if flag else "False"
        case Name(id=identifier):
            return identifier
        case Call(name=name, args=args):
            return f"{name}({', '.join(unparse(arg) for arg in args)})"
        case Unary(op="not", operand=operand):
            return f"not {wrap(operand, _NOT)}"
        case Unary(op=op, operand=operand):
            return f"{op}{wrap(operand, _UNARY)}"
        case Binary(op="**", left=left, right=right):
            # Right-associative; the exponent may be a unary expression without parentheses.
            return f"{wrap(left, _ATOM)} ** {wrap(right, _UNARY)}"
        case Binary(op=op, left=left, right=right):
            own = _BINARY_PRECEDENCE[op]
            return f"{wrap(left, own)} {op} {wrap(right, own + 1)}"
        case Compare(ops=ops, operands=operands):
            parts = [wrap(operands[0], _COMPARE + 1)]
            for comparison, operand in zip(ops, operands[1:], strict=True):
                parts.append(comparison)
                parts.append(wrap(operand, _COMPARE + 1))
            return " ".join(parts)
        case BoolOp(op=op, operands=operands):
            own = _OR if op == "or" else _AND
            return f" {op} ".join(wrap(operand, own + 1) for operand in operands)
    raise TypeError(f"not an expression node: {node!r}")
