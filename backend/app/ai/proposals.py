"""Trade proposals: orders the copilot or an agent wants, waiting for the user's decision.

The trade tools write a proposal instead of an order when the conversation or agent may only *propose*
(:mod:`app.ai.tools.trading`). Nothing reaches the order book until the owner approves; approval
re-validates every entry against the account as it is **now** (the simulator's preview and the hard risk
limits) and submits it through the order service in the proposal's world, tagged with the proposal's
source (``copilot`` or ``agent``).

A proposal expires after its wall-clock lifetime, and in a replay world as soon as the world's clock has
moved past the instant the proposal was made for: its prices and sizes belonged to that bar.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any, Final, Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.context import RiskLimits, TradePermission, build_tool_context
from app.ai.risk import check_order
from app.ai.settling import uninterrupted
from app.ai.tools.trading import request_from_entry
from app.core.clock import iso_z, utcnow
from app.core.errors import AppError, Conflict, NotFound
from app.core.events import Event, EventBus
from app.db.models import Order, TradeProposal
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.sim.service import Simulator

__all__ = ["PROPOSAL_STATUSES", "ProposalService", "RiskResolver", "proposal_payload"]

log = logging.getLogger(__name__)

PROPOSAL_STATUSES: Final = ("pending", "approved", "rejected", "expired", "executed", "failed")
_ORDER_SOURCES: Final[dict[str, Literal["copilot", "agent"]]] = {"chat": "copilot", "agent": "agent"}
_MAX_PAGE: Final = 200

#: ``(user_id, source_id) -> (risk limits, peak equity)`` of the agent a proposal came from; ``None``
#: when that agent no longer exists.
RiskResolver = Callable[[int, str], Awaitable[tuple[RiskLimits, float | None] | None]]


def proposal_payload(row: TradeProposal) -> dict[str, Any]:
    """The proposal as the ``proposal.created`` stream event carries it."""

    def stamp(value: datetime | None) -> str | None:
        return None if value is None else iso_z(value)

    return {
        "id": row.id,
        "account_id": row.account_id,
        "source_type": row.source_type,
        "source_id": row.source_id,
        "orders": list(row.orders),
        "rationale": row.rationale,
        "status": row.status,
        "result": dict(row.result),
        "world_ts": stamp(row.world_ts),
        "expires_at": stamp(row.expires_at),
        "decided_at": stamp(row.decided_at),
        "created_at": stamp(row.created_at),
    }


class ProposalService:
    """Proposals are only ever read through ``user_id`` filters: another user's proposal answers 404."""

    def __init__(
        self,
        db: Database,
        simulator: Simulator,
        bus: EventBus,
        *,
        clock: Callable[[], datetime] = utcnow,
        agent_risk: RiskResolver | None = None,
    ) -> None:
        self._db = db
        self._sim = simulator
        self._bus = bus
        self._clock = clock
        self._agent_risk = agent_risk

    def set_agent_risk(self, resolver: RiskResolver | None) -> None:
        """Where the limits of agent proposals come from at approval time."""
        self._agent_risk = resolver

    # ------------------------------------------------------------------ events

    def _announce(self, user_id: int, proposal_id: int, status: str) -> None:
        self._bus.publish(Event("proposal", {"proposal_id": proposal_id, "status": status}, user_id))

    async def announce_created(self, user_id: int, proposal_ids: Sequence[int]) -> list[TradeProposal]:
        """Publish ``proposal`` events for proposals a tool just wrote; returns the rows."""
        if not proposal_ids:
            return []
        async with self._db.read_session() as session:
            rows = list(
                await session.scalars(
                    select(TradeProposal)
                    .where(TradeProposal.user_id == user_id, TradeProposal.id.in_(list(proposal_ids)))
                    .order_by(TradeProposal.id)
                )
            )
        for row in rows:
            self._announce(user_id, row.id, row.status)
        return rows

    # ------------------------------------------------------------------ expiry

    async def _outdated(self, user_id: int | None, rows: Sequence[TradeProposal], now: datetime) -> list[int]:
        """Ids of pending proposals whose time is over (wall clock, or the replay world moved on)."""
        expired: list[int] = []
        world_now: dict[int, datetime | None] = {}
        for row in rows:
            if row.expires_at is not None and row.expires_at <= now:
                expired.append(row.id)
                continue
            if row.world_ts is None:
                continue
            if row.account_id not in world_now:
                world_now[row.account_id] = await self._replay_clock(row.user_id if user_id is None else user_id, row)
            present = world_now[row.account_id]
            if present is not None and present > row.world_ts:
                expired.append(row.id)
        return expired

    async def _replay_clock(self, user_id: int, row: TradeProposal) -> datetime | None:
        """The present of the proposal's world when it is a replay world, else ``None``."""
        try:
            account = await self._sim.accounts.get(user_id, row.account_id)
            view = await self._sim.worlds.view(user_id, account.world_id)
        except NotFound:
            return None
        return view.now if view.is_replay else None

    async def _expire(self, ids: Sequence[int], now: datetime) -> int:
        if not ids:
            return 0
        async with self._db.write_session() as session:
            rows = list(
                await session.scalars(
                    select(TradeProposal).where(TradeProposal.id.in_(list(ids)), TradeProposal.status == "pending")
                )
            )
            for row in rows:
                row.status = "expired"
                row.decided_at = now
            expired = [(row.user_id, row.id) for row in rows]
        for owner_id, proposal_id in expired:
            self._announce(owner_id, proposal_id, "expired")
        return len(expired)

    async def expire_due(self, user_id: int | None = None) -> int:
        """Mark outdated pending proposals (of one user, or of everybody) as expired; returns how many."""
        now = self._clock()
        statement = select(TradeProposal).where(TradeProposal.status == "pending")
        if user_id is not None:
            statement = statement.where(TradeProposal.user_id == user_id)
        async with self._db.read_session() as session:
            pending = list(await session.scalars(statement.order_by(TradeProposal.id)))
        return await self._expire(await self._outdated(user_id, pending, now), now)

    # ------------------------------------------------------------------ reads

    async def list_proposals(
        self,
        user_id: int,
        *,
        status: str | None = "pending",
        account_id: int | None = None,
        source_id: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ) -> tuple[list[TradeProposal], int | None]:
        """The user's proposals, newest first (``status=None``: every status), of one conversation or one run of an agent
        with ``source_id``. Outdated ones are expired first, so a pending proposal in the answer can still be approved."""
        await self.expire_due(user_id)
        limit = max(1, min(limit, _MAX_PAGE))
        statement = select(TradeProposal).where(TradeProposal.user_id == user_id)
        if status is not None:
            statement = statement.where(TradeProposal.status == status)
        if account_id is not None:
            statement = statement.where(TradeProposal.account_id == account_id)
        if source_id is not None:
            statement = statement.where(TradeProposal.source_id == source_id)
        if before_id is not None:
            statement = statement.where(TradeProposal.id < before_id)
        async with self._db.read_session() as session:
            rows = list(await session.scalars(statement.order_by(TradeProposal.id.desc()).limit(limit + 1)))
        if len(rows) > limit:
            return rows[:limit], rows[limit - 1].id
        return rows, None

    async def get(self, user_id: int, proposal_id: int) -> TradeProposal:
        async with self._db.read_session() as session:
            row = await session.get(TradeProposal, proposal_id)
        if row is None or row.user_id != user_id:
            raise NotFound("Proposal not found.", code="proposal_not_found")
        return row

    # ------------------------------------------------------------------ decisions

    async def _decide(self, user_id: int, proposal_id: int, status: str) -> TradeProposal:
        """Move a pending proposal to ``status`` atomically (404 / 409 ``proposal_expired`` /
        409 ``proposal_not_pending``)."""
        row = await self.get(user_id, proposal_id)
        now = self._clock()
        if row.status == "pending" and await self._outdated(user_id, [row], now):
            await self._expire([row.id], now)
            raise Conflict(
                "The proposal has expired: the market has moved on since it was made.", code="proposal_expired"
            )
        async with self._db.write_session() as session:
            claimed = await session.execute(
                update(TradeProposal)
                .where(
                    TradeProposal.id == proposal_id,
                    TradeProposal.user_id == user_id,
                    TradeProposal.status == "pending",
                )
                .values(status=status, decided_at=now)
            )
            if claimed.rowcount != 1:  # type: ignore[attr-defined]
                raise Conflict(
                    f"The proposal is already {row.status}.",
                    code="proposal_expired" if row.status == "expired" else "proposal_not_pending",
                    details={"status": row.status},
                )
        return await self.get(user_id, proposal_id)

    async def reject(self, user_id: int, proposal_id: int) -> TradeProposal:
        """Decline a pending proposal; nothing is traded."""
        row = await self._decide(user_id, proposal_id, "rejected")
        self._announce(user_id, row.id, row.status)
        return row

    async def approve(self, user_id: int, proposal_id: int, *, by: str = "user") -> TradeProposal:
        """Approve a pending proposal and carry its entries out, in order.

        Every ``submit`` entry is previewed and risk-checked against the account as it is now, then
        submitted (idempotently) with the proposal's source; ``cancel`` entries cancel the order. The
        outcome of each entry is stored in ``result["entries"]``. The proposal ends as ``executed`` when
        at least one entry went through and as ``failed`` when none did. Once claimed, the approval runs to
        its end even when the request is cancelled. While the account stands still the proposal stays pending
        (409 ``price_kind_mismatch``), and so it does when a script approves it (``by="api"``) in a competition
        that does not let scripts trade.
        """
        await self._sim.accounts.require_trading((await self.get(user_id, proposal_id)).account_id, source=by)
        return await uninterrupted(self._approve(user_id, proposal_id))

    async def _approve(self, user_id: int, proposal_id: int) -> TradeProposal:
        row = await self._decide(user_id, proposal_id, "approved")
        self._announce(user_id, row.id, "approved")
        outcomes: list[dict[str, Any]] | None  # None: the books have to tell
        try:
            outcomes = await self._execute(user_id, row)
        except DatabaseUnavailable as exc:
            log.warning("proposal %s was interrupted: %s", row.id, exc)
            outcomes = None
        except AppError as exc:
            outcomes = [{"index": 0, "action": "", "status": "failed", "error": _error(exc)}]
        except Exception:
            log.exception("executing proposal %s failed", row.id)
            outcomes = [
                {
                    "index": 0,
                    "action": "",
                    "status": "failed",
                    "error": {"code": "internal_error", "message": "The proposal could not be executed."},
                }
            ]

        async def store() -> str:
            async with self._db.write_session() as session:
                stored = await session.get(TradeProposal, proposal_id)
                if stored is None:
                    raise NotFound("Proposal not found.", code="proposal_not_found")
                if outcomes is None:
                    await _close_by_the_book(session, stored, "The database was away during the approval.")
                else:
                    _close(stored, outcomes)
                return stored.status

        # However long the database is away: nobody else closes the proposal before the next start.
        status = await self._db.persistently(store)
        self._announce(user_id, proposal_id, status)
        return await self.get(user_id, proposal_id)

    async def recover(self) -> int:
        """Close proposals a previous process was carrying out when it ended; returns how many."""
        async with self._db.write_session() as session:
            rows = list(await session.scalars(select(TradeProposal).where(TradeProposal.status == "approved")))
            for row in rows:
                await _close_by_the_book(session, row, "A restart interrupted the approval.")
            return len(rows)

    async def _limits(self, user_id: int, row: TradeProposal) -> tuple[RiskLimits | None, float | None]:
        if row.source_type == "agent" and self._agent_risk is not None:
            found = await self._agent_risk(user_id, row.source_id)
            if found is not None:
                return found
        return None, None

    async def _execute(self, user_id: int, row: TradeProposal) -> list[dict[str, Any]]:
        account = await self._sim.accounts.get(user_id, row.account_id)
        source = _ORDER_SOURCES.get(row.source_type, "copilot")
        risk, peak = await self._limits(user_id, row)
        ctx = await build_tool_context(
            self._sim,
            self._db,
            user_id,
            world_id=account.world_id,
            account_id=account.id,
            permission=TradePermission.EXECUTE,
            source=source,
            source_ref=row.source_id,
            risk=risk,
            peak_equity=peak,
        )
        outcomes: list[dict[str, Any]] = []
        for index, entry in enumerate(row.orders):
            action = str(entry.get("action", "")) if isinstance(entry, dict) else ""
            outcome: dict[str, Any] = {"index": index, "action": action}
            try:
                if action == "cancel":
                    try:
                        order_id = int(entry["order_id"])
                    except (ValueError, KeyError, TypeError) as exc:
                        raise AppError("The proposal entry names no order.", code="invalid_entry") from exc
                    order = await self._sim.orders.cancel(user_id, account.id, order_id)
                    outcome.update(status="cancelled", order_id=order.id)
                else:
                    try:
                        request = request_from_entry(entry, source=source, source_ref=row.source_id, note=row.rationale)
                    except (ValueError, KeyError, TypeError) as exc:
                        raise AppError("The proposal entry is not a valid order.", code="invalid_entry") from exc
                    request = dataclasses.replace(request, client_order_id=_client_order_id(row.id, index))
                    async with self._sim.guard.decision(account.id):
                        detail = await self._sim.accounts.detail(user_id, account.id)
                        preview = await self._sim.orders.preview(user_id, account.id, request)
                        if not preview.accepted:
                            raise AppError(
                                f"The simulator would reject this order now: {preview.reject_reason.replace('_', ' ')}.",
                                code=preview.reject_reason or "order_rejected",
                                details=dict(preview.reject_details),
                                status_code=422,
                            )
                        await check_order(ctx, account.id, request, preview, detail)
                        result = await self._sim.orders.submit(user_id, account.id, request)
                    ctx.orders_placed += 1
                    outcome.update(status="submitted", order_id=result.order.id)
            except AppError as exc:
                outcome.update(status="failed", error=_error(exc))
            outcomes.append(outcome)
        return outcomes


