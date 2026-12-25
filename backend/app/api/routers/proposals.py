"""Trade proposals: orders the copilot or an agent wants, waiting for the user's decision."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query

from app.ai.proposals import ProposalService
from app.api.deps import Pagination, id_page, principal_with_scope, rate_limit_user, require_scope
from app.api.routers.llm import ai_service
from app.api.routers.trading import order_source
from app.api.schemas.ai import ProposalOut
from app.api.schemas.common import Page
from app.db.models import User
from app.identity.service import Principal

__all__ = ["router"]

router = APIRouter(prefix="/proposals", tags=["proposals"])

Proposals = Annotated[ProposalService, ai_service("proposals")]

StatusFilter = Literal["pending", "approved", "rejected", "expired", "executed", "failed", "all"]


@router.get("", response_model=Page[ProposalOut])
async def list_proposals(
    user: Annotated[User, require_scope("read")],
    proposals: Proposals,
    page: Pagination,
    status: Annotated[StatusFilter, Query(description="Default: the proposals still awaiting a decision.")] = "pending",
    account_id: Annotated[int | None, Query(ge=1)] = None,
    source_id: Annotated[
        str | None, Query(max_length=64, description="Made in one place: `thread:<id>` or `agent:<id>:run:<id>`.")
    ] = None,
) -> Page[ProposalOut]:
    """The caller's trade proposals, newest first. Proposals whose time is over are expired first."""
    rows, next_id = await proposals.list_proposals(
        user.id,
        status=None if status == "all" else status,
        account_id=account_id,
        source_id=source_id,
        limit=page.limit,
        before_id=page.before_id,
    )
    return id_page([ProposalOut.model_validate(row) for row in rows], next_id)


@router.post("/{proposal_id}/approve", response_model=ProposalOut, dependencies=[Depends(rate_limit_user("write"))])
async def approve_proposal(
    proposal_id: int, principal: Annotated[Principal, principal_with_scope("trade")], proposals: Proposals
) -> ProposalOut:
    """Approve a pending proposal. Its orders are checked again against the account as it is now (the
    simulator's rules and the risk limits) and submitted in the proposal's world with source `copilot`
    or `agent`. The answer is the proposal in status `executed` (at least one order went through) or
    `failed`, with the outcome of every entry in `result.entries`. 409 `proposal_expired` /
    `proposal_not_pending` when it can no longer be decided; 403 `competition_automation_not_allowed` for an API
    token in a competition without bots."""
    return ProposalOut.model_validate(
        await proposals.approve(principal.user.id, proposal_id, by=order_source(principal))
    )


@router.post("/{proposal_id}/reject", response_model=ProposalOut, dependencies=[Depends(rate_limit_user("write"))])
async def reject_proposal(
    proposal_id: int, user: Annotated[User, require_scope("ai")], proposals: Proposals
) -> ProposalOut:
    """Decline a pending proposal; nothing is traded."""
    return ProposalOut.model_validate(await proposals.reject(user.id, proposal_id))
