"""Brains of the demo provider for the AI features.

The demo provider (``protocol = "demo"``, :mod:`app.llm.demo`) answers every request without a key and
without leaving the process. :func:`register_demo_brains` gives it one deterministic responder per
feature, selected by the ``[feature: <name>]`` line of the system prompt:

* ``strategy``: maps phrases of the request (moving average crossover, RSI, breakout, momentum rotation
  and so on) to a strategy template and adjusts its parameters and symbols; edits a current spec;
* ``analysis``: reads the data pack and derives the signal by fixed rules;
* ``chat``: the copilot: answers with the read tools and prepares an order when asked to trade;
* ``agent``: a momentum routine over the context snapshot that uses the real trade tools inside the limits;
* ``chat_summary``: the rolling summary of a long conversation.

Every brain is a pure function of the request (no clock, no randomness, no I/O) and labels what it
writes as demo output. The brains read only what the platform put into the request; they exercise the
true control flow: tools, proposals, risk limits, validation and repair.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final

from app.ai.copilot import SUMMARY_FEATURE
from app.ai.prompts.analysis import FEATURE as ANALYSIS_FEATURE
from app.ai.prompts.assistant import AGENT_FEATURE, COPILOT_FEATURE
from app.ai.prompts.strategy import FEATURE as STRATEGY_FEATURE
from app.llm.demo import (
    DEMO_LABEL,
    DemoReply,
    mentioned_symbols,
    register_demo_handler,
    unregister_demo_handler,
)
from app.llm.types import LLMRequest, Message, TextPart, ToolCallPart, ToolResultPart
from app.quant.templates import get_template

__all__ = [
    "agent_brain",
    "analysis_brain",
    "copilot_brain",
    "register_demo_brains",
    "strategy_brain",
    "summary_brain",
    "unregister_demo_brains",
]

ToolCall = tuple[str, Mapping[str, Any]]

_NOTE: Final = f"**{DEMO_LABEL}.**"
_ADVICE: Final = "Connect your own model in Settings → Model providers for real answers."
_PAIR_SYMBOL: Final = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,6}-[A-Z0-9]{2,6})(?![A-Za-z0-9])")
_NUMBER: Final = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.]|\s*%)")
_PERCENT: Final = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent)")
_JSON_BLOCK: Final = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
_TAGGED: Final = "<{tag}>\n(.*)\n</{tag}>"
_MAX_STRATEGY_SYMBOLS: Final = 10


# --------------------------------------------------------------------------------------------------
# Reading the request
# --------------------------------------------------------------------------------------------------


def _symbols_in(text: str, *, limit: int) -> list[str]:
    """Ticker-like words of ``text`` in order, hyphenated symbols (``BTC-USD``, ``SYN-ALFA``) included."""
    found: list[tuple[int, str]] = [(match.start(1), match.group(1)) for match in _PAIR_SYMBOL.finditer(text)]
    plain = _PAIR_SYMBOL.sub(" ", text)
    for symbol in mentioned_symbols(plain, limit=limit):
        found.append((text.find(symbol), symbol))
    ordered = [symbol for _position, symbol in sorted(found)]
    return list(dict.fromkeys(ordered))[:limit]


def _tagged(text: str, tag: str) -> dict[str, Any]:
    """The JSON object inside ``<tag> … </tag>``; empty when there is none."""
    match = re.search(_TAGGED.format(tag=tag), text, re.DOTALL)
    if match is None:
        return {}
    try:
        value = json.loads(match.group(1).strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {}
    return value if isinstance(value, dict) else {}


def _section(data: Mapping[str, Any], key: str) -> dict[str, Any]:
    """A nested object of ``data``; empty when it is missing or not an object."""
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def _last_user(messages: Sequence[Message]) -> Message | None:
    return next((message for message in reversed(messages) if message.role == "user"), None)


def _call(request: LLMRequest, name: str, **arguments: Any) -> ToolCall | None:
    """A call of an offered tool with every declared property present (unset ones are ``null``)."""
    spec = next((tool for tool in request.tools if tool.name == name), None)
    if spec is None:
        return None
    properties = spec.input_schema.get("properties")
    names = list(properties) if isinstance(properties, Mapping) else list(arguments)
    return name, {key: arguments.get(key) for key in names}


def _calls(*candidates: ToolCall | None) -> list[ToolCall]:
    return [candidate for candidate in candidates if candidate is not None]


def _tools_off(request: LLMRequest) -> bool:
    return not request.tools or request.tool_choice == "none"


def _result_lines(messages: Sequence[Message]) -> list[str]:
    """One line per tool result of the last message, naming the call it answers."""
    calls: dict[str, ToolCallPart] = {}
    if len(messages) >= 2 and messages[-2].role == "assistant":
        calls = {call.id: call for call in messages[-2].tool_calls}
    lines: list[str] = []
    for part in messages[-1].parts:
        if isinstance(part, ToolResultPart):
            call = calls.get(part.tool_call_id)
            lines.append(f"- **{part.name}**{_subject(call)}: {_describe(part)}")
    return lines


def _subject(call: ToolCallPart | None) -> str:
    if call is None:
        return ""
    target = call.args.get("symbol") or call.args.get("symbols")
    if isinstance(target, list):
        target = ", ".join(str(item) for item in target)
    return f" ({target})" if target else ""


def _describe(part: ToolResultPart) -> str:
    try:
        value = json.loads(part.content)
    except ValueError:
        return " ".join(part.content.split())[:200] or "no content"
    if not isinstance(value, dict):
        return str(value)[:200]
    error = value.get("error")
    if isinstance(error, dict):
        return f"refused: {error.get('message', 'failed')}"
    if value.get("result") == "proposal_created":
        return f"trade proposal #{value.get('proposal_id')} created. Nothing was traded: it waits for your approval."
    if value.get("result") == "order_submitted":
        order = _section(value, "order")
        return f"order #{order.get('order_id')} submitted ({order.get('side')} {order.get('symbol')})."
    shown: list[str] = []
    for key, item in value.items():
        if key in ("as_of", "world_id", "source", "truncated"):
            continue
        if isinstance(item, list):
            shown.append(f"{key}: {_rows(item)}")
        elif isinstance(item, dict):
            scalars = [f"{name} {entry}" for name, entry in item.items() if not isinstance(entry, (dict, list))]
            shown.append(f"{key}: {', '.join(scalars[:5]) or f'{len(item)} fields'}")
        else:
            shown.append(f"{key} {item}")
        if len(shown) == 5:
            break
    return "; ".join(shown)[:600] or "no data"


def _moment(value: Any) -> str:
    """An ISO timestamp the way the web client writes times: "Mar 1, 2024, 21:00 UTC"."""
    try:
        moment = datetime.fromisoformat(str(value)).astimezone(UTC)
    except ValueError:
        return "an unknown time"
    return f"{moment:%b} {moment.day}, {moment:%Y, %H:%M} UTC"


def _rows(items: list[Any]) -> str:
    """A short rendering of a list result: quote-like rows are spelled out, others counted."""
    rows = [item for item in items if isinstance(item, dict) and "symbol" in item and "price" in item]
    if rows and len(rows) == len(items):
        return ", ".join(f"{row['symbol']} {row['price']}" for row in rows[:8])
    return "1 row" if len(items) == 1 else f"{len(items)} rows"


# --------------------------------------------------------------------------------------------------
# Strategy builder
# --------------------------------------------------------------------------------------------------

#: Phrase patterns in priority order and the template each selects.
_TEMPLATE_PHRASES: Final[tuple[tuple[str, str], ...]] = (
    (r"60\s*/\s*40|sixty.forty|balanced portfolio|fixed allocation", "sixty_forty"),
    (r"low.vol", "low_volatility_rotation"),
    (r"rotation|dual momentum|relative strength|relative momentum|momentum", "dual_momentum"),
    (r"bollinger|band", "bollinger_reversion"),
    (r"\brsi\b|oversold|mean.reversion|buy the dip|pullback", "rsi_mean_reversion"),
    (r"breakout|donchian|channel|new high|turtle", "donchian_breakout"),
    (r"macd", "macd_trend"),
    (r"moving average|\bsma\b|\bema\b|\bma\b|crossover|golden cross|trend", "sma_crossover"),
)
_DEFAULT_TEMPLATE: Final = "sma_crossover"


def _template_spec(key: str) -> dict[str, Any]:
    spec: dict[str, Any] = get_template(key).spec.model_dump(mode="json", exclude_none=True)
    return spec


def _set_param(spec: dict[str, Any], name: str, value: float) -> None:
    """Set a parameter's value, widening its search range when the value lies outside it."""
    parameter = spec.get("params", {}).get(name)
    if not isinstance(parameter, dict):
        return
    if parameter.get("type") == "int":
        value = float(round(value))
    parameter["value"] = value
    if parameter.get("min") is not None:
        parameter["min"] = min(float(parameter["min"]), value)
    if parameter.get("max") is not None:
        parameter["max"] = max(float(parameter["max"]), value)