def _client_order_id(proposal_id: int, index: int) -> str:
    return f"proposal-{proposal_id}-{index}"


def _close(row: TradeProposal, outcomes: list[dict[str, Any]]) -> None:
    """Store the outcome of every entry and the status that follows from them."""
    row.status = "executed" if any(outcome["status"] != "failed" for outcome in outcomes) else "failed"
    order_ids = [outcome["order_id"] for outcome in outcomes if outcome.get("order_id") is not None]
    row.result = {"entries": outcomes, "order_ids": order_ids}


async def _close_by_the_book(session: AsyncSession, row: TradeProposal, interruption: str) -> None:
    """Close a proposal whose approval was interrupted. The orders that reached the book are found by the client
    order ids of their entries; the other entries failed because of ``interruption``."""
    names = {_client_order_id(row.id, index): index for index in range(len(row.orders))}
    placed = {
        names[order.client_order_id]: order.id
        for order in await session.scalars(
            select(Order).where(Order.account_id == row.account_id, Order.client_order_id.in_(names))
        )
        if order.client_order_id is not None
    }
    outcomes: list[dict[str, Any]] = []
    for index, entry in enumerate(row.orders):
        outcome: dict[str, Any] = {"index": index, "action": str(entry.get("action", ""))}
        if index in placed:
            outcome.update(status="submitted", order_id=placed[index])
        else:
            outcome.update(status="failed", error={"code": "interrupted", "message": interruption})
        outcomes.append(outcome)
    _close(row, outcomes)


def _error(exc: AppError) -> dict[str, Any]:
    body: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.details:
        body["details"] = {key: str(value) for key, value in exc.details.items()}
    return body
