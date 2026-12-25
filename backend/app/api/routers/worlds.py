"""Worlds: the shared live world and the caller's replay worlds with their clock controls.

Also home of :data:`Sim`, the dependency every simulator router uses to reach the simulator.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.api.deps import get_context, rate_limit_user, require_scope
from app.api.schemas.common import Message, Page
from app.api.schemas.sim import PlayIn, RunToIn, ScenarioOut, StepIn, StepOut, WorldCreateIn, WorldOut, WorldUpdateIn
from app.api.state import AppContext
from app.core.errors import ServiceUnavailable
from app.db.models import User
from app.sim.service import Simulator
from app.sim.worlds import WorldCreate, WorldUpdate, WorldView

__all__ = ["Sim", "get_simulator", "router", "world_out"]

router = APIRouter(prefix="/worlds", tags=["worlds"])


def get_simulator(ctx: Annotated[AppContext, Depends(get_context)]) -> Simulator:
    """The running simulator; 503 while the application has none (start-up, disabled plug-in)."""
    simulator = ctx.simulator
    if not isinstance(simulator, Simulator):
        raise ServiceUnavailable("The simulator is not running.", code="simulator_unavailable")
    return simulator


Sim = Annotated[Simulator, Depends(get_simulator)]


def world_out(view: WorldView, user: User) -> WorldOut:
    owned = view.is_replay and view.owner_user_id == user.id
    competition = view.competition
    return WorldOut(
        id=view.id,
        kind="live" if view.is_live else "replay",
        name=view.name,
        status=view.status,
        phase=view.phase,
        data_mode=view.data_mode,
        calendar=view.calendar,
        now_ts=view.now,
        last_session=view.last_session,
        start=view.start,
        end=view.end,
        speed=view.speed,
        owned=owned,
        can_control=owned
        or (competition is not None and (competition.organizer_id == user.id or user.role == "admin")),
        competition_id=None if competition is None else competition.id,
        created_at=view.created_at,
    )


@router.get("", response_model=Page[WorldOut])
async def list_worlds(user: Annotated[User, require_scope("read")], sim: Sim) -> Page[WorldOut]:
    """The live world first, then the caller's replay worlds (owned, organized or joined)."""
    return Page[WorldOut](items=[world_out(view, user) for view in await sim.worlds.list(user.id)])


@router.post("", response_model=WorldOut, status_code=status.HTTP_201_CREATED)
async def create_world(body: WorldCreateIn, user: Annotated[User, require_scope("trade")], sim: Sim) -> WorldOut:
    """Create a replay world. Its present is the close of the session on or before `start`."""
    view = await sim.worlds.create(
        user.id,
        WorldCreate(
            start=body.start,
            end=body.end,
            name=body.name,
            data_mode=body.data_mode,
            calendar=body.calendar,
            speed=body.speed,
            scenario=body.scenario,
        ),
    )
    return world_out(view, user)


@router.get("/scenarios", response_model=list[ScenarioOut])
async def list_world_scenarios(_user: Annotated[User, require_scope("read")], sim: Sim) -> list[ScenarioOut]:
    """Preset historical windows for new replay worlds."""
    return [ScenarioOut.model_validate(scenario) for scenario in sim.worlds.scenarios()]


@router.get("/{world_id}", response_model=WorldOut)
async def get_world(world_id: int, user: Annotated[User, require_scope("read")], sim: Sim) -> WorldOut:
    return world_out(await sim.world(user.id, world_id), user)


@router.patch("/{world_id}", response_model=WorldOut)
async def update_world(
    world_id: int, body: WorldUpdateIn, user: Annotated[User, require_scope("trade")], sim: Sim
) -> WorldOut:
    """Rename a replay world, change its play speed or move its end date (`"end": null` removes it).

    Of the world of a competition only the speed can change.
    """
    clear_end = "end" in body.model_fields_set and body.end is None
    view = await sim.worlds.update(
        user.id, world_id, WorldUpdate(name=body.name, speed=body.speed, end=body.end, clear_end=clear_end)
    )
    return world_out(view, user)


@router.delete("/{world_id}", response_model=Message)
async def delete_world(world_id: int, user: Annotated[User, require_scope("trade")], sim: Sim) -> Message:
    """Delete a paused replay world together with its accounts."""
    await sim.worlds.delete(user.id, world_id)
    return Message()


@router.post("/{world_id}/step", response_model=StepOut, dependencies=[Depends(rate_limit_user("write"))])
async def step_world(
    world_id: int,
    user: Annotated[User, require_scope("trade")],
    sim: Sim,
    body: StepIn | None = None,
) -> StepOut:
    """Advance a paused replay world by up to `steps` sessions and wait until its automations settled."""
    result = await sim.replay.step(user.id, world_id, 1 if body is None else body.steps)
    return StepOut(
        world=world_out(result.world, user),
        steps=result.steps,
        finished=result.finished,
        at_present=result.at_present,
    )


@router.post("/{world_id}/play", response_model=WorldOut)
async def play_world(
    world_id: int,
    user: Annotated[User, require_scope("trade")],
    sim: Sim,
    body: PlayIn | None = None,
) -> WorldOut:
    """Start auto-play at the world's speed (or the given one) until paused, finished or at present."""
    view = await sim.replay.play(user.id, world_id, speed=None if body is None else body.speed)
    return world_out(view, user)


@router.post("/{world_id}/pause", response_model=WorldOut)
async def pause_world(world_id: int, user: Annotated[User, require_scope("trade")], sim: Sim) -> WorldOut:
    """Stop auto-play; answers after the step in flight has completed."""
    return world_out(await sim.replay.pause(user.id, world_id), user)


@router.post("/{world_id}/run-to", response_model=WorldOut, dependencies=[Depends(rate_limit_user("write"))])
async def run_world_to(
    world_id: int, body: RunToIn, user: Annotated[User, require_scope("trade")], sim: Sim
) -> WorldOut:
    """Advance in the background through every session up to and including `date`; progress arrives as `world` events."""
    return world_out(await sim.replay.run_to(user.id, world_id, body.date), user)
