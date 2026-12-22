"""Request and response models of the competition routes.

Fields ending in ``_at`` are wall time; ``now_ts`` and the points of the equity lines are world time.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from app.api.schemas.common import ApiModel, DecimalStr, RequestModel, UtcDateTime

__all__ = [
    "CompetitionCreateIn",
    "CompetitionCreatedOut",
    "CompetitionJoinIn",
    "CompetitionLineOut",
    "CompetitionOut",
    "CompetitionPointOut",
    "CompetitionRulesOut",
    "CompetitionStandingOut",
    "CompetitionStandingsOut",
    "CompetitionUpdateIn",
    "JoinCodeOut",
]

Market = Literal["live", "history", "generated"]
State = Literal["scheduled", "running", "settling", "finished"]
Name = Annotated[str, Field(min_length=1, max_length=100)]
Description = Annotated[str, Field(max_length=2000)]
Symbol = Annotated[str, Field(min_length=1, max_length=32)]


class CompetitionRulesOut(ApiModel):
    account_kind: Literal["cash", "margin"]
    starting_cash: DecimalStr
    #: Costs, shorting and leverage of every account, as in ``AccountOut.settings``.
    settings: dict[str, Any]
    #: The only symbols that may be traded; ``null`` = every symbol of the market.
    symbols: list[str] | None
    #: Strategy bots and orders sent with an API token.
    allow_bots: bool
    allow_agents: bool
    #: Whether one can join after the start.
    late_join: bool


class CompetitionOut(ApiModel):
    id: int
    name: str
    description: str
    #: ``live``: the live world; ``history``: a replay of real history; ``generated``: a generated market of its own.
    market: Market
    visibility: Literal["public", "private"]
    #: ``settling``: the end has passed and the final standings are being made.
    state: State
    rules: CompetitionRulesOut
    world_id: int
    #: The present of the competition's world.
    now_ts: UtcDateTime
    #: The window of a live competition.
    start_at: UtcDateTime | None
    end_at: UtcDateTime | None
    #: The first and the last session of a replay, and the session its clock stands at.
    first_session: date | None
    final_session: date | None
    last_session: date | None
    members: int
    max_members: int
    #: Display name of the organizer; ``null`` when the user no longer exists.
    organizer: str | None
    is_organizer: bool
    #: Whether the caller may change the competition and move its clock (the organizer, administrators).
    can_manage: bool
    is_member: bool
    #: The caller has left after the start.
    withdrawn: bool
    #: The caller's own account in the competition.
    account_id: int | None
    finished_at: UtcDateTime | None
    created_at: UtcDateTime


class CompetitionCreatedOut(CompetitionOut):
    #: The code that lets others join a private competition. It is shown here only.
    join_code: str | None


class CompetitionCreateIn(RequestModel):
    name: Name
    description: Description = ""
    market: Market
    visibility: Literal["public", "private"] = "public"
    #: Live competitions: the window in wall time.
    start_at: UtcDateTime | None = None
    end_at: UtcDateTime | None = None
    #: Replays: the first and the last day.
    start: date | None = None
    end: date | None = None
    calendar: Literal["XNYS", "24x7"] = "XNYS"
    account_kind: Literal["cash", "margin"] = "cash"
    #: Defaults to the installation's starting cash.
    starting_cash: Annotated[DecimalStr, Field(gt=0)] | None = None
    #: Trading rules as for an account; the liquidity guard is always on in the live world.
    settings: dict[str, Any] | None = None
    symbols: Annotated[list[Symbol], Field(min_length=1, max_length=50)] | None = None
    allow_bots: bool = True
    allow_agents: bool = True
    late_join: bool = False

    @model_validator(mode="after")
    def _one_window(self) -> Self:
        if self.market == "live" and (self.start is not None or self.end is not None):
            raise ValueError("a live competition takes start_at and end_at, not start and end")
        if self.market != "live" and (self.start_at is not None or self.end_at is not None):
            raise ValueError("a replay takes start and end, not start_at and end_at")
        return self


class CompetitionUpdateIn(RequestModel):
    """Everything else is fixed when the competition is created."""

    name: Name | None = None
    description: Description | None = None
    #: The window of a live competition can move until it starts.
    start_at: UtcDateTime | None = None
    end_at: UtcDateTime | None = None


class CompetitionJoinIn(RequestModel):
    code: Annotated[str, Field(min_length=1, max_length=64)]


class JoinCodeOut(ApiModel):
    #: Shown here only; earlier codes no longer work.
    join_code: str


class CompetitionStandingOut(ApiModel):
    #: Equal results share a rank; ``null`` for members who have withdrawn.
    rank: int | None
    #: The member's display name (their user name when none is set).
    name: str
    is_me: bool
    withdrawn: bool
    equity: DecimalStr
    #: Return on the starting cash (a fraction).
    return_pct: float
    #: Largest fall from a peak between session closes, a non-positive fraction.
    max_drawdown: float
    #: Orders executed at least in part.
    trades: int


class CompetitionPointOut(ApiModel):
    ts: UtcDateTime
    equity: float


class CompetitionLineOut(ApiModel):
    #: Index of the member in ``entries``.
    entry: int
    points: list[CompetitionPointOut]


class CompetitionStandingsOut(ApiModel):
    state: State
    #: True once the standings are stored and do not change any more.
    final: bool
    as_of_ts: UtcDateTime
    entries: list[CompetitionStandingOut]
    #: Equity over time of the leaders and of the caller.
    lines: list[CompetitionLineOut]
