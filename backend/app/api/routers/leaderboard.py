"""The opt-in leaderboard of the live world."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_context, rate_limit_user, require_scope
from app.api.schemas.sim import LeaderboardEntryOut, LeaderboardOut
from app.api.state import AppContext
from app.db.models import User
from app.marketdata.api import MarketData
from app.sim.leaderboard import MIN_SESSIONS, Leaderboard, LeaderboardEntry

__all__ = ["Board", "get_leaderboard", "router"]

router = APIRouter(prefix="/leaderboard", tags=["leaderboard"])

_SERVICE = "leaderboard"


def get_leaderboard(ctx: Annotated[AppContext, Depends(get_context)]) -> Leaderboard:
    """The application's leaderboard service (created on first use; replaceable through the context)."""
    board = ctx.services.get(_SERVICE)
    if not isinstance(board, Leaderboard):

        async def risk_free_rate() -> float:
            market_data = ctx.market_data
            return await market_data.risk_free_rate() if isinstance(market_data, MarketData) else 0.0

        board = Leaderboard(ctx.db, risk_free_rate=risk_free_rate, mode=lambda: ctx.data_mode)
        ctx.services[_SERVICE] = board
    return board


Board = Annotated[Leaderboard, Depends(get_leaderboard)]


def _entry_out(entry: LeaderboardEntry, user_id: int) -> LeaderboardEntryOut:
    result = entry.standing
    return LeaderboardEntryOut(
        rank=entry.rank,
        account_id=entry.account_id,
        account_name=entry.account_name,
        trader=entry.trader,
        return_pct=result.return_pct,
        max_drawdown=result.max_drawdown,
        sharpe=result.sharpe,
        sessions=result.sessions,
        age_sessions=result.age_sessions,
        attempts=entry.attempts,
        since_ts=result.since_ts,
        is_mine=entry.user_id == user_id,
    )


@router.get("", response_model=LeaderboardOut, dependencies=[Depends(rate_limit_user("expensive"))])
async def get_leaderboard_standings(
    user: Annotated[User, require_scope("read")],
    board: Board,
    period: Annotated[Literal["1m", "3m", "ytd", "all"], Query()] = "all",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> LeaderboardOut:
    """Public live-world accounts ranked by time-weighted return over `period`.

    Only accounts whose owner opted in (`is_public`) appear, and only after 5 completed sessions of their record. It
    begins when they are opened or reset, or with the first close after they were made public. `attempts` tells how
    many records the trader has begun here, also with accounts that are not public any more. The caller's own entries are
    always included, even below `limit`.
    """
    standings = await board.standings(period)
    entries = [entry for entry in standings.entries if entry.rank <= limit or entry.user_id == user.id]
    return LeaderboardOut(
        period=period,
        min_sessions=MIN_SESSIONS,
        generated_at=standings.generated_at,
        entries=[_entry_out(entry, user.id) for entry in entries],
        pending_account_ids=[account_id for account_id, owner in standings.pending if owner == user.id],
    )
