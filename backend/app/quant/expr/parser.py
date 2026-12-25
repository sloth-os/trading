"""Text → expression tree.

The text is handed to Python's :mod:`ast` parser in ``eval`` mode and the result is converted, node by node,
through a strict whitelist. Nothing is ever compiled or executed: the Python syntax tree is only read.

Three checks run on the raw text before Python sees it, so that hostile or confused input fails early with a
message about the expression language rather than about Python:

* only ASCII characters that occur in the language are accepted (no quotes, brackets, braces, colons, …);
* numbers are plain decimal literals;
* ``if`` is a Python keyword, but ``if(cond, a, b)`` is a catalogue function. The identifier ``if`` directly
  followed by ``(`` is replaced by a placeholder identifier of the same length (so source positions do not
  move), and the offsets of the replacements are remembered: a call is the ``if`` function exactly when its
  name starts at one of them. Any other name with a leading double underscore is rejected, therefore the
  placeholder cannot be written by the author of the expression.
"""

from __future__ import annotations

import ast
import difflib
import math
import re

from app.quant.expr.catalog import CATALOG
from app.quant.expr.errors import ExprError
from app.quant.expr.nodes import (
    Binary,
    BinaryOperator,
    Bool,
    BoolOp,
    BoolOperator,
    Call,
    Compare,
    CompareOperator,
    Name,
    Node,
    Num,
    Unary,
    UnaryOperator,
)

MAX_LENGTH = 500
MAX_NODES = 200
MAX_DEPTH = 25

_IF_PLACEHOLDER = "__"
_IF_CALL = re.compile(r"(?<![A-Za-z0-9_.])if(?= *\()")
_WORD_ELSE = re.compile(r"(?<![A-Za-z0-9_])else(?![A-Za-z0-9_])")
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?\d[\d_]*)?")
_WHITESPACE = str.maketrans({"\t": " ", "\n": " ", "\r": " "})

_ALLOWED_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_ \t\n\r.+-*/%<>=!(),")
_STRINGS = "text values are not part of the language"
_BITWISE = "bitwise operators are not supported; combine conditions with and / or / not"
_FORBIDDEN_CHARACTERS: dict[str, str] = {
    '"': _STRINGS,
    "'": _STRINGS,
    "`": _STRINGS,
    "[": "subscripts and lists are not supported; use lag(x, n) to refer to the value n bars ago",
    "]": "subscripts and lists are not supported; use lag(x, n) to refer to the value n bars ago",
    "{": "braces are not supported",
    "}": "braces are not supported",
    ":": "':' is not supported: there are no lambdas, slices, assignments or dictionaries",
    ";": "an expression is a single formula, not a sequence of statements",
    "#": "comments are not supported",
    "\\": "backslashes are not supported",
    "@": "'@' is not supported",
    "&": _BITWISE,
    "|": _BITWISE,
    "^": "'^' is not supported; write x ** n for powers",
    "~": _BITWISE,
    "$": "'$' is not supported",
    "?": "'?' is not supported; write if(cond, a, b)",
}

_UNARY_OPERATORS: dict[type[ast.unaryop], UnaryOperator] = {ast.USub: "-", ast.UAdd: "+", ast.Not: "not"}
_BINARY_OPERATORS: dict[type[ast.operator], BinaryOperator] = {
    ast.Add: "+",
    ast.Sub: "-",
    ast.Mult: "*",
    ast.Div: "/",
    ast.Mod: "%",
    ast.Pow: "**",
}
_COMPARE_OPERATORS: dict[type[ast.cmpop], CompareOperator] = {
    ast.Lt: "<",
    ast.LtE: "<=",
    ast.Gt: ">",
    ast.GtE: ">=",
    ast.Eq: "==",
    ast.NotEq: "!=",
}
_BOOL_OPERATORS: dict[type[ast.boolop], BoolOperator] = {ast.And: "and", ast.Or: "or"}

_UNSUPPORTED_OPERATORS: dict[type[ast.AST], str] = {
    ast.FloorDiv: "'//' is not supported; use '/'",
    ast.MatMult: "'@' is not supported",
    ast.LShift: "'<<' is not supported",
    ast.RShift: "'>>' is not supported",
    ast.BitAnd: _BITWISE,
    ast.BitOr: _BITWISE,
    ast.BitXor: "'^' is not supported; write x ** n for powers",
    ast.Invert: _BITWISE,
    ast.In: "'in' is not supported",
    ast.NotIn: "'not in' is not supported",
    ast.Is: "'is' is not supported; compare with ==",
    ast.IsNot: "'is not' is not supported; compare with !=",
}
_UNSUPPORTED_SYNTAX: dict[type[ast.AST], str] = {
    ast.Attribute: "attribute access (a.b) is not supported",
    ast.Subscript: "subscripts are not supported; use lag(x, n) to refer to the value n bars ago",
    ast.Lambda: "lambdas are not supported",
    ast.IfExp: "conditional expressions (a if cond else b) are not supported; write if(cond, a, b)",
    ast.Tuple: "tuples are not supported; an expression is a single value (is there a stray comma?)",
    ast.List: "lists are not supported",
    ast.Set: "sets are not supported",
    ast.Dict: "dictionaries are not supported",
    ast.ListComp: "comprehensions are not supported",
    ast.SetComp: "comprehensions are not supported",
    ast.DictComp: "comprehensions are not supported",
    ast.GeneratorExp: "generator expressions are not supported",
    ast.JoinedStr: _STRINGS,
    ast.FormattedValue: _STRINGS,
    ast.Starred: "starred arguments (*args) are not supported",
    ast.NamedExpr: "assignments (:=) are not supported",
    ast.Await: "'await' is not supported",
    ast.Yield: "'yield' is not supported",
    ast.YieldFrom: "'yield' is not supported",
    ast.Slice: "slices are not supported",
}


