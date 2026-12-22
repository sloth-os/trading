"""The demo provider's brains as pure functions of the request."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.ai.agents import FinishArgs, JournalArgs
from app.ai.analyst import AnalysisSignal, review_signal
from app.ai.context import TradePermission
from app.ai.demo_handlers import (
    agent_brain,
    analysis_brain,
    copilot_brain,
    register_demo_brains,
    strategy_brain,
    summary_brain,
    unregister_demo_brains,
)
from app.ai.prompts import agent_system_prompt, copilot_system_prompt
from app.ai.tools import tools_for
from app.ai.tools.base import ToolDef
from app.llm.demo import DEMO_LABEL, demo_handler_names
from app.llm.structured import schema_violations
from app.llm.types import LLMRequest, Message, TextPart, ToolCallPart, ToolResultPart, ToolSpec
from app.quant.spec import StrategySpec
from app.quant.validate import validate_spec


async def _noop(_ctx: Any, _args: Any) -> dict[str, Any]:
    return {}


COPILOT_TOOLS = [tool.spec() for tool in tools_for("copilot", permission=TradePermission.PROPOSE)]
AGENT_TOOLS = [
    tool.spec()
    for tool in tools_for(
        "agent",
        permission=TradePermission.EXECUTE,
        extra=(
            ToolDef("write_journal", "Save a note.", JournalArgs, _noop, "agent", effect="write"),
            ToolDef("finish_run", "Report and end the run.", FinishArgs, _noop, "agent", effect="write"),
        ),
    )
]


def _calls(reply: Any, tools: list[ToolSpec]) -> dict[str, dict[str, Any]]:
    """The reply's tool calls by name, each checked against the tool's schema as the tool loop does."""
    specs = {tool.name: tool for tool in tools}
    found: dict[str, dict[str, Any]] = {}
    for name, args in reply.tool_calls:
        assert schema_violations(specs[name].input_schema, dict(args)) == [], (name, args)
        found[name] = dict(args)
    return found


def _strategy(prompt: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    text = "Request:\n" + prompt
    if spec is not None:
        text += (
            "\n\nCurrent spec (change it as requested, keep everything else):\n```json\n" + json.dumps(spec) + "\n```"
        )
    reply = strategy_brain(LLMRequest(messages=[Message.user(text)], system="[feature: strategy]"))
    assert reply is not None
    draft: dict[str, Any] = reply.data
    return draft


@pytest.mark.parametrize(
    ("prompt", "name"),
    [
        ("a golden cross strategy", "SMA crossover"),
        ("buy oversold stocks, classic mean reversion", "RSI mean reversion"),
        ("trade Bollinger band extremes", "Bollinger band reversion"),
        ("Donchian channel breakout like the turtles", "Donchian breakout with ATR stop"),
        ("MACD signal line crosses", "MACD trend"),
        ("dual momentum rotation", "Dual momentum rotation"),
        ("a 60/40 portfolio", "60/40 portfolio"),
        ("rotate into low volatility sectors", "Low-volatility rotation"),
        ("something I cannot describe", "SMA crossover"),
    ],
)
def test_the_strategy_brain_maps_phrases_to_valid_templates(prompt: str, name: str) -> None:
    draft = _strategy(prompt)
    spec = StrategySpec.model_validate(draft["spec"])
    assert spec.name == name
    assert [issue for issue in validate_spec(draft["spec"]) if issue.level == "error"] == []
    assert DEMO_LABEL in draft["explanation"] and draft["caveats"]


def test_the_strategy_brain_adjusts_parameters_symbols_and_edits() -> None:
    spec = _strategy("SMA cross 300 and 30 on BTC-USD, AAPL with a 4% trailing stop")["spec"]
    assert (spec["params"]["fast"]["value"], spec["params"]["slow"]["value"]) == (30, 300)
    assert spec["params"]["slow"]["max"] == 300 and spec["universe"] == ["BTC-USD", "AAPL"]
    assert spec["risk"]["trailing_stop_pct"] == 0.04 and "stop_loss_pct" not in spec["risk"]
    assert spec["sizing"]["max_positions"] == 2 and spec["sizing"]["value"] == 0.5
    StrategySpec.model_validate(spec)

    edited = _strategy("widen the stop, take profit at 25% and drop AAPL", spec)
    assert edited["spec"]["risk"]["trailing_stop_pct"] == 0.056 and edited["spec"]["risk"]["take_profit_pct"] == 0.25
    assert edited["spec"]["universe"] == ["BTC-USD"]
    StrategySpec.model_validate(edited["spec"])
    untouched = _strategy("make it better somehow", spec)
    assert untouched["spec"] == spec and "nothing changed" in untouched["caveats"][0]

    # A repair round falls back to the plain template.
    request = LLMRequest(
        messages=[Message.user("Request:\nSMA cross"), Message.assistant("{}"), Message.user("Fix: universe unknown")],
        system="[feature: strategy]",
    )
    repaired = strategy_brain(request)
    assert repaired is not None and repaired.data["spec"]["universe"][0] == "AAPL"


def _pack(trend: str, momentum: str, quarter: float, above_200: bool) -> str:
    pack = {
        "as_of": "2024-06-03T20:00:00+00:00",
        "horizon": {"name": "swing"},
        "instrument": {"symbol": "AAA"},
        "quote": {"price": 100.0},
        "prices": {
            "last_close": 100.0,
            "returns": {"1m": 0.02, "3m": quarter, "1y": 0.2},
            "high_52w": 110.0,
            "low_52w": 70.0,
        },
        "technicals": {
            "values": {"sma_50": 95.0, "sma_200": 88.0},
            "flags": {"trend": trend, "momentum": momentum, "above_sma_200": above_200, "rsi_state": "neutral"},
        },
        "data_notes": ["No recent headlines are available."],
    }
    return "Analyse AAA.\n\n<data_pack>\n" + json.dumps(pack, separators=(",", ":")) + "\n</data_pack>"


@pytest.mark.parametrize(
    ("trend", "momentum", "quarter", "above", "rating", "action"),
    [
        ("uptrend", "positive", 0.12, True, "strong_buy", "buy"),
        ("downtrend", "negative", -0.15, False, "strong_sell", "sell"),
        ("mixed", "positive", -0.01, True, "hold", "hold"),
    ],
)
def test_the_analyst_brain_reads_the_data_pack(
    trend: str, momentum: str, quarter: float, above: bool, rating: str, action: str
) -> None:
    reply = analysis_brain(LLMRequest(messages=[Message.user(_pack(trend, momentum, quarter, above))]))
    assert reply is not None
    signal = AnalysisSignal.model_validate(reply.data)
    assert signal.rating == rating and signal.plan is not None and signal.plan.action == action
    assert DEMO_LABEL in signal.thesis and DEMO_LABEL in signal.report_markdown
    assert "(as of Jun 3, 2024, 20:00 UTC)" in signal.report_markdown
    assert signal.key_levels.support == [95.0, 88.0, 70.0] and signal.key_levels.resistance == [110.0]
    # The platform's own range checks accept the levels and the plan as they are.
    assert review_signal(signal, 100.0) == signal
    assert analysis_brain(LLMRequest(messages=[Message.user("no pack here")])) is None


def _turn(text: str, **context: Any) -> Message:
    block = {"world": {"id": 1, "kind": "live"}, "account_id": 7, "symbol": None, "trade_permission": "propose"}
    block.update(context)
    header = "<context>\nWhat the user is looking at:\n" + json.dumps(block) + "\n</context>\n\n"
    return Message(role="user", parts=[TextPart(header), TextPart(text)])


def _chat(*messages: Message, tools: list[ToolSpec] | None = None) -> Any:
    request = LLMRequest(
        messages=list(messages), system=copilot_system_prompt(), tools=COPILOT_TOOLS if tools is None else tools
    )
    reply = copilot_brain(request)
    assert reply is not None
    return reply


def test_the_copilot_brain_looks_things_up_and_prepares_orders() -> None:
    calls = _calls(_chat(_turn("What is the news on MSFT and how is my portfolio?")), COPILOT_TOOLS)
    assert calls["get_quotes"]["symbols"] == ["MSFT"] and calls["get_news"]["symbol"] == "MSFT"
    assert set(calls) == {"get_quotes", "get_price_history", "get_news", "get_account"}
    # Without a bound account the brain asks which accounts exist; the selected symbol stands in for "it".
    assert set(_calls(_chat(_turn("Show my positions", account_id=None)), COPILOT_TOOLS)) == {"list_accounts"}
    assert _calls(_chat(_turn("How is it doing?", symbol="NVDA")), COPILOT_TOOLS)["get_quotes"]["symbols"] == ["NVDA"]

    order = _calls(_chat(_turn("Please buy 10 AAPL")), COPILOT_TOOLS)["place_order"]
    assert (order["symbol"], order["side"], order["quantity"], order["notional"]) == ("AAPL", "buy", 10.0, None)
    limit = _calls(_chat(_turn("sell 3 BTC-USD with a limit of 64000.5")), COPILOT_TOOLS)["place_order"]
    assert (limit["symbol"], limit["side"], limit["quantity"]) == ("BTC-USD", "sell", 3.0)
    assert (limit["order_type"], limit["limit_price"]) == ("limit", 64000.5)
    money = _calls(_chat(_turn("buy $2,500 of SPY")), COPILOT_TOOLS)["place_order"]
    assert (money["notional"], money["quantity"]) == (2500.0, None)
    assert _calls(_chat(_turn("close my TSLA position")), COPILOT_TOOLS)["close_position"]["symbol"] == "TSLA"
    for vague in ("buy something nice", "buy AAPL"):
        reply = _chat(_turn(vague))
        assert not reply.tool_calls and DEMO_LABEL in reply.text
    assert not _chat(_turn("Tell me a joke")).tool_calls
    assert not _chat(_turn("How is AAPL?"), tools=[]).tool_calls

    asked = Message(role="assistant", parts=[ToolCallPart(id="c1", name="place_order", args=order)])
    answered = Message.tool_results(
        [ToolResultPart("c1", "place_order", json.dumps({"result": "proposal_created", "proposal_id": 4}))]
    )
    summary = _chat(_turn("Please buy 10 AAPL"), asked, answered)
    assert not summary.tool_calls and "proposal #4" in summary.text and "waits for your approval" in summary.text


def _snapshot(**changes: Any) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "as_of": "2024-06-03T20:00:00Z",
        "account": {
            "cash": "8000.00",
            "positions": [{"symbol": "CCC", "qty": "20"}],
            "open_orders": [],
        },
        "universe": [
            {"symbol": "AAA", "price": 50.0, "change_1d": 0.01, "change_5d": 0.02, "change_1m": 0.05},
            {"symbol": "BBB", "price": 20.0, "change_1d": 0.02, "change_5d": 0.04, "change_1m": 0.11},
            {"symbol": "CCC", "price": 100.0, "change_1d": -0.01, "change_5d": -0.03, "change_1m": -0.08},
        ],
        "risk_headroom": {
            "max_order_notional": "1,000.00",
            "max_position_value": "2,500.00",
            "orders_left_this_run": 5,
            "allowed_symbols": ["AAA", "BBB", "CCC"],
        },
    }
    snapshot.update(changes)
    return snapshot


def _agent(snapshot: dict[str, Any], *later: Message) -> Any:
    first = Message.user("Review.\n\n<snapshot>\n" + json.dumps(snapshot, separators=(",", ":")) + "\n</snapshot>")
    reply = agent_brain(
        LLMRequest(messages=[first, *later], system=agent_system_prompt("Be careful."), tools=AGENT_TOOLS)
    )
    assert reply is not None
    return reply


def test_the_agent_brain_follows_momentum_inside_the_limits_and_reports() -> None:
    plan = _agent(_snapshot())
    assert [name for name, _args in plan.tool_calls] == ["close_position", "place_order"]
    calls = _calls(plan, AGENT_TOOLS)
    assert calls["close_position"]["symbol"] == "CCC"
    # The strongest symbol, sized to 90 % of the order limit: 45 shares of 20 = 900 of at most 1,000.
    assert (calls["place_order"]["symbol"], calls["place_order"]["quantity"]) == ("BBB", 45)

    one_left = _snapshot(risk_headroom={**_snapshot()["risk_headroom"], "orders_left_this_run": 1})
    assert [name for name, _args in _agent(one_left).tool_calls] == ["close_position"]
    restricted = _snapshot(risk_headroom={**_snapshot()["risk_headroom"], "allowed_symbols": ["AAA", "CCC"]})
    assert _calls(_agent(restricted), AGENT_TOOLS)["place_order"]["symbol"] == "AAA"

    # Nothing to do: the brain goes straight to its journal and report.
    falling = [{**row, "change_1m": -0.02} for row in _snapshot()["universe"]]
    idle = _agent(_snapshot(universe=falling, account={"cash": "8000.00", "positions": [], "open_orders": []}))
    report = _calls(idle, AGENT_TOOLS)
    assert set(report) == {"write_journal", "finish_run"} and DEMO_LABEL in report["finish_run"]["summary"]
    assert report["write_journal"]["note"].startswith("Jun 3, 2024, 20:00 UTC: 0 of 3 universe symbols")
    assert report["finish_run"]["market_view"] == "0 of 3 universe symbols have positive momentum."

    # After the trade round it reports what the platform answered, refusals included.
    asked = Message(role="assistant", parts=[ToolCallPart(id="c1", name="place_order", args=calls["place_order"])])
    refused = Message.tool_results(
        [
            ToolResultPart(
                "c1",
                "place_order",
                json.dumps({"error": {"code": "risk_limit", "message": "The order is too large."}}),
                is_error=True,
            )
        ]
    )
    closing = _calls(_agent(_snapshot(), asked, refused), AGENT_TOOLS)
    assert "refused: The order is too large." in closing["finish_run"]["actions"][0]
    done = Message(role="assistant", parts=[ToolCallPart(id="c2", name="finish_run", args=closing["finish_run"])])
    final = _agent(_snapshot(), asked, refused, done, Message.tool_results([ToolResultPart("c2", "finish_run", "{}")]))
    assert not final.tool_calls and DEMO_LABEL in final.text


def test_the_summary_brain_and_registration() -> None:
    transcript = "<transcript>\nUser: How is AAA?\nCopilot: Fine.\nUser: Buy 5 AAA\n</transcript>"
    reply = summary_brain(LLMRequest(messages=[Message.user(transcript)]))
    assert reply is not None and "How is AAA? | Buy 5 AAA" in reply.text and DEMO_LABEL in reply.text
    names = {"strategy", "analysis", "chat", "agent", "chat_summary"}
    unregister_demo_brains()
    assert not names & set(demo_handler_names())
    register_demo_brains()
    assert names <= set(demo_handler_names())
    unregister_demo_brains()
