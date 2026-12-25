"""Autonomous trading agents: configuration, lifecycle, runs and journal.

An agent with autonomy ``execute`` places orders by itself. An API token therefore needs ``trade`` in addition to
``ai`` to create one, to change what it trades on, to start it and to run it; pausing, stopping and deleting it
need ``ai`` only.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.ai.agents import AgentConfig, AgentCreate, AgentService, AgentUpdate
from app.api.deps import Pagination, ensure_scope, id_page, principal_with_scope, rate_limit_user, require_scope
from app.api.routers.llm import ai_service
from app.api.schemas.ai import (
    AgentIn,
    AgentMemoryOut,
    AgentOut,
    AgentPatch,
    AgentRunDetailOut,
    AgentRunIn,
    AgentRunOut,
    TrainingOut,
)
from app.api.schemas.common import Page
from app.db.models import Agent, AgentRun, User
from app.identity.service import Principal

__all__ = ["router"]

router = APIRouter(prefix="/agents", tags=["agents"])

Agents = Annotated[AgentService, ai_service("agents")]
AICaller = Annotated[Principal, principal_with_scope("ai")]


def _may_run(caller: Principal, config: AgentConfig) -> None:
    """An agent that executes its orders needs a caller who may trade."""
    if config.autonomy == "execute":
        ensure_scope(caller, "trade")


async def _agent(agents: AgentService, row: Agent) -> AgentOut:
    mark = await agents.training(row)
    return AgentOut(
        id=row.id,
        account_id=row.account_id,
        name=row.name,
        instructions=row.instructions,
        provider_id=row.provider_id,
        model=row.model,
        config=AgentService.config_of(row),
        status=row.status,
        next_run_at=row.next_run_at,
        last_run_at=row.last_run_at,
        last_world_ts=row.last_world_ts,
        peak_equity=row.peak_equity,
        consecutive_failures=row.consecutive_failures,
        error=row.error,
        training=None if mark is None else TrainingOut(state=mark.state, until=mark.until),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _runs[T: AgentRunOut](
    agents: AgentService, agent: Agent, rows: Sequence[AgentRun], model: type[T]
) -> list[T]:
    marks = await agents.run_training(agent, rows)
    return [
        model.model_validate(row).model_copy(
            update={"training": None if mark is None else TrainingOut(state=mark.state, until=mark.until)}
        )
        for row, mark in zip(rows, marks, strict=True)
    ]


@router.get("", response_model=Page[AgentOut])
async def list_agents(user: Annotated[User, require_scope("read")], agents: Agents, page: Pagination) -> Page[AgentOut]:
    """The caller's agents, newest first."""
    rows, next_id = await agents.list_agents(user.id, limit=page.limit, before_id=page.before_id)
    return id_page([await _agent(agents, row) for row in rows], next_id)


@router.post(
    "", response_model=AgentOut, status_code=status.HTTP_201_CREATED, dependencies=[Depends(rate_limit_user("write"))]
)
async def create_agent(body: AgentIn, caller: AICaller, agents: Agents) -> AgentOut:
    """Create an agent for one of the caller's accounts. It starts `paused`; `POST /agents/{id}/start`
    activates it. An API token also needs the scope `trade` when `config.autonomy` is `execute`.
    409 `agent_limit_reached`, 422 `unknown_symbol` / `empty_universe`."""
    _may_run(caller, body.config)
    row = await agents.create(
        caller.user.id,
        AgentCreate(
            name=body.name,
            account_id=body.account_id,
            instructions=body.instructions,
            provider_id=body.provider_id,
            model=body.model or "",
            config=body.config,
        ),
    )
    return await _agent(agents, row)


@router.get("/{agent_id}", response_model=AgentOut)
async def get_agent(agent_id: int, user: Annotated[User, require_scope("read")], agents: Agents) -> AgentOut:
    return await _agent(agents, await agents.get(user.id, agent_id))


@router.patch("/{agent_id}", response_model=AgentOut, dependencies=[Depends(rate_limit_user("write"))])
async def update_agent(agent_id: int, body: AgentPatch, caller: AICaller, agents: Agents) -> AgentOut:
    """Change an agent's name, instructions, provider or configuration (the whole `config` object is
    replaced). A run in flight keeps the settings it started with. An API token also needs the scope `trade`
    to set the autonomy to `execute`, and to change anything but the name of an agent that keeps it."""
    if body.model_fields_set - {"name"}:
        config = body.config or AgentService.config_of(await agents.get(caller.user.id, agent_id))
        _may_run(caller, config)
    row = await agents.update(
        caller.user.id,
        agent_id,
        AgentUpdate(
            name=body.name,
            instructions=body.instructions,
            config=body.config,
            provider_id=body.provider_id,
            model=body.model,
            default_provider=body.default_provider,
        ),
    )
    return await _agent(agents, row)


