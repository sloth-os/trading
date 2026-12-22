"""The strategy builder: a description in plain language becomes a strategy spec draft.

One structured model call, validated in code, with at most two repair rounds in which the validation
errors go back to the model verbatim. The result is a draft for the editor: nothing is saved here.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from app.ai.errors import llm_app_error
from app.ai.prompts import strategy_system_prompt
from app.ai.service import LLMService, ModelCall
from app.ai.tools.quant import quick_backtest
from app.core.errors import AppError
from app.llm.structured import Refused, StructuredError
from app.llm.types import LLMError, LLMRequest, Message, Usage
from app.quant import Issue, validate_spec
from app.quant.compiler import require_spec
from app.sim.market_view import WorldMarket
from app.workbench.common import issue_dicts

__all__ = ["MAX_REPAIR_ROUNDS", "BuildRequest", "BuildResult", "StrategyBuilder", "StrategyDraft"]

MAX_REPAIR_ROUNDS: Final = 2
FEATURE: Final = "strategy"
_MAX_OUTPUT_TOKENS: Final = 6000
_MAX_SPEC_CHARS: Final = 24_000
_MAX_METRICS_CHARS: Final = 4_000

StatusSink = Callable[[str], None]


class StrategyDraft(BaseModel):
    """What the model is asked to return."""

    model_config = ConfigDict(extra="ignore")

    spec: dict[str, Any]
    explanation: str = Field(default="", max_length=4000)
    assumptions: list[str] = Field(default_factory=list, max_length=20)
    suggested_symbols: list[str] = Field(default_factory=list, max_length=20)
    caveats: list[str] = Field(default_factory=list, max_length=20)


@dataclass(frozen=True, slots=True)
class BuildRequest:
    prompt: str
    #: The spec being edited ("tighten the stop"), if any.
    current_spec: Mapping[str, Any] | None = None
    #: Metrics of the latest backtest of ``current_spec`` ("improve this"), if any.
    backtest_metrics: Mapping[str, Any] | None = None
    provider_id: int | None = None
    model: str | None = None


@dataclass(frozen=True, slots=True)
class BuildResult:
    #: The draft spec; ``None`` when the model declined. May be invalid when ``valid`` is false.
    spec: dict[str, Any] | None
    explanation: str = ""
    assumptions: list[str] = field(default_factory=list)
    suggested_symbols: list[str] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    #: ``{"level", "path", "message"}`` entries: errors make the draft invalid, warnings are advice.
    issues: list[dict[str, str]] = field(default_factory=list)
    valid: bool = False
    #: ``end_turn`` or ``refusal``.
    stop_reason: str = "end_turn"
    refusal: str = ""
    usage: Usage = field(default_factory=Usage)
    provider: dict[str, Any] = field(default_factory=dict)
    model: str = ""

    def draft(self) -> dict[str, Any]:
        """The payload of the ``draft`` stream event."""
        return {
            "spec": self.spec,
            "explanation": self.explanation,
            "assumptions": self.assumptions,
            "suggested_symbols": self.suggested_symbols,
            "caveats": self.caveats,
            "issues": self.issues,
            "valid": self.valid,
        }


def _block(label: str, value: Mapping[str, Any], limit: int) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(text) > limit:
        text = text[:limit] + "…(shortened)"
    return f"{label}:\n```json\n{text}\n```"


def user_message(request: BuildRequest) -> str:
    """The user turn: the request and, for edits, the platform-supplied spec and metrics as data."""
    parts = ["Request:\n" + request.prompt.strip()]
    if request.current_spec:
        parts.append(
            _block("Current spec (change it as requested, keep everything else)", request.current_spec, _MAX_SPEC_CHARS)
        )
    if request.backtest_metrics:
        parts.append(_block("Metrics of its latest backtest", request.backtest_metrics, _MAX_METRICS_CHARS))
    return "\n\n".join(parts)


def _clean_list(items: list[str], limit: int = 300) -> list[str]:
    return [" ".join(item.split())[:limit] for item in items if item and item.strip()]


class StrategyBuilder:
    """``market`` returns the world market drafts are checked against (unknown symbols, a dry run)."""

    def __init__(self, llm: LLMService, market: Callable[[int], Awaitable[WorldMarket]]) -> None:
        self._llm = llm
        self._market = market

    async def begin(self, user_id: int, request: BuildRequest) -> ModelCall:
        """Resolve the provider for a build (409 ``no_llm_provider``, 404 for an unusable id, 429 quota)."""
        return await self._llm.begin(
            user_id,
            FEATURE,
            provider_id=request.provider_id,
            model=request.model,
            strict=request.provider_id is not None,
        )

    async def build(
        self,
        user_id: int,
        request: BuildRequest,
        *,
        call: ModelCall | None = None,
        on_status: StatusSink | None = None,
    ) -> BuildResult:
        """Produce a draft. ``on_status`` receives the stages ``calling_model``, ``validating``,
        ``repairing`` and ``checking_data`` as they start.

        Raises an :class:`~app.core.errors.AppError` when the provider fails or never returns a spec
        object at all. A draft that is still invalid after the repair rounds is returned with its
        errors (``valid`` false) so that the user can fix it by hand.
        """
        call = call or await self.begin(user_id, request)

        def status(stage: str) -> None:
            if on_status is not None:
                on_status(stage)

        latest: list[tuple[StrategyDraft, list[Issue]]] = []
        repairs = 0

        async def check(draft: StrategyDraft) -> list[str]:
            nonlocal repairs
            status("validating")
            issues = await asyncio.to_thread(validate_spec, draft.spec)
            latest.append((draft, issues))
            errors = [f"{issue.path}: {issue.message}" for issue in issues if issue.level == "error"]
            if errors and repairs < MAX_REPAIR_ROUNDS:
                repairs += 1
                status("repairing")
            return errors

        llm_request = LLMRequest(
            system=strategy_system_prompt(),
            messages=[Message.user(user_message(request))],
            max_output_tokens=_MAX_OUTPUT_TOKENS,
        )
        provider = call.provider.describe()
        status("calling_model")
        try:
            outcome, _result = await self._llm.structured(
                call, llm_request, StrategyDraft, max_repairs=MAX_REPAIR_ROUNDS, check=check
            )
        except StructuredError as error:
            if not latest:
                raise llm_app_error(error) from None
            draft, issues = latest[-1]
            return self._result(draft, dict(draft.spec), issue_dicts(issues), call, provider)
        except LLMError as error:
            raise llm_app_error(error) from None
        if isinstance(outcome, Refused):
            return BuildResult(
                spec=None,
                stop_reason="refusal",
                refusal=outcome.text[:1000],
                usage=call.usage,
                provider=provider,
                model=call.model,
            )
        issues = await asyncio.to_thread(validate_spec, outcome.spec)
        spec = require_spec(outcome.spec).model_dump(mode="json", exclude_none=True)
        status("checking_data")
        found = issue_dicts(issues) + await self._data_issues(user_id, spec)
        return self._result(outcome, spec, found, call, provider)

    @staticmethod
    def _result(
        draft: StrategyDraft,
        spec: dict[str, Any],
        issues: list[dict[str, str]],
        call: ModelCall,
        provider: dict[str, Any],
    ) -> BuildResult:
        return BuildResult(
            spec=spec,
            explanation=draft.explanation.strip(),
            assumptions=_clean_list(draft.assumptions),
            suggested_symbols=[symbol.strip().upper()[:32] for symbol in draft.suggested_symbols if symbol.strip()],
            caveats=_clean_list(draft.caveats),
            issues=issues,
            valid=not any(issue["level"] == "error" for issue in issues),
            usage=call.usage,
            provider=provider,
            model=call.model,
        )

    async def _data_issues(self, user_id: int, spec: dict[str, Any]) -> list[dict[str, str]]:
        """Checks that need market data: unknown symbols (errors) and a dry run over recent history
        (warnings: no trades, not enough history)."""
        market = await self._market(user_id)
        symbols = list(require_spec(spec).data_symbols())
        known = await market.resolve_many(symbols)
        unknown = [symbol for symbol in symbols if symbol not in known]
        if unknown:
            return [
                {
                    "level": "error",
                    "path": "$.universe",
                    "message": "Unknown symbols: "
                    + ", ".join(unknown)
                    + ". Replace them with symbols the platform knows.",
                }
            ]
        try:
            run = await quick_backtest(market, spec)
        except AppError as exc:
            return [{"level": "warning", "path": "$", "message": f"The draft could not be dry-run: {exc.message}"}]
        warnings = [{"level": "warning", "path": "$", "message": text} for text in run["warnings"][:4]]
        if not run["metrics"].get("trades"):
            warnings.append(
                {
                    "level": "warning",
                    "path": "$.signals",
                    "message": f"A dry run from {run['start']} to {run['end']} produced no trades: the "
                    "conditions may be too strict.",
                }
            )
        return warnings
