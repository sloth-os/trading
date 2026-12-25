"""Agent trials: an agent repeated over one market.

Starting one makes the platform place orders on simulated accounts that nobody sees, and it costs tokens: an API
token needs ``ai`` and ``trade``. Cancelling and deleting need ``ai`` only.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status

from app.ai.training import TrainingMark
from app.ai.trial_figures import total_tokens
from app.ai.trials import RepetitionDetail, TrialRequest, TrialService, TrialView
from app.api.deps import Pagination, id_page, rate_limit_user, require_scope
from app.api.routers.llm import ai_service
from app.api.schemas.ai import QuotaOut, TrainingOut
from app.api.schemas.common import Page
from app.api.schemas.trials import (
    AgentTrialDetailOut,
    AgentTrialOut,
    RepetitionDetailOut,
    TrialIn,
    TrialPlanOut,
)
from app.db.models import User

__all__ = ["router"]

router = APIRouter(tags=["agent trials"])

Trials = Annotated[TrialService, ai_service("agent_trials")]


def _request(body: TrialIn) -> TrialRequest:
    fields = body.model_dump(exclude={"same_market_as_id"})
    return TrialRequest(**fields, same_market_as=body.same_market_as_id)


def _training(mark: TrainingMark) -> TrainingOut:
    return TrainingOut(state=mark.state, until=mark.until)


def _usage(usage: dict[str, Any]) -> dict[str, Any]:
    return {**usage, "total_tokens": total_tokens(usage)}


def _repetition(item: RepetitionDetail) -> dict[str, Any]:
    return {
        "number": item.number,
        "figures": item.figures.to_dict(),
        "curve": item.curve,
        "usage": _usage(item.usage),
        "note": item.note,
        "started_at": item.started_at,
        "finished_at": item.finished_at,
    }


def _fields(view: TrialView, *, curves: bool) -> dict[str, Any]:
    row = view.row
    first: date = view.days[1]
    alternatives = None
    if row.alternatives is not None:
        alternatives = [
            {
                **{key: value for key, value in item.items() if curves or key != "curve"},
                "better": view.better.get(item["key"]),
            }
            for item in row.alternatives
        ]
    strategy = row.strategy
    return {
        "id": row.id,
        "agent_id": row.agent_id,
        "agent_name": row.agent_name,
        "status": row.status,
        "error": row.error,
        "provider": {"id": row.provider_id, "name": row.provider_name, "protocol": row.protocol, "demo": view.demo},
        "model": row.model,
        "training": _training(view.training),
        "market": row.market,
        "calendar": row.calendar,
        "first_session": first,
        "last_session": view.window.end,
        "sessions": row.sessions,
        "decide_every": row.decide_every,
        "repetitions": row.repetitions,
        "finished_repetitions": len(view.repetitions),
        "failed_runs": view.failed_runs,
        "current_repetition": row.current_repetition,
        "current_session": row.current_session,
        "starting_cash": row.starting_cash,
        "strategy": None if strategy is None else {key: strategy[key] for key in ("id", "version", "name")},
        "spreads": {name: view.spreads.get(name) for name in ("total_return", "max_drawdown", "trades", "costs")},
        "alternatives": alternatives,
        "usage": _usage(view.usage),
        "created_at": row.created_at,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
    }


def _summary(view: TrialView) -> AgentTrialOut:
    return AgentTrialOut.model_validate(_fields(view, curves=False))


def _detail(view: TrialView) -> AgentTrialDetailOut:
    row = view.row
    return AgentTrialDetailOut.model_validate(
        {
            **_fields(view, curves=True),
            "instructions": row.instructions,
            "config": row.config,
            "account_kind": row.account_kind,
            "account_settings": row.account_settings,
            "days": view.days,
            "median_curve": view.median_curve,
            "results": [_repetition(item) for item in view.repetitions],
        }
    )


@router.post(
    "/agents/{agent_id}/trials/plan", response_model=TrialPlanOut, dependencies=[Depends(rate_limit_user("write"))]
)
async def plan_agent_trial(
    agent_id: int, body: TrialIn, user: Annotated[User, require_scope("read")], trials: Trials
) -> TrialPlanOut:
    """What a trial would take: runs of the agent, estimated tokens, what is left of today's allowance on a shared
    model, and whether the model can know the period. Checks what starting checks and stores nothing.
    422 `invalid_trial`, `too_many_runs`, `no_price_history`, `unknown_symbol`."""
    plan = await trials.plan(user.id, agent_id, _request(body))
    quota = plan.allowance
    return TrialPlanOut.model_validate(
        {
            "market": "history" if plan.window.seed is None else "generated",
            "calendar": plan.window.calendar,
            "first_session": plan.first_session,
            "last_session": plan.window.end,
            "sessions": plan.sessions,
            "decide_every": plan.decide_every,
            "repetitions": plan.repetitions,
            "decisions": plan.decisions,
            "runs": plan.runs,
            "tokens": plan.tokens,
            "allowance": None
            if quota is None
            else QuotaOut(limit=quota.limit, used=quota.used, remaining=quota.remaining, resets_at=quota.resets_at),
            "training": _training(plan.training),
            "provider": plan.provider,
            "model": plan.model,
            "symbols": list(plan.symbols),
            "starting_cash": plan.starting_cash,
            "trades_directly": plan.trades_directly,
        }
    )


@router.post(
    "/agents/{agent_id}/trials",
    response_model=AgentTrialDetailOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit_user("model"))],
)
async def create_agent_trial(
    agent_id: int, body: TrialIn, user: Annotated[User, require_scope("ai", "trade")], trials: Trials
) -> AgentTrialDetailOut:
    """Repeat the agent as it is now over one market, in the background. Each repetition runs on a simulated account
    of its own that appears nowhere else, and the agent places its orders itself, whatever its autonomy. Follow it by
    polling `GET /agent-trials/{id}` or through `job` events. 409 `trial_active` while another trial of the caller is
    not finished, 409 `provider_changed` when another provider than `expected_provider_id` would answer, 429
    `llm_quota_exceeded`, otherwise like the plan."""
    return _detail(await trials.create(user.id, agent_id, _request(body)))


@router.get("/agent-trials", response_model=Page[AgentTrialOut])
async def list_agent_trials(
    user: Annotated[User, require_scope("read")],
    trials: Trials,
    page: Pagination,
    agent_id: Annotated[int | None, Query()] = None,
    comparable_to_id: Annotated[
        int | None,
        Query(description="Only the other trials over the same market, days, rhythm and cash as this one."),
    ] = None,
) -> Page[AgentTrialOut]:
    """The caller's trials, newest first."""
    rows, next_id = await trials.list_trials(
        user.id, agent_id=agent_id, comparable_to=comparable_to_id, limit=page.limit, before_id=page.before_id
    )
    return id_page([_summary(view) for view in rows], next_id)


