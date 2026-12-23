"""The world of a reader in one statement.

Every market read and every page of a replay asks for its world first. :func:`app.sim.worlds.authorize_world` decides
the same with one statement per rule; it stays the way for everything that changes a world.
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import BindParameter, bindparam, exists, select

from app.core.errors import NotFound
from app.db.models.identity import User
from app.db.models.sim import Account, Competition, World
from app.sim.deps import SimDeps
from app.sim.hidden import world_visible
from app.sim.worlds import WorldCompetition, WorldView, build_view

__all__ = ["readable_world"]


_READER: Final[BindParameter[int]] = bindparam("reader")
#: Made once: to build a statement takes longer than to run it.
_WORLD: Final = (
    select(
        World,
        Competition.id.label("competition_id"),
        Competition.created_by,
        exists().where(User.id == _READER, User.role == "admin", User.status == "active").label("is_admin"),
        exists().where(Account.world_id == World.id, Account.user_id == _READER).label("has_account"),
    )
    .outerjoin(Competition, Competition.world_id == World.id)
    .where(World.id == bindparam("world"))
    .limit(1)
)


async def readable_world(deps: SimDeps, user_id: int | None, world_id: int) -> WorldView:
    """The world as of now, if ``user_id`` may read it (see :func:`~app.sim.worlds.authorize_world`); 404 otherwise.
    ``None`` is the system."""
    async with deps.db.read_session() as session:
        row = (await session.execute(_WORLD, {"reader": user_id, "world": world_id})).first()
    if row is None or not world_visible(row.World):
        raise NotFound("World not found.", code="world_not_found")
    world: World = row.World
    competition = None
    if world.kind != "live" and world.owner_user_id is None and row.competition_id is not None:
        competition = WorldCompetition(id=row.competition_id, organizer_id=row.created_by)
    readable = (
        world.kind == "live"
        or user_id is None
        or world.owner_user_id == user_id
        or row.has_account
        or (competition is not None and (competition.organizer_id == user_id or row.is_admin))
    )
    if not readable:
        raise NotFound("World not found.", code="world_not_found")
    return build_view(world, deps.market_data, deps.clock(), competition=competition)