def parse_expression(text: str) -> Node:
    """Parse ``text`` into an expression tree or raise :class:`ExprError`.

    The result is syntactically valid and calls only catalogue functions; names, argument counts and types
    are checked by :func:`app.quant.expr.typecheck.analyze`.
    """
    if not isinstance(text, str):
        raise ExprError("an expression must be text")
    if len(text) > MAX_LENGTH:
        raise ExprError(f"the expression is {len(text)} characters long; the limit is {MAX_LENGTH}", MAX_LENGTH)
    if not text.strip():
        raise ExprError("the expression is empty", 0)
    _check_characters(text)
    source = text.translate(_WHITESPACE)
    _check_numbers(source)

    if_offsets = frozenset(match.start() for match in _IF_CALL.finditer(source))
    source = _IF_CALL.sub(_IF_PLACEHOLDER, source)
    indent = len(source) - len(source.lstrip(" "))
    try:
        tree = ast.parse(source[indent:], mode="eval")
    except SyntaxError as exc:
        raise _syntax_error(exc, text, indent) from None
    except (ValueError, RecursionError, MemoryError):
        raise ExprError("the expression is nested too deeply to be parsed", 0) from None
    return _Converter(indent, if_offsets).convert(tree.body, depth=1)


def _check_characters(text: str) -> None:
    for position, character in enumerate(text):
        if character in _ALLOWED_CHARACTERS:
            continue
        reason = _FORBIDDEN_CHARACTERS.get(character)
        if reason is None:
            shown = character if character.isprintable() else f"U+{ord(character):04X}"
            reason = "only ASCII letters, digits, '_', '.', spaces, parentheses, commas and operators are allowed"
            raise ExprError(f"unexpected character {shown!r}: {reason}", position)
        raise ExprError(f"unexpected character {character!r}: {reason}", position)


def _check_numbers(source: str) -> None:
    """Reject anything glued to a decimal literal (``0x10``, ``1j``, ``10if``, ``1.2.3``)."""
    for match in _NUMBER.finditer(source):
        end = match.end()
        if end < len(source) and (source[end].isalnum() or source[end] in "_."):
            tail = re.match(r"[A-Za-z0-9_.]*", source[end:])
            literal = match.group() + (tail.group() if tail else "")
            raise ExprError(
                f"malformed number {literal!r}: numbers are decimal literals such as 20, 0.5 or 1e-3, and a "
                "name or keyword after a number needs a space or an operator in between",
                match.start(),
            )


def _syntax_error(exc: SyntaxError, text: str, indent: int) -> ExprError:
    message = exc.msg or "invalid syntax"
    if not exc.offset:
        # Python reports no column when the input ends in the middle of an expression.
        position = len(text.rstrip())
        if message == "invalid syntax":
            message = "the expression is incomplete: a value is missing at the end"
    else:
        position = min(max(indent + exc.offset - 1, 0), len(text))
    if _WORD_ELSE.search(text):
        message = "conditional expressions (a if cond else b) are not supported; write if(cond, a, b)"
    elif "Maybe you meant '=='" in message or _is_lone_equals(text, position):
        message = "'=' is not an operator of the language; compare with '==' and pass arguments by position"
    elif message == "invalid syntax":
        message = "invalid syntax: expected a value, an operator or a closing parenthesis here"
    return ExprError(f"syntax error: {message}", position)


def _is_lone_equals(text: str, position: int) -> bool:
    if position >= len(text) or text[position] != "=":
        return False
    before = text[position - 1] if position > 0 else ""
    after = text[position + 1] if position + 1 < len(text) else ""
    return before not in "=<>!" and after != "="


