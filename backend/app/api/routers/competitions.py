"""Competitions: games among the users of the installation on equal terms."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import Pagination, id_page, rate_limit_user, require_scope
from app.api.routers.accounts import standstill_out
from app.api.routers.worlds import Sim
from app.api.schemas.common import Page
from app.api.schemas.competitions import (
    CompetitionCreatedOut,
    CompetitionCreateIn,
    CompetitionJoinIn,
    CompetitionLineOut,
    CompetitionOut,
    CompetitionPointOut,
    CompetitionRulesOut,
    CompetitionStandingOut,
    CompetitionStandingsOut,
    CompetitionUpdateIn,
    JoinCodeOut,
)
from app.db.models import User
from app.sim.competitions import CompetitionCreate, CompetitionUpdate, CompetitionView, Standings

__all__ = ["router"]

router = APIRouter(prefix="/competitions", tags=["competitions"])


def _fields(view: CompetitionView) -> dict[str, Any]:
    row, rules, world = view.competition, view.rules, view.world
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "market": view.market,
        "visibility": row.visibility,
        "state": view.state,
        "rules": CompetitionRulesOut(
            account_kind="margin" if row.account_kind == "margin" else "cash",
            starting_cash=row.starting_cash,
            settings=dict(rules.settings),
            symbols=None if rules.symbols is None else list(rules.symbols),
            allow_bots=rules.allow_bots,
            allow_agents=rules.allow_agents,
            late_join=rules.late_join,
            max_position_pct=None if rules.max_position_pct is None else float(rules.max_position_pct),
            min_price=rules.min_price,
            min_trades=rules.min_trades,
            rank_by=rules.rank_by,
        ),
        "world_id": world.id,
        "now_ts": world.now,
        "start_at": row.start_at,
        "end_at": row.end_at,
        "first_session": view.first_session,
        "final_session": world.end,
        "last_session": world.last_session,
        "calendar": None if world.is_live else world.calendar,
        "members": view.members,
        "max_members": view.max_members,
        "organizer": view.organizer,
        "is_organizer": view.is_organizer,
        "can_manage": view.can_manage,
        "is_member": view.is_member,
        "withdrawn": view.withdrawn,
        "account_id": view.account_id,
        "finished_at": row.finished_at,
        "created_at": row.created_at,
    }


def _out(view: CompetitionView) -> CompetitionOut:
    return CompetitionOut(**_fields(view))


def _standings_out(standings: Standings, user_id: int) -> CompetitionStandingsOut:
    return CompetitionStandingsOut(
        state=standings.state,
        final=standings.state == "finished",
        as_of_ts=standings.as_of,
        entries=[
            CompetitionStandingOut(
                rank=item.rank,
                unranked=item.unranked,
                trades_missing=item.trades_missing,
                name=item.name,
                is_me=item.user_id == user_id,
                withdrawn=item.withdrawn,
                equity=item.equity,
                return_pct=item.return_pct,
                excess_return=item.excess_return,
                max_drawdown=item.max_drawdown,
                trades=item.trades,
            )
            for item in standings.entries
        ],
        ranked_by=standings.ranked_by,
        benchmark=standings.benchmark,
        lines=[
            CompetitionLineOut(
                entry=line.entry, points=[CompetitionPointOut(ts=ts, equity=equity) for ts, equity in line.points]
            )
            for line in standings.lines
        ],
        standstill=standstill_out(standings.still),
    )


@router.get("", response_model=Page[CompetitionOut])
async def list_competitions(
    user: Annotated[User, require_scope("read")],
    sim: Sim,
    page: Pagination,
    mine: Annotated[bool, Query(description="Only competitions the caller organizes or has joined.")] = False,
) -> Page[CompetitionOut]:
    """Public competitions and the caller's own, newest first. Administrators see all of them."""
    views, next_id = await sim.competitions.page(user.id, mine=mine, limit=page.limit, before_id=page.before_id)
    return id_page([_out(view) for view in views], next_id)


