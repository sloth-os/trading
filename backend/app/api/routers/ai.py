"""AI features: the strategy builder (a streamed draft) and AI analyst reports (jobs)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from starlette.responses import StreamingResponse

from app.ai.analyst import AnalystService
from app.ai.builder import BuildRequest, StrategyBuilder
from app.ai.outcomes import OutcomeService
from app.ai.scorecard import ScorecardService, WorldFilter
from app.ai.service import ModelCall
from app.api.deps import Context, Pagination, id_page, rate_limit_user, require_scope
from app.api.routers.llm import ai_service
from app.api.routers.stream import format_event
from app.api.schemas.ai import (
    AnalysisDetailOut,
    AnalysisIn,
    AnalysisOut,
    AnalysisOutcomeOut,
    ScorecardOut,
    StrategyBuildIn,
)
from app.api.schemas.common import Page
from app.core.errors import AppError
from app.core.events import Event
from app.db.models import User

__all__ = ["router"]

log = logging.getLogger(__name__)

router = APIRouter(prefix="/ai", tags=["ai"])

Builder = Annotated[StrategyBuilder, ai_service("strategy_builder")]
Analyst = Annotated[AnalystService, ai_service("analyst")]
Outcomes = Annotated[OutcomeService, ai_service("analysis_outcomes")]
Scorecards = Annotated[ScorecardService, ai_service("scorecard")]

_STREAM_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "keep-alive"}
_INTERNAL_ERROR = {"code": "internal_error", "message": "Something went wrong on the server."}


async def _strategy_events(
    builder: StrategyBuilder, user_id: int, request: BuildRequest, call: ModelCall, heartbeat_seconds: float
) -> AsyncIterator[bytes]:
    """The response body of ``POST /ai/strategy``.

    The build runs in its own task and reports through a queue; this generator only forwards frames,
    so no database session is held while streaming. When the client goes away the generator is closed
    and the build (with its model request) is cancelled.
    """
    queue: asyncio.Queue[Event | None] = asyncio.Queue()

    async def run() -> None:
        try:
            result = await builder.build(
                user_id, request, call=call, on_status=lambda stage: queue.put_nowait(Event("status", {"stage": stage}))
            )
        except AppError as exc:
            queue.put_nowait(Event("error", exc.to_dict()["error"]))
        except Exception:
            log.exception("strategy build failed")
            queue.put_nowait(Event("error", dict(_INTERNAL_ERROR)))
        else:
            if result.spec is not None:
                queue.put_nowait(Event("draft", result.draft()))
            elif result.refusal:
                queue.put_nowait(Event("text.delta", {"text": result.refusal}))
            usage = result.usage
            queue.put_nowait(
                Event(
                    "usage",
                    {
                        "input_tokens": usage.total_input,
                        "output_tokens": usage.output_tokens,
                        "cache_read_tokens": usage.cache_read_tokens,
                    },
                )
            )
            queue.put_nowait(Event("message.end", {"stop_reason": result.stop_reason, "model": result.model}))
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(run())
    try:
        yield format_event(
            Event("message.start", {"message_id": None, "provider": call.provider.describe(), "model": call.model})
        )
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), heartbeat_seconds)
            except TimeoutError:
                yield b": ping\n\n"
                continue
            if event is None:
                break
            yield format_event(event)
    finally:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@router.post(
    "/strategy",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
    dependencies=[Depends(rate_limit_user("model"))],
)
async def build_strategy(
    body: StrategyBuildIn, user: Annotated[User, require_scope("ai")], builder: Builder, ctx: Context
) -> StreamingResponse:
    """Turn a description into a strategy spec draft. Answers with Server-Sent Events: `message.start`
    `{message_id, provider, model}`, `status` `{stage}` (`calling_model`, `validating`, `repairing`,
    `checking_data`), `draft` `{spec, explanation, assumptions, suggested_symbols, caveats, issues,
    valid}`, `usage`, `message.end` `{stop_reason}`; or `error` with the standard error object.

    Problems known before the model is called (no provider, quota used up) answer with a normal JSON
    error. The draft is not saved; closing the connection cancels the model request.
    """
    request = BuildRequest(
        prompt=body.prompt,
        current_spec=body.current_spec,
        backtest_metrics=body.backtest_metrics,
        provider_id=body.provider_id,
        model=body.model,
    )
    call = await builder.begin(user.id, request)
    return StreamingResponse(
        _strategy_events(builder, user.id, request, call, ctx.stream_heartbeat_seconds),
        media_type="text/event-stream",
        headers=_STREAM_HEADERS,
    )


@router.post(
    "/analyses",
    response_model=AnalysisOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit_user("model"))],
)
async def create_analysis(
    body: AnalysisIn, user: Annotated[User, require_scope("ai")], analyst: Analyst
) -> AnalysisOut:
    """Queue an AI analyst report on one symbol as of a world's clock. Answers 202 with the analysis in
    status `queued`; follow it by polling this resource or through `job` events."""
    row = await analyst.create(
        user.id,
        body.symbol,
        world_id=body.world_id,
        horizon=body.horizon,
        provider_id=body.provider_id,
        model=body.model,
    )
    return AnalysisOut.model_validate(row)


@router.get("/analyses", response_model=Page[AnalysisOut])
async def list_analyses(
    user: Annotated[User, require_scope("read")],
    analyst: Analyst,
    page: Pagination,
    symbol: Annotated[str | None, Query(max_length=32)] = None,
) -> Page[AnalysisOut]:
    """The caller's analyses, newest first."""
    rows, next_id = await analyst.list_analyses(user.id, symbol=symbol, limit=page.limit, before_id=page.before_id)
    return id_page([AnalysisOut.model_validate(row) for row in rows], next_id)


@router.get("/analyses/scorecard", response_model=ScorecardOut)
async def get_scorecard(
    user: Annotated[User, require_scope("read")],
    scorecards: Scorecards,
    sessions: Annotated[int, Query(description="After how many sessions the price is compared: 5, 21 or 63.")] = 21,
    model: Annotated[str | None, Query(max_length=128)] = None,
    world: WorldFilter = "all",
    world_id: int | None = None,
) -> ScorecardOut:
    """How the ratings of the caller's analyses turned out: per rating, per band of stated confidence, and against
    always naming the more frequent direction. `world_id` narrows the filter down to one world."""
    card = await scorecards.scorecard(user.id, sessions=sessions, model=model, world=world, world_id=world_id)
    return ScorecardOut.model_validate(card)


@router.get("/analyses/{analysis_id}", response_model=AnalysisDetailOut)
async def get_analysis(
    analysis_id: int, user: Annotated[User, require_scope("read")], analyst: Analyst, outcomes: Outcomes
) -> AnalysisDetailOut:
    """One analysis with its report, the data it rests on and what the price did afterwards."""
    row = await analyst.get(user.id, analysis_id)
    return AnalysisDetailOut(
        **AnalysisOut.model_validate(row).model_dump(),
        outcomes=[AnalysisOutcomeOut.model_validate(item) for item in await outcomes.followed(user.id, row)],
    )


@router.delete(
    "/analyses/{analysis_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_user("write"))]
)
async def delete_analysis(analysis_id: int, user: Annotated[User, require_scope("ai")], analyst: Analyst) -> Response:
    """Delete an analysis; one that is still at work is cancelled first."""
    await analyst.delete(user.id, analysis_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