class _Converter:
    """Converts the Python syntax tree through the whitelist while enforcing the size limits."""

    def __init__(self, indent: int, if_offsets: frozenset[int]) -> None:
        self._indent = indent
        self._if_offsets = if_offsets
        self._count = 0

    def _span(self, node: ast.AST) -> tuple[int, int]:
        start = self._indent + int(getattr(node, "col_offset", 0))
        end = self._indent + int(getattr(node, "end_col_offset", None) or 0)
        return start, max(end, start)

    def convert(self, node: ast.expr, depth: int) -> Node:
        pos, end = self._span(node)
        if depth > MAX_DEPTH:
            raise ExprError(f"the expression is nested more than {MAX_DEPTH} levels deep; simplify it", pos)
        self._count += 1
        if self._count > MAX_NODES:
            raise ExprError(f"the expression has more than {MAX_NODES} elements; split it into several indicators", pos)

        if isinstance(node, ast.Constant):
            return self._constant(node, pos, end)
        if isinstance(node, ast.Name):
            return Name(self._identifier(node.id, pos), pos, end)
        if isinstance(node, ast.Call):
            return self._call(node, depth, pos, end)
        if isinstance(node, ast.UnaryOp):
            unary = _UNARY_OPERATORS.get(type(node.op))
            if unary is None:
                raise ExprError(_unsupported_operator(node.op), pos)
            return Unary(unary, self.convert(node.operand, depth + 1), pos, end)
        if isinstance(node, ast.BinOp):
            binary = _BINARY_OPERATORS.get(type(node.op))
            if binary is None:
                raise ExprError(_unsupported_operator(node.op), self._span(node.left)[1])
            left = self.convert(node.left, depth + 1)
            return Binary(binary, left, self.convert(node.right, depth + 1), pos, end)
        if isinstance(node, ast.Compare):
            return self._compare(node, depth, pos, end)
        if isinstance(node, ast.BoolOp):
            operands = tuple(self.convert(value, depth + 1) for value in node.values)
            return BoolOp(_BOOL_OPERATORS[type(node.op)], operands, pos, end)
        reason = _UNSUPPORTED_SYNTAX.get(type(node), f"unsupported syntax ({type(node).__name__})")
        raise ExprError(reason, pos)

    def _constant(self, node: ast.Constant, pos: int, end: int) -> Node:
        value = node.value
        if isinstance(value, bool):
            return Bool(value, pos, end)
        if isinstance(value, int | float):
            try:
                number = float(value)
            except OverflowError:
                number = math.inf
            if not math.isfinite(number):
                raise ExprError("the number is too large", pos)
            return Num(number, pos, end)
        if value is None:
            raise ExprError("None is not a value of the language; an undefined value is written as 0 / 0", pos)
        if value is Ellipsis:
            raise ExprError("'...' is not supported", pos)
        if isinstance(value, complex):
            raise ExprError("complex numbers are not supported", pos)
        raise ExprError(_STRINGS, pos)

    @staticmethod
    def _identifier(identifier: str, pos: int) -> str:
        if identifier.startswith("__"):
            raise ExprError(f"the name {identifier!r} is not allowed: names must not start with '__'", pos)
        return identifier

    def _call(self, node: ast.Call, depth: int, pos: int, end: int) -> Node:
        func = node.func
        if not isinstance(func, ast.Name):
            if isinstance(func, ast.Attribute):
                raise ExprError(
                    "methods and qualified names (a.b(...)) are not supported; call a function of the catalog by its name",
                    pos,
                )
            raise ExprError("only functions of the catalog can be called, by their name", pos)
        if func.id == _IF_PLACEHOLDER and pos in self._if_offsets:
            name = "if"
        else:
            name = self._identifier(func.id, pos)
        if name not in CATALOG:
            raise ExprError(unknown_function_message(name), pos)
        if node.keywords:
            keyword = node.keywords[0]
            where = self._span(keyword)[0]
            if keyword.arg is None:
                raise ExprError("'**' arguments are not supported", where)
            raise ExprError(
                f"keyword arguments are not supported: pass {keyword.arg!r} by position, as in "
                f"{CATALOG[name].signature}",
                where,
            )
        args = tuple(self.convert(arg, depth + 1) for arg in node.args)
        return Call(name, args, pos, end)

    def _compare(self, node: ast.Compare, depth: int, pos: int, end: int) -> Node:
        ops: list[CompareOperator] = []
        previous = node.left
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            compare = _COMPARE_OPERATORS.get(type(op))
            if compare is None:
                raise ExprError(_unsupported_operator(op), self._span(previous)[1])
            ops.append(compare)
            previous = comparator
        operands = tuple(self.convert(operand, depth + 1) for operand in (node.left, *node.comparators))
        return Compare(tuple(ops), operands, pos, end)


def _unsupported_operator(op: ast.AST) -> str:
    return _UNSUPPORTED_OPERATORS.get(type(op), f"unsupported operator ({type(op).__name__})")


def unknown_function_message(name: str) -> str:
    """The error text for a call to a function that is not in the catalogue, with the closest matches."""
    close = difflib.get_close_matches(name.lower(), list(CATALOG), n=3, cutoff=0.6)
    hint = f"; did you mean {' or '.join(repr(match) for match in close)}?" if close else ""
    return f"unknown function {name!r}{hint}"