def _numbers(text: str, low: float, high: float) -> list[float]:
    """Plain numbers of ``text`` within ``[low, high]`` (percentages and parts of words excluded)."""
    values = [float(match.group(1)) for match in _NUMBER.finditer(text)]
    return [value for value in values if low <= value <= high]


def _adjust_params(key: str, spec: dict[str, Any], prompt: str) -> list[str]:
    """Read lengths and levels from the request; returns the assumptions made."""
    assumptions: list[str] = []
    lengths = sorted(set(_numbers(prompt, 2, 400)))
    if key == "sma_crossover" and lengths:
        if len(lengths) >= 2:
            _set_param(spec, "fast", lengths[0])
            _set_param(spec, "slow", lengths[-1])
        elif lengths[0] >= 50:
            _set_param(spec, "slow", lengths[0])
        else:
            _set_param(spec, "fast", lengths[0])
        params = spec["params"]
        if params["fast"]["value"] >= params["slow"]["value"]:
            _set_param(spec, "slow", params["fast"]["value"] * 4)
        assumptions.append(
            f"Averages of {params['fast']['value']:g} and {params['slow']['value']:g} bars, read from your request."
        )
    elif key == "rsi_mean_reversion":
        length = re.search(r"(\d+)[- ]?(?:day|bar|period)s?\s+rsi|rsi\s*\(?\s*(\d+)", prompt, re.IGNORECASE)
        if length is not None:
            _set_param(spec, "rsi_len", float(length.group(1) or length.group(2)))
        below = re.search(r"(?:below|under|<)\s*(\d+)", prompt, re.IGNORECASE)
        if below is not None and 5 <= float(below.group(1)) <= 50:
            _set_param(spec, "oversold", float(below.group(1)))
        above = re.search(r"(?:above|over|>)\s*(\d+)", prompt, re.IGNORECASE)
        if above is not None and 40 <= float(above.group(1)) <= 95:
            _set_param(spec, "exit_level", float(above.group(1)))
        params = spec["params"]
        assumptions.append(
            f"RSI({params['rsi_len']['value']:g}) below {params['oversold']['value']:g} is treated as oversold."
        )
    elif key == "donchian_breakout" and lengths:
        _set_param(spec, "entry_len", lengths[-1])
        if len(lengths) >= 2:
            _set_param(spec, "exit_len", lengths[0])
        params = spec["params"]
        if params["exit_len"]["value"] >= params["entry_len"]["value"]:
            _set_param(spec, "exit_len", max(2.0, params["entry_len"]["value"] // 2))
        assumptions.append(f"Breakout above the {params['entry_len']['value']:g}-bar high.")
    elif key == "dual_momentum" and lengths:
        _set_param(spec, "lookback", lengths[-1])
        assumptions.append(f"Momentum is measured over {spec['params']['lookback']['value']:g} bars.")
    return assumptions


def _apply_stop(spec: dict[str, Any], prompt: str) -> str | None:
    """A stop given as a percentage ("stop 5%") replaces the template's stop."""
    match = re.search(r"stop(?:[- ]loss)?[^.,;\d%]{0,12}?(\d+(?:\.\d+)?)\s*(?:%|percent)", prompt, re.IGNORECASE)
    if match is None:
        match = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent)\s+(?:trailing\s+)?stop", prompt, re.IGNORECASE)
    if match is None or spec.get("mode") == "rebalance":
        return None
    fraction = min(max(float(match.group(1)) / 100.0, 0.005), 0.9)
    risk = dict(spec.get("risk") or {})
    for name in ("stop_loss_pct", "trailing_stop_pct", "atr_stop_multiple"):
        risk.pop(name, None)
    trailing = re.search(r"trailing", prompt, re.IGNORECASE) is not None
    risk["trailing_stop_pct" if trailing else "stop_loss_pct"] = round(fraction, 4)
    spec["risk"] = risk
    return f"A {'trailing ' if trailing else ''}stop of {fraction:.1%} per position, as requested."


def _apply_symbols(key: str, spec: dict[str, Any], symbols: list[str]) -> None:
    if not symbols:
        return
    if key == "sixty_forty":
        if len(symbols) == 2:
            spec["universe"] = symbols
            spec["rebalance"]["weights"] = {symbols[0]: 0.6, symbols[1]: 0.4}
        return
    spec["universe"] = symbols
    if spec.get("mode") == "rebalance":
        rebalance = spec.get("rebalance") or {}
        if rebalance.get("top_n") and rebalance["top_n"] > len(symbols):
            rebalance["top_n"] = len(symbols)
        return
    sizing = dict(spec.get("sizing") or {})
    positions = min(int(sizing.get("max_positions", 5)), len(symbols))
    sizing["max_positions"] = positions
    if sizing.get("method") == "percent_equity":
        sizing["value"] = round(min(0.95, 1.0 / positions), 2)
    spec["sizing"] = sizing


def _edit(current: dict[str, Any], prompt: str) -> tuple[dict[str, Any], list[str], list[str]]:
    """Apply the few edits the demo understands to the spec being edited."""
    spec: dict[str, Any] = json.loads(json.dumps(current))
    done: list[str] = []
    lowered = prompt.lower()
    risk = dict(spec.get("risk") or {})
    stop_fields = [name for name in ("stop_loss_pct", "trailing_stop_pct", "atr_stop_multiple") if risk.get(name)]
    explicit = _apply_stop(spec, prompt)
    if explicit is not None:
        done.append(explicit)
    elif "stop" in lowered and stop_fields and re.search(r"tight|closer|smaller|narrow", lowered):
        for name in stop_fields:
            risk[name] = round(float(risk[name]) * 0.7, 4)
        spec["risk"] = risk
        done.append("Tightened the stop by about 30 %.")
    elif "stop" in lowered and stop_fields and re.search(r"wide|loose|larger|more room", lowered):
        for name in stop_fields:
            risk[name] = round(min(float(risk[name]) * 1.4, 0.9 if name != "atr_stop_multiple" else 20.0), 4)
        spec["risk"] = risk
        done.append("Widened the stop by about 40 %.")
    profit = re.search(r"(?:take[- ]profit|profit target|target)[^.\d%]{0,20}?(\d+(?:\.\d+)?)\s*(?:%|percent)", lowered)
    if profit is not None:
        spec["risk"] = {**(spec.get("risk") or {}), "take_profit_pct": round(float(profit.group(1)) / 100.0, 4)}
        done.append(f"Take profit at {float(profit.group(1)):g} %.")
    symbols = _symbols_in(prompt, limit=_MAX_STRATEGY_SYMBOLS)
    universe = [str(symbol) for symbol in spec.get("universe") or []]
    fixed_weights = (spec.get("rebalance") or {}).get("weighting") == "fixed"
    if symbols and not fixed_weights:
        if re.search(r"\bremove\b|\bdrop\b|\bwithout\b", lowered):
            kept = [symbol for symbol in universe if symbol not in symbols]
            if kept and kept != universe:
                spec["universe"] = kept
                done.append("Removed " + ", ".join(symbol for symbol in symbols if symbol in universe) + ".")
        elif re.search(r"\badd\b|\binclude\b|\balso\b", lowered):
            added = [symbol for symbol in symbols if symbol not in universe]
            if added:
                spec["universe"] = (universe + added)[:50]
                done.append("Added " + ", ".join(added) + ".")
    caveats = (
        [] if done else ["The demo model understands only simple edits (stops, targets, symbols): nothing changed."]
    )
    return spec, done, caveats


def strategy_brain(request: LLMRequest) -> DemoReply | None:
    """Template selection by keyword, with parameters and symbols read from the request."""
    first = request.messages[0].text if request.messages else ""
    prompt = first.split("\n\nCurrent spec", 1)[0].split("\n\nMetrics of", 1)[0].removeprefix("Request:\n")
    if len(request.messages) > 1:
        # A repair round: the adjusted template did not pass validation, so offer the plain one.
        return DemoReply(
            data={
                "spec": _template_spec(_DEFAULT_TEMPLATE),
                "explanation": f"{DEMO_LABEL}: the adjusted draft did not validate, so this is the unchanged "
                "SMA crossover template.",
                "assumptions": ["Template defaults."],
                "suggested_symbols": [],
                "caveats": ["Demo output: a keyword match against the built-in templates, not a model's design."],
            }
        )
    blocks = _JSON_BLOCK.findall(first)
    current: dict[str, Any] | None = None
    if "Current spec" in first and blocks:
        try:
            parsed = json.loads(blocks[0])
        except ValueError:
            parsed = None
        current = parsed if isinstance(parsed, dict) else None
    if current is not None:
        spec, done, caveats = _edit(current, prompt)
        return DemoReply(
            data={
                "spec": spec,
                "explanation": f"{DEMO_LABEL}: "
                + (" ".join(done) if done else "the current spec is returned as it is."),
                "assumptions": [],
                "suggested_symbols": [],
                "caveats": [*caveats, "Demo output: rule-based edits, not a model's reasoning."],
            }
        )
    key = next(
        (name for pattern, name in _TEMPLATE_PHRASES if re.search(pattern, prompt, re.IGNORECASE)), _DEFAULT_TEMPLATE
    )
    template = get_template(key)
    spec = _template_spec(key)
    symbols = _symbols_in(prompt, limit=_MAX_STRATEGY_SYMBOLS)
    assumptions = _adjust_params(key, spec, prompt)
    stop = _apply_stop(spec, prompt)
    if stop is not None:
        assumptions.append(stop)
    _apply_symbols(key, spec, symbols)
    if symbols and spec["universe"] == symbols:
        assumptions.append("Trades the symbols named in your request: " + ", ".join(symbols) + ".")
    else:
        assumptions.append("No usable symbols were named, so the template's universe is kept.")
    assumptions.append("Daily bars; signals are executed on the next bar.")
    return DemoReply(
        data={
            "spec": spec,
            "explanation": f"{DEMO_LABEL}: your request matches the “{template.title}” template. {template.summary}",
            "assumptions": assumptions,
            "suggested_symbols": [str(symbol) for symbol in spec["universe"]][:_MAX_STRATEGY_SYMBOLS],
            "caveats": [
                "Demo output: a keyword match against the built-in templates, not a model's design.",
                "Backtest the draft before relying on it.",
            ],
        }
    )


# --------------------------------------------------------------------------------------------------
# Analyst
# --------------------------------------------------------------------------------------------------


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.1%}"