@router.post(
    "",
    response_model=CompetitionCreatedOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def create_competition(
    body: CompetitionCreateIn, user: Annotated[User, require_scope("trade")], sim: Sim
) -> CompetitionCreatedOut:
    """Create a competition. The answer to a private one holds its join code, which is not shown again.

    The organizer does not take part automatically. `history` and `generated` create a replay world for the
    competition; its clock (`/worlds/{world_id}/...`) is moved by the organizer only.
    """
    view, code = await sim.competitions.create(
        user.id,
        CompetitionCreate(
            name=body.name,
            description=body.description,
            market=body.market,
            visibility=body.visibility,
            start_at=body.start_at,
            end_at=body.end_at,
            start=body.start,
            end=body.end,
            calendar=body.calendar,
            account_kind=body.account_kind,
            starting_cash=body.starting_cash,
            settings=body.settings or {},
            symbols=body.symbols,
            allow_bots=body.allow_bots,
            allow_agents=body.allow_agents,
            late_join=body.late_join,
            max_position_pct=body.max_position_pct,
            min_price=body.min_price,
            min_trades=body.min_trades,
            rank_by=body.rank_by,
        ),
    )
    return CompetitionCreatedOut(**_fields(view), join_code=code)


@router.post("/join", response_model=CompetitionOut, dependencies=[Depends(rate_limit_user("join"))])
async def join_competition_with_code(
    body: CompetitionJoinIn, user: Annotated[User, require_scope("trade")], sim: Sim
) -> CompetitionOut:
    """Join a private competition. A code that fits none answers 404 `invalid_join_code`, whatever exists.

    Few attempts are allowed: 10 in a burst, then one a minute, together with `/competitions/find`.
    """
    return _out(await sim.competitions.join_with_code(user.id, body.code))


@router.post("/find", response_model=CompetitionOut, dependencies=[Depends(rate_limit_user("join"))])
async def find_competition_with_code(
    body: CompetitionJoinIn, user: Annotated[User, require_scope("trade")], sim: Sim
) -> CompetitionOut:
    """The private competition that a join code opens, without joining: its rules can be read first.

    A code that fits none answers 404 `invalid_join_code`. The attempts count together with those of
    `/competitions/join`.
    """
    return _out(await sim.competitions.find_with_code(user.id, body.code))


@router.get("/{competition_id}", response_model=CompetitionOut)
async def get_competition(
    competition_id: int, user: Annotated[User, require_scope("read")], sim: Sim
) -> CompetitionOut:
    return _out(await sim.competitions.get(user.id, competition_id))


@router.patch("/{competition_id}", response_model=CompetitionOut, dependencies=[Depends(rate_limit_user("write"))])
async def update_competition(
    competition_id: int, body: CompetitionUpdateIn, user: Annotated[User, require_scope("trade")], sim: Sim
) -> CompetitionOut:
    """Rename or describe a competition until it ends; move the window of a live one until it starts.

    Organizer and administrators only. The rules of the game cannot be changed.
    """
    view = await sim.competitions.update(
        user.id,
        competition_id,
        CompetitionUpdate(name=body.name, description=body.description, start_at=body.start_at, end_at=body.end_at),
    )
    return _out(view)


@router.delete(
    "/{competition_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_user("write"))]
)
async def delete_competition(competition_id: int, user: Annotated[User, require_scope("trade")], sim: Sim) -> None:
    """Delete a competition with its accounts.

    The organizer can do that before the start and while nobody else has taken part (409
    `competition_has_members` otherwise), an administrator always.
    """
    await sim.competitions.delete(user.id, competition_id)


@router.post("/{competition_id}/join", response_model=CompetitionOut, dependencies=[Depends(rate_limit_user("write"))])
async def join_competition(
    competition_id: int, user: Annotated[User, require_scope("trade")], sim: Sim
) -> CompetitionOut:
    """Join a public competition, or one that the caller organizes. The account is opened with it."""
    return _out(await sim.competitions.join(user.id, competition_id))


@router.post(
    "/{competition_id}/leave",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def leave_competition(competition_id: int, user: Annotated[User, require_scope("trade")], sim: Sim) -> None:
    """Leave. Before the start the account is removed; later it is closed and the member is listed as withdrawn."""
    await sim.competitions.leave(user.id, competition_id)


@router.post(
    "/{competition_id}/join-code", response_model=JoinCodeOut, dependencies=[Depends(rate_limit_user("write"))]
)
async def renew_competition_join_code(
    competition_id: int, user: Annotated[User, require_scope("trade")], sim: Sim
) -> JoinCodeOut:
    """Make a new join code; the previous one stops working at once."""
    return JoinCodeOut(join_code=await sim.competitions.new_code(user.id, competition_id))


@router.get(
    "/{competition_id}/standings",
    response_model=CompetitionStandingsOut,
    dependencies=[Depends(rate_limit_user("standings"))],
)
async def get_competition_standings(
    competition_id: int, user: Annotated[User, require_scope("read")], sim: Sim
) -> CompetitionStandingsOut:
    """The ranking for members, the organizer and administrators: by return on the starting cash, or by the difference
    between that return and the benchmark's since the member's own start (`rules.rank_by`).

    Members with fewer executed orders than `rules.min_trades` follow the others without a rank, then those who left.
    Positions and orders of others are never part of it.
    """
    return _standings_out(await sim.competitions.standings(user.id, competition_id), user.id)
