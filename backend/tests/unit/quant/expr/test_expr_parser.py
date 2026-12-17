"""The parser: accepted syntax, source positions, the if() form, limits and a wall of hostile input."""

from __future__ import annotations

import warnings

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.quant.expr import (
    MAX_DEPTH,
    MAX_LENGTH,
    MAX_NODES,
    Binary,
    Bool,
    BoolOp,
    Call,
    Compare,
    ExprError,
    Name,
    Node,
    Num,
    Unary,
    children,
    parse_expression,
    unparse,
    walk,
)


def depth_of(node: Node) -> int:
    return 1 + max((depth_of(child) for child in children(node)), default=0)


def error_of(text: str) -> ExprError:
    with pytest.raises(ExprError) as caught:
        parse_expression(text)
    return caught.value


# --------------------------------------------------------------------------------------- valid input


def test_literals_names_and_calls() -> None:
    assert parse_expression("20") == Num(20.0)
    assert parse_expression("0.5") == Num(0.5)
    assert parse_expression("1e-3") == Num(0.001)
    assert parse_expression(".5") == Num(0.5)
    assert parse_expression("1_000") == Num(1000.0)
    assert parse_expression("True") == Bool(True)
    assert parse_expression("False") == Bool(False)
    assert parse_expression("close") == Name("close")
    assert parse_expression("sma(close, 20)") == Call("sma", (Name("close"), Num(20.0)))
    assert parse_expression("true_range()") == Call("true_range", ())


def test_operators_follow_python_precedence() -> None:
    assert parse_expression("1 + 2 * 3") == Binary("+", Num(1.0), Binary("*", Num(2.0), Num(3.0)))
    assert parse_expression("(1 + 2) * 3") == Binary("*", Binary("+", Num(1.0), Num(2.0)), Num(3.0))
    assert parse_expression("-x ** 2") == Unary("-", Binary("**", Name("x"), Num(2.0)))
    assert parse_expression("2 ** 3 ** 2") == Binary("**", Num(2.0), Binary("**", Num(3.0), Num(2.0)))
    assert parse_expression("a % b / c") == Binary("/", Binary("%", Name("a"), Name("b")), Name("c"))
    assert parse_expression("+x - -y") == Binary("-", Unary("+", Name("x")), Unary("-", Name("y")))
    assert parse_expression("not a > b") == Unary("not", Compare((">",), (Name("a"), Name("b"))))
    assert parse_expression("a or b and c") == BoolOp("or", (Name("a"), BoolOp("and", (Name("b"), Name("c")))))
    assert parse_expression("a and b and c") == BoolOp("and", (Name("a"), Name("b"), Name("c")))


def test_comparisons_and_chains() -> None:
    for op in ("<", "<=", ">", ">=", "==", "!="):
        assert parse_expression(f"a {op} b") == Compare((op,), (Name("a"), Name("b")))  # type: ignore[arg-type]
    assert parse_expression("30 < rsi(close, 14) <= 70") == Compare(
        ("<", "<="), (Num(30.0), Call("rsi", (Name("close"), Num(14.0))), Num(70.0))
    )


def test_source_positions() -> None:
    text = "  crossover(sma(close, fast), slow_ma) and volume > 1e6"
    node = parse_expression(text)
    assert isinstance(node, BoolOp)
    assert text[node.pos : node.end] == text.strip()
    cross, compare = node.operands
    assert text[cross.pos : cross.end] == "crossover(sma(close, fast), slow_ma)"
    assert text[compare.pos : compare.end] == "volume > 1e6"
    spans = {text[n.pos : n.end] for n in walk(node)}
    assert {"sma(close, fast)", "close", "fast", "slow_ma", "volume", "1e6"} <= spans


def test_positions_survive_newlines_and_tabs() -> None:
    text = "sma(close,\n\t20)\r\n  > open"
    node = parse_expression(text)
    assert node == parse_expression("sma(close, 20) > open")
    assert isinstance(node, Compare)
    assert text[node.operands[1].pos : node.operands[1].end] == "open"
    assert text[node.operands[0].pos : node.operands[0].end] == "sma(close,\n\t20)"


def test_structural_equality_ignores_positions() -> None:
    first = parse_expression("sma(close,20)")
    second = parse_expression("   sma( close , 20 )")
    assert first == second
    assert hash(first) == hash(second)
    assert first.pos != second.pos
    assert parse_expression("sma(close, 20)") != parse_expression("sma(close, 21)")
    assert Num(1.0) != Bool(True)


# --------------------------------------------------------------------------------------- the if form