def analysis_brain(request: LLMRequest) -> DemoReply | None:
    """A rule-based reading of the data pack: trend, momentum and RSI flags add up to the rating."""
    pack = _tagged(request.messages[0].text if request.messages else "", "data_pack")
    if not pack:
        return None
    prices = _section(pack, "prices")
    technicals = _section(pack, "technicals")
    flags = _section(technicals, "flags")
    values = _section(technicals, "values")
    returns = _section(prices, "returns")
    instrument = _section(pack, "instrument")
    horizon = _section(pack, "horizon")
    quote = _section(pack, "quote")
    symbol = str(instrument.get("symbol", "the instrument"))
    last = _number(quote.get("price")) or _number(prices.get("last_close"))

    bulls: list[str] = []
    bears: list[str] = []
    score = 0
    trend = flags.get("trend")
    if trend == "uptrend":
        score += 2
        bulls.append("The moving averages are stacked in an uptrend.")
    elif trend == "downtrend":
        score -= 2
        bears.append("The moving averages are stacked in a downtrend.")
    if flags.get("momentum") == "positive":
        score += 1
        bulls.append("MACD momentum is positive.")
    elif flags.get("momentum") == "negative":
        score -= 1
        bears.append("MACD momentum is negative.")
    if flags.get("above_sma_200") is True:
        score += 1
        bulls.append("The price is above its 200-day average.")
    elif flags.get("above_sma_200") is False:
        score -= 1
        bears.append("The price is below its 200-day average.")
    quarter = _number(returns.get("3m"))
    if quarter is not None and quarter != 0:
        score += 1 if quarter > 0 else -1
        (bulls if quarter > 0 else bears).append(f"Three-month return {_percent(quarter)}.")
    if flags.get("rsi_state") == "overbought":
        score -= 1
        bears.append("RSI(14) is overbought.")
    elif flags.get("rsi_state") == "oversold":
        score += 1
        bulls.append("RSI(14) is oversold, which often precedes a rebound.")
    rating = (
        "strong_buy"
        if score >= 4
        else "buy"
        if score >= 2
        else "strong_sell"
        if score <= -4
        else "sell"
        if score <= -2
        else "hold"
    )
    support: list[float] = []
    resistance: list[float] = []
    if last is not None:
        for level in (_number(values.get("sma_50")), _number(values.get("sma_200")), _number(prices.get("low_52w"))):
            if level is not None and 0.5 * last <= level < last:
                support.append(round(level, 2))
        high = _number(prices.get("high_52w"))
        if high is not None and last < high <= 1.5 * last:
            resistance.append(round(high, 2))
    plan: dict[str, Any] = {"action": "hold", "entry": None, "stop": None, "target": None, "position_size_pct": None}
    if last is not None and rating in ("buy", "strong_buy"):
        plan = {
            "action": "buy",
            "entry": round(last, 2),
            "stop": round(last * 0.92, 2),
            "target": round(last * 1.16, 2),
            "position_size_pct": 5.0,
        }
    elif last is not None and rating in ("sell", "strong_sell"):
        plan = {
            "action": "sell",
            "entry": round(last, 2),
            "stop": round(last * 1.08, 2),
            "target": round(last * 0.84, 2),
            "position_size_pct": 5.0,
        }
    notes = [str(note) for note in pack.get("data_notes") or []][:10]
    label = rating.replace("_", " ")
    thesis = (
        f"{DEMO_LABEL}: the rule-based reading of {symbol} is “{label}” (score {score:+d} from trend, momentum, "
        "the 200-day average, the three-month return and RSI)."
    )
    report = "\n".join(
        [
            f"## {symbol}: {label}",
            "",
            f"> {DEMO_LABEL}. This report is assembled by fixed rules from the data pack; it is not a model's "
            "analysis and not investment advice.",
            "",
            "### What the data says",
            f"- Last price: {last if last is not None else 'n/a'} (as of {_moment(pack.get('as_of'))})",
            f"- Returns: 1m {_percent(_number(returns.get('1m')))}, 3m {_percent(quarter)}, "
            f"1y {_percent(_number(returns.get('1y')))}",
            f"- Trend: {trend or 'unknown'}; momentum: {flags.get('momentum') or 'unknown'}; "
            f"RSI state: {flags.get('rsi_state') or 'unknown'}",
            "",
            "### For",
            *([f"- {point}" for point in bulls] or ["- Nothing in the rules speaks for the instrument right now."]),
            "",
            "### Against",
            *([f"- {point}" for point in bears] or ["- Nothing in the rules speaks against it right now."]),
        ]
    )
    return DemoReply(
        data={
            "rating": rating,
            "confidence": round(min(0.8, 0.35 + 0.08 * abs(score)), 2),
            "horizon": str(horizon.get("name", "swing"))[:40],
            "thesis": thesis,
            "bull_points": bulls[:8],
            "bear_points": bears[:8],
            "key_levels": {"support": support[:3], "resistance": resistance[:3]},
            "catalysts": [],
            "risks": ["Rule-based demo output: it ignores news, fundamentals and everything not in the data pack."],
            "plan": plan,
            "data_gaps": ["Demo model: headlines and fundamentals were not interpreted.", *notes][:12],
            "report_markdown": report,
        }
    )


