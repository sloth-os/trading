"""Which tools a feature gets, and the executor that runs a model's calls against a context."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from pydantic import ValidationError

from app.ai.context import ToolContext, TradePermission
from app.ai.tools.base import Scope, ToolDef, render_result
from app.ai.tools.market import MARKET_TOOLS
from app.ai.tools.portfolio import PORTFOLIO_TOOLS
from app.ai.tools.quant import QUANT_TOOLS
from app.ai.tools.trading import TRADE_TOOLS
from app.core.errors import AppError
from app.db.postgres import DatabaseUnavailable
from app.llm.toolloop import ToolOutcome
from app.llm.types import ToolCallPart, ToolSpec

__all__ = ["ALL_TOOLS", "FEATURE_SCOPES", "ToolExecutor", "tools_for"]

log = logging.getLogger(__name__)

ALL_TOOLS: Final[tuple[ToolDef, ...]] = (*MARKET_TOOLS, *PORTFOLIO_TOOLS, *QUANT_TOOLS, *TRADE_TOOLS)

#: Least-privilege tool scopes per feature. The strategy builder and the analyst get no tools: their
#: inputs are prepared by code.
FEATURE_SCOPES: Final[Mapping[str, tuple[Scope, ...]]] = {
    "copilot": ("market", "account", "research", "trade"),
    "agent": ("market", "account", "trade", "agent"),
    "strategy": (),
    "analysis": (),
}

_MAX_ARGUMENT_PROBLEMS: Final = 6
_INTERRUPTED_READ: Final = "The database did not answer. Try again later."
#: A model that takes the call for failed would place its order a second time.
_INTERRUPTED_WRITE: Final = (
    "The database did not answer: it is not known whether this was carried out. Look with a reading tool before you "
    "repeat the call."
)


def tools_for(
    feature: str, *, permission: TradePermission = TradePermission.NONE, extra: Iterable[ToolDef] = ()
) -> list[ToolDef]:
    """The tools of ``feature``. Without a trade permission the trade tools are left out altogether;
    ``extra`` adds feature-owned tools (for example an agent's journal) whose scope the feature has."""
    try:
        scopes = FEATURE_SCOPES[feature]
    except KeyError:
        raise ValueError(f"unknown feature {feature!r}") from None
    chosen = [
        tool
        for tool in (*ALL_TOOLS, *extra)
        if tool.scope in scopes and (tool.scope != "trade" or permission is not TradePermission.NONE)
    ]
    names = [tool.name for tool in chosen]
    if len(set(names)) != len(names):
        raise ValueError("tool names must be unique")
    return chosen


def _error(code: str, message: str, details: Mapping[str, Any] | None = None) -> ToolOutcome:
    body: dict[str, Any] = {"code": code, "message": message}
    if details:
        body["details"] = dict(details)
    return ToolOutcome(content=json.dumps({"error": body}, ensure_ascii=False, default=str), is_error=True)


class ToolExecutor:
    """Runs tool calls for one :class:`ToolContext`. Pass the instance as ``execute`` and
    :attr:`specs` as ``tools`` to the tool loop."""

    def __init__(self, context: ToolContext, tools: Sequence[ToolDef]) -> None:
        self.context = context
        self._tools = {tool.name: tool for tool in tools}
        if len(self._tools) != len(tools):
            raise ValueError("tool names must be unique")
        self.specs: list[ToolSpec] = [tool.spec() for tool in tools]

    async def __call__(self, call: ToolCallPart) -> ToolOutcome:
        """Validate the arguments, run the handler and render its result. Never raises for a bad call:
        the model gets a structured error it can act on."""
        tool = self._tools.get(call.name)
        if tool is None:
            return _error("unknown_tool", f"There is no tool named {call.name!r}.")
        if tool.scope == "trade" and tool.effect == "write" and self.context.permission is TradePermission.NONE:
            return _error("trade_not_permitted", "Trading is switched off for this conversation.")
        try:
            args = tool.args.model_validate(call.args)
        except ValidationError as exc:
            problems = [
                f"{'.'.join(str(part) for part in error['loc']) or 'arguments'}: {error['msg']}"
                for error in exc.errors(include_url=False, include_input=False)[:_MAX_ARGUMENT_PROBLEMS]
            ]
            return _error("invalid_arguments", "The arguments are not valid.", {"problems": problems})
        try:
            data = await tool.handler(self.context, args)
        except AppError as exc:
            return _error(exc.code, exc.message, exc.details)
        except DatabaseUnavailable as exc:
            log.warning("tool %s: %s", tool.name, exc)
            return _error("database_unavailable", _INTERRUPTED_WRITE if tool.effect == "write" else _INTERRUPTED_READ)
        except Exception:
            log.exception("tool %s failed", tool.name)
            return _error("tool_failed", "The tool failed unexpectedly. Try something else.")
        text, _truncated = render_result(self.context, data, source=tool.source)
        return ToolOutcome(content=text)