def test_if_is_a_function_despite_being_a_keyword() -> None:
    expected = Call("if", (Compare((">",), (Name("close"), Name("open"))), Num(1.0), Num(-1.0)))
    for text in (
        "if(close > open, 1, -1)",
        "if (close > open, 1, -1)",
        "  if   (close > open, 1, -1)",
        "if(\n close > open,\n 1,\n -1)",
    ):
        expected_node = Call("if", (expected.args[0], Num(1.0), Unary("-", Num(1.0))))
        assert parse_expression(text) == expected_node, text


def test_if_positions_are_unchanged_by_the_rewrite() -> None:
    text = "sma(if(close > open, close, open), 5) + if(True, 1, 2)"
    node = parse_expression(text)
    assert isinstance(node, Binary)
    assert isinstance(node.right, Call)
    assert node.right.name == "if"
    assert text[node.right.pos : node.right.end] == "if(True, 1, 2)"
    assert isinstance(node.left, Call)
    inner = node.left.args[0]
    assert isinstance(inner, Call)
    assert inner.name == "if"
    assert text[inner.pos : inner.end] == "if(close > open, close, open)"
    assert text[inner.args[2].pos : inner.args[2].end] == "open"


def test_nested_if() -> None:
    node = parse_expression("if(a > 1, if(b > 2, 1, 2), if(c > 3, 3, 4))")
    assert isinstance(node, Call)
    assert [arg.name for arg in node.args[1:] if isinstance(arg, Call)] == ["if", "if"]


@pytest.mark.parametrize(
    "text",
    [
        "1 if close > open else 2",
        "close if(close > open) else open",
        "if close > open: 1",
        "if",
        "if()if",
        "x.if(1, 2, 3)",
        "if(1, 2, 3).real",
        "if(1, 2, 3)(4)",
        "notif(close > open, 1, 2)",
        "elif(close > open, 1, 2)",
        "if_(close > open, 1, 2)",
        "IF(close > open, 1, 2)",
        "__(close > open, 1, 2)",
        "__ (close > open, 1, 2)",
        "__",
        "sma(__, 2)",
    ],
)
def test_if_look_alikes_are_rejected(text: str) -> None:
    error_of(text)


def test_conditional_expression_error_suggests_the_function_form() -> None:
    for text in ("1 if close > open else 2", "close if(close > open) else open"):
        assert "if(cond, a, b)" in error_of(text).message


# -------------------------------------------------------------------------------------------- limits


def test_length_limit() -> None:
    padded = "1" + " " * (MAX_LENGTH - 1)
    assert parse_expression(padded) == Num(1.0)
    error = error_of(padded + " ")
    assert "501 characters" in error.message
    assert error.position == MAX_LENGTH


def test_node_limit() -> None:
    def chain(operands: int) -> str:
        return "<".join(["1"] * operands)

    node = parse_expression(chain(MAX_NODES - 1))
    assert sum(1 for _ in walk(node)) == MAX_NODES
    error = error_of(chain(MAX_NODES))
    assert f"more than {MAX_NODES} elements" in error.message


def test_depth_limit() -> None:
    deepest = "-" * (MAX_DEPTH - 1) + "1"
    assert depth_of(parse_expression(deepest)) == MAX_DEPTH
    error = error_of("-" + deepest)
    assert f"more than {MAX_DEPTH} levels" in error.message
    assert error.position == MAX_DEPTH
    calls = "abs(" * MAX_DEPTH + "1" + ")" * MAX_DEPTH
    assert "levels deep" in error_of(calls).message


def test_parentheses_do_not_count_towards_depth_but_python_limits_them() -> None:
    assert parse_expression("(" * 50 + "1" + ")" * 50) == Num(1.0)
    error_of("(" * 240 + "1" + ")" * 240)


def test_empty_and_non_text_input() -> None:
    assert error_of("").message == "the expression is empty"
    assert error_of(" \n\t ").position == 0
    with pytest.raises(ExprError):
        parse_expression(None)  # type: ignore[arg-type]
    with pytest.raises(ExprError):
        parse_expression(b"close")  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------ hostile input