# --------------------------------------------------------------------------------------------------
# Copilot
# --------------------------------------------------------------------------------------------------

_TRADE_WORDS: Final = re.compile(r"\b(buy|purchase|sell|short|close|exit|flatten)\b", re.IGNORECASE)
_ACCOUNT_WORDS: Final = re.compile(
    r"\b(portfolio|positions?|holdings?|account|cash|balance|equity|buying power)\b", re.IGNORECASE
)
_HELP: Final = (
    "I can look things up with the platform's tools. Try “How is AAPL doing?”, “Show my portfolio”, "
    "“What are my open orders?” or “Buy 10 MSFT”. "
)


def _question(message: Message | None) -> tuple[str, dict[str, Any]]:
    """The user's own words of a turn and the platform's context block that came with them."""
    if message is None:
        return "", {}
    context: dict[str, Any] = {}
    words: list[str] = []
    for part in message.parts:
        if not isinstance(part, TextPart):
            continue
        if part.text.startswith("<context>"):
            context = _tagged(part.text, "context")
        elif not part.text.startswith("<conversation_summary>"):
            words.append(part.text)
    return "\n".join(words).strip(), context


def _trade_calls(request: LLMRequest, question: str, context: Mapping[str, Any]) -> list[ToolCall] | str:
    """The trade tool calls for a request to trade, or a sentence saying what is missing."""
    verb = _TRADE_WORDS.search(question)
    if verb is None:
        return []
    action = verb.group(1).lower()
    symbols = _symbols_in(question, limit=3)
    selected = context.get("symbol")
    if not symbols and isinstance(selected, str) and selected:
        symbols = [selected]
    if not symbols:
        return "Tell me which symbol to trade, for example “buy 10 AAPL”."
    symbol = symbols[0]
    rationale = f"Requested in chat: “{' '.join(question.split())[:160]}”."
    if action in ("close", "exit", "flatten"):
        return _calls(_call(request, "close_position", symbol=symbol, rationale=rationale))
    money = re.search(r"\$\s*(\d+(?:[.,]\d+)?)|(\d+(?:\.\d+)?)\s*(?:dollars|usd)\b", question, re.IGNORECASE)
    shares = [value for value in _numbers(_PAIR_SYMBOL.sub(" ", question), 0.000001, 10_000_000)]
    arguments: dict[str, Any] = {"symbol": symbol, "side": "buy" if action in ("buy", "purchase") else "sell"}
    if money is not None:
        arguments["notional"] = float((money.group(1) or money.group(2)).replace(",", ""))
    elif shares:
        arguments["quantity"] = shares[0]
    else:
        return f"Tell me how much {symbol} to {action}: a number of shares or an amount of money."
    limit = re.search(r"limit\D{0,12}?(\d+(?:\.\d+)?)", question, re.IGNORECASE)
    if limit is not None:
        price = float(limit.group(1))
        arguments.update(order_type="limit", limit_price=price)
        sizes = [value for value in shares if value != price]
        if "quantity" in arguments and sizes:
            arguments["quantity"] = sizes[0]
    return _calls(_call(request, "place_order", rationale=rationale, **arguments))


