"""Every reason that the simulator gives for what happens to an order has plain words in the web client."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import app
from app.engine.types import RejectReason

APP = Path(app.__file__).parent
TICKET = Path(__file__).resolve().parents[4] / "frontend/src/features/trade/ticket.ts"

#: Reasons that no timeline shows: why an order was filled, which stands beside the price and the quantity of the fill
#: only in the books, and the mark of an order that is taken out of a copy of the books to try its replacement.
NOT_SHOWN = {"market", "market_open", "limit", "limit_gap", "replaced"}


def words(name: str) -> set[str]:
    """The reasons that a table of texts in the client's source explains."""
    table = re.search(
        rf"export const {name}: Record<string, string> = \{{\n(.*?)\n\}}", TICKET.read_text("utf-8"), re.S
    )
    assert table is not None, f"{name} is not in {TICKET.name}"
    return {key for key, text in re.findall(r"^  (\w+): '(.*)',$", table[1], re.M) if text}


def texts(node: ast.expr) -> set[str]:
    """The texts that an expression in the source can stand for, as far as they can be read there."""
    match node:
        case ast.Constant(value=str(text)):
            return {text}
        case ast.Attribute(value=ast.Attribute(value=ast.Name(id="RejectReason"), attr=name)):
            return {RejectReason[name].value}
        case ast.IfExp(body=one, orelse=other):
            return texts(one) | texts(other)
        case ast.BoolOp(values=several):
            return set().union(*map(texts, several))
        case ast.BinOp(left=first, right=second):
            return {start + end for start in texts(first) for end in texts(second)}
    return set()


def reasons_in_timelines() -> set[str]:
    """What the engine and the services give as the reason of an order's event."""
    found = {"user"}  # what a cancellation says unless it is told otherwise
    for path in (*(APP / "engine").glob("*.py"), *(APP / "sim").glob("*.py")):
        for call in ast.walk(ast.parse(path.read_text("utf-8"))):
            if not isinstance(call, ast.Call):
                continue
            given = [keyword.value for keyword in call.keywords if keyword.arg == "reason"]
            if isinstance(call.func, ast.Name) and call.func.id == "_cancel":
                given.append(call.args[4])
            found |= set().union(*map(texts, given))
    return found - NOT_SHOWN


def test_the_ticket_explains_every_refusal_of_an_order() -> None:
    assert words("REJECT_HINTS") == {reason.value for reason in RejectReason}


def test_the_timeline_of_an_order_explains_every_reason() -> None:
    reasons = reasons_in_timelines()
    # Of the engine, of the engine by a name of its own, put together from two parts, and of a service.
    assert {"stop_gap", "insufficient_funds", "parent_expired", "automation_stopped"} <= reasons
    assert words("EVENT_REASONS") == reasons