HOSTILE = [
    # code execution and introspection attempts
    "__import__('os').system('id')",
    "__import__(os)",
    "__import__",
    "__builtins__",
    "__debug__",
    "__class__",
    "().__class__.__bases__[0].__subclasses__()",
    "close.__class__",
    "close.real",
    "close.mean()",
    "sma.__call__(close, 5)",
    "sma(close, 5).__class__",
    "eval('1')",
    "eval(1)",
    "exec(1)",
    "compile(1)",
    "open('/etc/passwd')",
    "open(1)",
    "getattr(close, 1)",
    "globals()",
    "locals()",
    "vars()",
    "type(close)",
    "print(1)",
    "input()",
    "breakpoint()",
    "exit()",
    "__x",
    "__x__(1)",
    "a.__b",
    "_.__class__",
    # strings in every costume
    "'a'",
    '"a"',
    "'''a'''",
    "f'{close}'",
    "f\"{__import__('os')}\"",
    "b'a'",
    "r'a'",
    "`close`",
    "close + 'a'",
    "sma('close', 5)",
    # containers, subscripts, slices
    "close[0]",
    "close[-1]",
    "close[1:2]",
    "[1, 2]",
    "[]",
    "{1: 2}",
    "{1, 2}",
    "{}",
    "(1, 2)",
    "1, 2",
    "()",
    "sma(close, 5)[0]",
    # lambdas, comprehensions, generators
    "lambda: 1",
    "lambda x: x",
    "(lambda: 1)()",
    "[x for x in close]",
    "(x for x in close)",
    "{x for x in close}",
    "{x: x for x in close}",
    "sma(x for x in close)",
    "close for close in open",
    # argument forms
    "sma(*args)",
    "sma(**kwargs)",
    "sma(close, n=5)",
    "sma(x=close, n=5)",
    "sma(close, *[5])",
    "sma(close, 5)(1)",
    "(sma)(close, 5)(1)",
    "sma()()",
    "1()",
    "1(2)",
    "True()",
    "(1 + 2)(3)",
    "close()",
    "close(1)",
    "Sma(close, 5)",
    "SMA(close, 5)",
    "moving_average(close, 5)",
    # statements and other keywords
    "a = 1",
    "a == 1; b",
    "(a := 1)",
    "a := 1",
    "import os",
    "from os import system",
    "1; import os",
    "close\nimport os",
    "del close",
    "pass",
    "return 1",
    "yield 1",
    "(yield)",
    "yield from close",
    "await close",
    "async def f(): pass",
    "def f(): pass",
    "class A: pass",
    "raise close",
    "assert close",
    "global close",
    "while 1: pass",
    "for x in y: pass",
    "with a: pass",
    "try: pass",
    "match x:",
    "else",
    "for",
    "not",
    "and",
    "or",
    "in",
    "is",
    "None",
    "...",
    "close if",
    # unsupported operators
    "x @ y",
    "x // y",
    "x << 1",
    "x >> 1",
    "x & y",
    "x | y",
    "x ^ y",
    "~x",
    "x is y",
    "x is not y",
    "x in y",
    "x not in y",
    "x <> y",
    "x === y",
    "x ! y",
    "!x",
    "x && y",
    "x || y",
    "x ? 1 : 2",
    "x++",
    "x += 1",
    "x -> y",
    "$x",
    "x; y",
    "# comment",
    "1 # comment",
    "x \\\n y",
    # numbers that are not plain decimals
    "1j",
    "1.5j",
    "0x10",
    "0b101",
    "0o17",
    "0X10",
    "1e999",
    "1e",
    "1e+",
    "1..2",
    "1.2.3",
    "1__0",
    "1_",
    "007",
    "10if",
    "1if close else 2",
    "1and 2",
    "1or 2",
    "1.real",
    "1 .real",
    "9" * 400,
    "1" + "0" * 309,
    # malformed syntax
    "(",
    ")",
    "sma(close,",
    "sma(close 5)",
    "sma(,)",
    "sma(close,,5)",
    "1 +",
    "* 2",
    "1 2",
    "close open",
    "close > > open",
    "--",
    "((1)",
    "(1))",
    ",",
    ".",
    "==",
    # control characters, unicode look-alikes and friends
    "\x00",
    "close\x00",
    "close\x0c+ 1",
    "close\x0b+ 1",
    "clоse",  # Cyrillic о
    "ｓｍａ(close, 5)",  # full-width letters
    "sma（close, 5）",  # full-width parentheses
    "close\u00a0+ 1",  # non-breaking space
    "close\u200b+ 1",  # zero-width space
    "close\u2028+ 1",  # line separator
    "close − 1",  # typographic minus
    "close × 2",
    "ª",
    "²",
    "x = ①",
    "\ud800",
]


@pytest.mark.parametrize("text", HOSTILE, ids=[repr(text)[:40] for text in HOSTILE])
def test_hostile_input_is_rejected_with_an_expr_error(text: str) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        error = error_of(text)
    assert error.message
    assert error.position is None or 0 <= error.position <= len(text)
    assert str(error).startswith(error.message)