def copilot_brain(request: LLMRequest) -> DemoReply | None:
    """Tool-backed canned answers: look things up with the read tools, prepare an order when asked to."""
    messages = request.messages
    if messages and messages[-1].role == "tool":
        lines = _result_lines(messages)
        return DemoReply(
            text="\n".join(
                [f"{_NOTE} Here is what the platform's tools returned:", "", *lines, "", f"Simulated data. {_ADVICE}"]
            )
        )
    question, context = _question(_last_user(messages))
    if _tools_off(request):
        return DemoReply(text=f"{_NOTE} {_ADVICE}")
    account_id = context.get("account_id")
    trade = _trade_calls(request, question, context)
    if isinstance(trade, str):
        return DemoReply(text=f"{_NOTE} {trade}")
    if trade:
        note = (
            "Preparing the order."
            if context.get("trade_permission") == "propose"
            else "Trying to prepare the order (trade proposals may be switched off for this conversation)."
        )
        return DemoReply(text=f"{_NOTE} {note}", tool_calls=trade)
    calls: list[ToolCall] = []
    lowered = question.lower()
    if re.search(r"\borders?\b", lowered):
        calls += _calls(_call(request, "get_orders", status="open") if account_id else _call(request, "list_accounts"))
    if _ACCOUNT_WORDS.search(question):
        calls += _calls(_call(request, "get_account") if account_id else _call(request, "list_accounts"))
    if re.search(r"\b(performance|return|drawdown|how am i doing)\b", lowered) and account_id:
        calls += _calls(_call(request, "get_performance"))
    if re.search(r"\bstrateg(y|ies)\b", lowered):
        calls += _calls(_call(request, "list_strategies"))
    symbols = _symbols_in(question, limit=3)
    selected = context.get("symbol")
    if not symbols and not calls and isinstance(selected, str) and selected:
        symbols = [selected]
    if symbols:
        calls += _calls(_call(request, "get_quotes", symbols=symbols))
        calls += _calls(
            *(_call(request, "get_price_history", symbol=symbol, bars=60, rows=0) for symbol in symbols[:2])
        )
        if "news" in lowered:
            calls += _calls(_call(request, "get_news", symbol=symbols[0], limit=5))
    unique = list({json.dumps(call, sort_keys=True, default=str): call for call in calls}.values())
    if not unique:
        return DemoReply(text=f"{_NOTE} {_HELP}{_ADVICE}")
    return DemoReply(text=f"{_NOTE} Looking that up.", tool_calls=unique)


