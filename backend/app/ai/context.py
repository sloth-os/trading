"""The context a tool call runs in: who acts, in which world, on which account, with which limits.

A :class:`ToolContext` is built once per conversation turn or agent run (:func:`build_tool_context`) and
handed to every tool executor. It is the tools' only source of authority: the acting user comes from
here, never from model output, and so do the trade permission and the hard risk limits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.errors import ValidationFailed
from app.db.session import Database
from app.sim.market_view import WorldMarket
from app.sim.worlds import WorldView

if TYPE_CHECKING:
    from app.sim.service import Simulator
    from app.workbench.screen import Screener
    from app.workbench.strategies import StrategyService

__all__ = [
    "MAX_RESULT_BYTES",
    "ORDER_TYPES",
    "RiskLimits",
    "ToolContext",
    "TradePermission",
    "build_tool_context",
]

#: Size cap of one tool result after truncation (UTF-8 bytes of the compact JSON).
MAX_RESULT_BYTES: Final = 8192
ORDER_TYPES: Final = ("market", "limit", "stop", "stop_limit", "trailing_stop")
OrderTypeName = Literal["market", "limit", "stop", "stop_limit", "trailing_stop"]


class TradePermission(StrEnum):
    """What trade tools may do: nothing, create a proposal for the user, or submit orders."""

    NONE = "none"
    PROPOSE = "propose"
    EXECUTE = "execute"


class RiskLimits(BaseModel):
    """Hard limits checked in code before a model-originated order goes anywhere.

    Fractions are of the account's equity at the time of the check. The model cannot change them.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: ``None`` = any tradable symbol of the world.
    allowed_symbols: tuple[str, ...] | None = None
    allowed_order_types: tuple[OrderTypeName, ...] = ORDER_TYPES
    allow_short: bool = False
    max_order_pct: float = Field(default=0.10, gt=0, le=1)
    max_position_pct: float = Field(default=0.25, gt=0, le=1)
    max_gross_leverage: float = Field(default=1.0, gt=0, le=4)
    max_orders_per_run: int = Field(default=5, ge=1, le=50)
    max_orders_per_day: int = Field(default=20, ge=1, le=500)
    daily_loss_limit_pct: float = Field(default=0.05, gt=0, le=1)
    max_drawdown_pct: float = Field(default=0.25, gt=0, le=1)


@dataclass(slots=True)
class ToolContext:
    user_id: int
    simulator: Simulator
    #: Market data clipped to the world's clock: the only market data source of the tools.
    market: WorldMarket
    db: Database
    #: The account the conversation or agent is bound to; ``None`` lets tools address any of the
    #: user's accounts in this world.
    account_id: int | None = None
    permission: TradePermission = TradePermission.NONE
    #: Order source tag: ``copilot`` or ``agent``.
    source: Literal["copilot", "agent"] = "copilot"
    #: Where the orders come from, for example ``thread:12`` or ``agent:3:run:40``.
    source_ref: str = ""
    risk: RiskLimits = field(default_factory=RiskLimits)
    strategies: StrategyService | None = None
    screener: Screener | None = None
    #: Highest equity the automation has seen (drawdown stop); ``None`` = not tracked.
    peak_equity: float | None = None
    max_result_bytes: int = MAX_RESULT_BYTES
    proposal_ttl: timedelta = timedelta(hours=24)
    # ---- state of the current run, written by the trade tools
    #: Orders and proposals created in this run (counts against ``max_orders_per_run``).
    orders_placed: int = 0
    order_ids: list[int] = field(default_factory=list)
    proposal_ids: list[int] = field(default_factory=list)
    #: Set when a circuit breaker tripped (for example ``max_drawdown``): the owner should pause.
    halted_reason: str = ""

    @property
    def world(self) -> WorldView:
        return self.market.view

    @property
    def as_of(self) -> datetime:
        """The world's present: no tool reads data after it."""
        return self.market.view.now


async def build_tool_context(
    simulator: Simulator,
    db: Database,
    user_id: int,
    *,
    world_id: int = 1,
    account_id: int | None = None,
    permission: TradePermission = TradePermission.NONE,
    source: Literal["copilot", "agent"] = "copilot",
    source_ref: str = "",
    risk: RiskLimits | None = None,
    strategies: StrategyService | None = None,
    screener: Screener | None = None,
    peak_equity: float | None = None,
) -> ToolContext:
    """A context for ``user_id`` in a world they may use (404 otherwise).

    With ``account_id`` the context is bound to that account, which must belong to the user (404) and
    live in the world named by ``world_id``.
    """
    market = await simulator.market_for(user_id, world_id)
    if account_id is not None:
        account = await simulator.accounts.get(user_id, account_id)
        if account.world_id != market.view.id:
            raise ValidationFailed(
                "The account belongs to another world than the one this conversation looks at.",
                code="account_world_mismatch",
                details={"account_world_id": account.world_id, "world_id": market.view.id},
            )
    return ToolContext(
        user_id=user_id,
        simulator=simulator,
        market=market,
        db=db,
        account_id=account_id,
        permission=permission,
        source=source,
        source_ref=source_ref,
        risk=risk or RiskLimits(),
        strategies=strategies,
        screener=screener,
        peak_equity=peak_equity,
    )