@pytest.mark.parametrize(
    ("text", "fragment", "position"),
    [
        ("close[1]", "use lag(x, n)", 5),
        ("sma('close', 5)", "text values", 4),
        ("close.shift(1)", "methods and qualified names", 0),
        ("close.real", "attribute access", 0),
        ("sma(close, n=5)", "keyword arguments are not supported: pass 'n' by position, as in sma(x, n)", 11),
        ("smaa(close, 5)", "unknown function 'smaa'; did you mean 'sma'", 0),
        ("1 + EMA(close, 5)", "unknown function 'EMA'; did you mean 'ema'", 4),
        ("foo(1)", "unknown function 'foo'", 0),
        ("close // 2", "'//' is not supported", 5),
        ("close ^ 2", "write x ** n", 6),
        ("a & b", "and / or / not", 2),
        ("x is y", "'is' is not supported", 1),
        ("x in y", "'in' is not supported", 1),
        ("a < b in c", "'in' is not supported", 5),
        ("lambda: 1", "':' is not supported", 6),
        ("0x10", "malformed number '0x10'", 0),
        ("close > 10if", "malformed number '10if'", 8),
        ("(1, 2)", "tuples are not supported", 0),
        ("None", "None is not a value", 0),
        ("__import__", "must not start with '__'", 0),
        ("sma(close, 5", "syntax error", 3),
        ("close = 1", "compare with '=='", 6),
        ("1 +", "syntax error", 3),
        ("clоse", "unexpected character 'о'", 2),
        ("a ? b", "write if(cond, a, b)", 2),
        ("sma(*close)", "starred arguments", 4),
        ("1e999", "the number is too large", 0),
    ],
)
def test_error_messages_and_positions(text: str, fragment: str, position: int) -> None:
    error = error_of(text)
    assert fragment in error.message
    assert error.position == position
    assert f"(at position {position})" in str(error)


def test_nothing_is_executed_or_looked_up() -> None:
    """Names are data: a function name without a call and a builtin name are just names."""
    assert parse_expression("sma") == Name("sma")
    assert parse_expression("print") == Name("print")
    assert parse_expression("_private") == Name("_private")


# -------------------------------------------------------------------------------------- properties

_TOKENS = [
    "close", "open", "x", "fast", "sma", "ema", "if", "max", "lag", "crossover", "True", "False", "not", "and",
    "or", "else", "in", "is", "lambda", "(", ")", ",", "+", "-", "*", "/", "%", "**", "//", "<", "<=", ">", ">=",
    "==", "!=", "=", "1", "20", "0.5", "1e3", ".", ":", "[", "]", "'", "__", " ", "\n",
]  # fmt: skip


@settings(max_examples=400, deadline=None, derandomize=True, database=None)
@given(st.one_of(st.lists(st.sampled_from(_TOKENS), max_size=40).map(" ".join), st.text(max_size=60)))
def test_any_text_either_parses_within_limits_or_raises_expr_error(text: str) -> None:
    try:
        node = parse_expression(text)
    except ExprError as error:
        assert error.position is None or 0 <= error.position <= len(text)
        return
    nodes = list(walk(node))
    assert len(nodes) <= MAX_NODES
    assert depth_of(node) <= MAX_DEPTH
    assert all(0 <= n.pos <= n.end <= len(text) for n in nodes)
    assert parse_expression(unparse(node)) == node


_numbers = st.one_of(
    st.integers(0, 10**6).map(float),
    st.floats(min_value=0.0, max_value=1e12, allow_nan=False, allow_infinity=False),
    st.sampled_from([1e-7, 2.5e20, 1e300, 0.1, 5e-324]),
)
_leaves = st.one_of(
    _numbers.map(Num),
    st.booleans().map(Bool),
    st.sampled_from(["close", "open", "x", "fast", "_y1"]).map(Name),
)


def _branches(inner: st.SearchStrategy[Node]) -> st.SearchStrategy[Node]:
    return st.one_of(
        st.builds(Unary, st.sampled_from(["-", "+", "not"]), inner),
        st.builds(Binary, st.sampled_from(["+", "-", "*", "/", "%", "**"]), inner, inner),
        st.integers(2, 3).flatmap(
            lambda count: st.builds(
                Compare,
                st.lists(
                    st.sampled_from(["<", "<=", ">", ">=", "==", "!="]), min_size=count - 1, max_size=count - 1
                ).map(tuple),
                st.lists(inner, min_size=count, max_size=count).map(tuple),
            )
        ),
        st.builds(BoolOp, st.sampled_from(["and", "or"]), st.lists(inner, min_size=2, max_size=3).map(tuple)),
        st.builds(Call, st.sampled_from(["sma", "if", "max", "true_range"]), st.lists(inner, max_size=3).map(tuple)),
    )


@settings(max_examples=300, deadline=None, derandomize=True, database=None)
@given(st.recursive(_leaves, _branches, max_leaves=12))
def test_unparse_round_trips(node: Node) -> None:
    text = unparse(node)
    if len(text) > MAX_LENGTH or depth_of(node) > MAX_DEPTH:
        return
    assert parse_expression(text) == node
    assert unparse(parse_expression(text)) == text