def summary_brain(request: LLMRequest) -> DemoReply | None:
    """The rolling summary of a long conversation: the user's own lines, shortened."""
    transcript = request.messages[0].text if request.messages else ""
    asked = [line[len("User: ") :].strip()[:160] for line in transcript.splitlines() if line.startswith("User: ")]
    earlier = (
        "The conversation so far had no user questions."
        if not asked
        else "Earlier the user asked: " + " | ".join(asked[-8:])
    )
    return DemoReply(text=f"{DEMO_LABEL} summary. {earlier}")


# --------------------------------------------------------------------------------------------------
# Agent
# --------------------------------------------------------------------------------------------------


def _money(value: Any) -> float:
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return 0.0


def _momentum(row: Mapping[str, Any]) -> float | None:
    for key in ("change_1m", "change_5d", "change_1d"):
        value = _number(row.get(key))
        if value is not None:
            return value
    return None


def _agent_plan(request: LLMRequest, snapshot: Mapping[str, Any]) -> list[ToolCall]:
    """The momentum rule: leave positions whose momentum turned negative, then buy the strongest
    symbol that is not held, sized inside the order and position limits."""
    account = _section(snapshot, "account")
    room = _section(snapshot, "risk_headroom")
    universe = [row for row in snapshot.get("universe") or [] if isinstance(row, dict) and row.get("price")]
    allowed = room.get("allowed_symbols")
    orders_left = int(room.get("orders_left_this_run") or 0)
    held = {
        str(position.get("symbol")): _money(position.get("qty"))
        for position in account.get("positions") or []
        if isinstance(position, dict)
    }
    pending = {str(order.get("symbol")) for order in account.get("open_orders") or [] if isinstance(order, dict)}
    scores = {str(row["symbol"]): _momentum(row) for row in universe}
    calls: list[ToolCall] = []
    for symbol, quantity in held.items():
        score = scores.get(symbol)
        if quantity > 0 and score is not None and score < 0 and symbol not in pending and len(calls) < orders_left:
            calls += _calls(
                _call(
                    request,
                    "close_position",
                    symbol=symbol,
                    rationale=f"Demo momentum rule: {symbol} momentum turned negative ({score:+.1%}).",
                )
            )
    candidates = sorted(
        (
            (score, str(row["symbol"]), float(row["price"]))
            for row in universe
            if (score := _momentum(row)) is not None
            and score > 0
            and held.get(str(row["symbol"]), 0.0) == 0
            and str(row["symbol"]) not in pending
            and (allowed is None or row["symbol"] in allowed)
        ),
        reverse=True,
    )
    if candidates and len(calls) < orders_left:
        score, symbol, price = candidates[0]
        budget = 0.9 * min(
            _money(room.get("max_order_notional")), _money(room.get("max_position_value")), _money(account.get("cash"))
        )
        quantity = math.floor(budget / price) if price > 0 else 0
        if quantity >= 1:
            calls += _calls(
                _call(
                    request,
                    "place_order",
                    symbol=symbol,
                    side="buy",
                    quantity=quantity,
                    rationale=f"Demo momentum rule: {symbol} has the strongest momentum in the universe ({score:+.1%}).",
                )
            )
    return calls