@router.get("/agent-trials/{trial_id}", response_model=AgentTrialDetailOut)
async def get_agent_trial(
    trial_id: int, user: Annotated[User, require_scope("read")], trials: Trials
) -> AgentTrialDetailOut:
    """A trial with the curves and figures of its finished repetitions and of the alternatives."""
    return _detail(await trials.get(user.id, trial_id))


@router.get("/agent-trials/{trial_id}/repetitions/{number}", response_model=RepetitionDetailOut)
async def get_agent_trial_repetition(
    trial_id: int, number: int, user: Annotated[User, require_scope("read")], trials: Trials
) -> RepetitionDetailOut:
    """One finished repetition with its orders and the reports of its runs."""
    item = await trials.repetition(user.id, trial_id, number)
    return RepetitionDetailOut.model_validate({**_repetition(item), "orders": item.orders, "runs": item.runs})


@router.post(
    "/agent-trials/{trial_id}/cancel",
    response_model=AgentTrialDetailOut,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def cancel_agent_trial(
    trial_id: int, user: Annotated[User, require_scope("ai")], trials: Trials
) -> AgentTrialDetailOut:
    """Stop a trial within seconds. Its finished repetitions stay; one that has ended is returned unchanged."""
    return _detail(await trials.cancel(user.id, trial_id))


@router.delete(
    "/agent-trials/{trial_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def delete_agent_trial(trial_id: int, user: Annotated[User, require_scope("ai")], trials: Trials) -> Response:
    """Delete a trial with its repetitions; one that is at work is stopped first."""
    await trials.delete(user.id, trial_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