@router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_user("write"))])
async def delete_agent(agent_id: int, user: Annotated[User, require_scope("ai")], agents: Agents) -> Response:
    """Delete an agent with its runs and journal; its working orders are cancelled."""
    await agents.delete(user.id, agent_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{agent_id}/start", response_model=AgentOut, dependencies=[Depends(rate_limit_user("write"))])
async def start_agent(agent_id: int, caller: AICaller, agents: Agents) -> AgentOut:
    """Activate the agent. It claims its account's automation slot: 409 `automation_active` when a bot
    or another agent already trades the account. An API token also needs the scope `trade` when the agent's
    autonomy is `execute`."""
    _may_run(caller, AgentService.config_of(await agents.get(caller.user.id, agent_id)))
    return await _agent(agents, await agents.start(caller.user.id, agent_id))


@router.post("/{agent_id}/pause", response_model=AgentOut, dependencies=[Depends(rate_limit_user("write"))])
async def pause_agent(agent_id: int, user: Annotated[User, require_scope("ai")], agents: Agents) -> AgentOut:
    """Stop scheduling runs and free the account's automation slot. A run in flight finishes."""
    return await _agent(agents, await agents.pause(user.id, agent_id))


@router.post("/{agent_id}/stop", response_model=AgentOut, dependencies=[Depends(rate_limit_user("write"))])
async def stop_agent(agent_id: int, user: Annotated[User, require_scope("ai")], agents: Agents) -> AgentOut:
    """Retire the agent: its run in flight and its working orders are cancelled."""
    return await _agent(agents, await agents.stop(user.id, agent_id))


@router.post(
    "/{agent_id}/run",
    response_model=AgentRunOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit_user("model"))],
)
async def run_agent(agent_id: int, caller: AICaller, agents: Agents, body: AgentRunIn | None = None) -> AgentRunOut:
    """Run the agent once, now. Answers 202 with the run in status `running`; follow it by polling
    `GET /agents/{id}/runs/{run_id}` or through `agent_run` events. 409 `agent_busy` while a run is in
    flight, 409 `agent_stopped`, 409 `automation_active` when a paused agent's account is traded by
    another automation, 409 `provider_changed` when another provider than `expected_provider_id` would answer.
    An API token also needs the scope `trade` when the agent's autonomy is `execute`."""
    _may_run(caller, AgentService.config_of(await agents.get(caller.user.id, agent_id)))
    expected = None if body is None else body.expected_provider_id
    return AgentRunOut.model_validate(await agents.run_now(caller.user.id, agent_id, expected_provider_id=expected))


@router.get("/{agent_id}/runs", response_model=Page[AgentRunOut])
async def list_agent_runs(
    agent_id: int, user: Annotated[User, require_scope("read")], agents: Agents, page: Pagination
) -> Page[AgentRunOut]:
    """The agent's runs, newest first (without transcripts)."""
    rows, next_id = await agents.runs(user.id, agent_id, limit=page.limit, before_id=page.before_id)
    agent = await agents.get(user.id, agent_id)
    return id_page(await _runs(agents, agent, rows, AgentRunOut), next_id)


@router.get("/{agent_id}/runs/{run_id}", response_model=AgentRunDetailOut)
async def get_agent_run(
    agent_id: int, run_id: int, user: Annotated[User, require_scope("read")], agents: Agents
) -> AgentRunDetailOut:
    """One run with its decision record and transcript."""
    run = await agents.run(user.id, agent_id, run_id)
    agent = await agents.get(user.id, agent_id)
    return (await _runs(agents, agent, [run], AgentRunDetailOut))[0]


@router.get("/{agent_id}/memories", response_model=Page[AgentMemoryOut])
async def list_agent_memories(
    agent_id: int, user: Annotated[User, require_scope("read")], agents: Agents, page: Pagination
) -> Page[AgentMemoryOut]:
    """The agent's journal, newest first."""
    rows, next_id = await agents.memories(user.id, agent_id, limit=page.limit, before_id=page.before_id)
    return id_page([AgentMemoryOut.model_validate(row) for row in rows], next_id)


@router.delete(
    "/{agent_id}/memories/{memory_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def delete_agent_memory(
    agent_id: int, memory_id: int, user: Annotated[User, require_scope("ai")], agents: Agents
) -> Response:
    await agents.delete_memory(user.id, agent_id, memory_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