def _trade_outcomes(messages: Sequence[Message]) -> list[str]:
    """One line per trade tool call of the run so far, with what the platform answered."""
    names = {call.id: call for message in messages for call in message.tool_calls}
    lines: list[str] = []
    for message in messages:
        for part in message.parts:
            if not isinstance(part, ToolResultPart) or part.name not in ("place_order", "close_position"):
                continue
            call = names.get(part.tool_call_id)
            symbol = call.args.get("symbol") if call is not None else "?"
            side = call.args.get("side", "close") if call is not None else ""
            lines.append(f"{part.name} {side} {symbol}: {_describe(part)}"[:300])
    return lines


def agent_brain(request: LLMRequest) -> DemoReply | None:
    """A simple momentum routine: decide from the snapshot, act through the trade tools, then report."""
    messages = request.messages
    snapshot = _tagged(messages[0].text if messages else "", "snapshot")
    called = [call.name for message in messages for call in message.tool_calls]
    outcomes = _trade_outcomes(messages)
    summary = (
        f"{DEMO_LABEL}: momentum rule applied. " + (" ".join(outcomes) if outcomes else "No trade was warranted.")
    )[:1400]
    if _tools_off(request) or "finish_run" in called:
        return DemoReply(text=summary)
    if not called:
        plan = _agent_plan(request, snapshot)
        if plan:
            return DemoReply(text=f"{_NOTE} Acting on the momentum rule.", tool_calls=plan)
    universe = [row for row in snapshot.get("universe") or [] if isinstance(row, dict)]
    rising = sum(1 for row in universe if (_momentum(row) or 0.0) > 0)
    view = f"{rising} of {len(universe)} universe symbols have positive momentum."
    closing = _calls(
        _call(request, "write_journal", note=f"{_moment(snapshot.get('as_of'))}: {view} {summary}"[:900])
        if "write_journal" not in called
        else None,
        _call(
            request,
            "finish_run",
            summary=summary,
            market_view=view,
            actions=outcomes[:10] or ["No orders: nothing met the momentum rule."],
            confidence=0.5,
        ),
    )
    if not closing:
        return DemoReply(text=summary)
    return DemoReply(text=f"{_NOTE} Reporting.", tool_calls=closing)


_BRAINS: Final = (
    (STRATEGY_FEATURE, strategy_brain),
    (ANALYSIS_FEATURE, analysis_brain),
    (COPILOT_FEATURE, copilot_brain),
    (AGENT_FEATURE, agent_brain),
    (SUMMARY_FEATURE, summary_brain),
)


def register_demo_brains() -> None:
    """Register the brains with the demo provider (idempotent; called at application start)."""
    for feature, brain in _BRAINS:
        register_demo_handler(feature, brain)


def unregister_demo_brains() -> None:
    """Remove the brains again (application shutdown): the demo provider falls back to its defaults."""
    for feature, _brain in _BRAINS:
        unregister_demo_handler(feature)
