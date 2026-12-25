"""Bots: strategies deployed on paper accounts.

A bot places orders by itself. An API token therefore needs ``trade`` in addition to ``quant`` to create or run
one, to activate it and to change what an active one trades on; pausing, stopping and deleting it need ``quant``
only.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import (
    PageParams,
    Pagination,
    ensure_scope,
    id_page,
    principal_with_scope,
    rate_limit_user,
    require_scope,
)
from app.api.routers.quant import Bots
from app.api.schemas.common import Page
from app.api.schemas.quant import DeploymentIn, DeploymentOut, DeploymentPatch, DeploymentRunOut, DeploymentStatus
from app.core.errors import AppError
from app.db.models import User
from app.identity.service import Principal
from app.workbench.bots import DeploymentCreate, DeploymentUpdate

router = APIRouter(prefix="/deployments", tags=["deployments"])


def _list_position(page: PageParams) -> tuple[int, int] | None:
    match page.position:
        case None:
            return None
        case [int(group), int(deployment_id)] if 0 <= group < 3 and 0 <= deployment_id < 2**63:
            return group, deployment_id
        case _:
            raise AppError("The cursor is not valid.", code="invalid_cursor")


@router.get("", response_model=Page[DeploymentOut])
async def list_deployments(
    user: Annotated[User, require_scope("read")],
    bots: Bots,
    page: Pagination,
    account_id: int | None = None,
    status_: Annotated[DeploymentStatus | None, Query(alias="status")] = None,
) -> Page[DeploymentOut]:
    """The caller's bots: active ones first, stopped ones last, each group newest first."""
    rows, next_position = await bots.list_deployments(
        user.id, account_id=account_id, status=status_, limit=page.limit, after=_list_position(page)
    )
    return id_page([DeploymentOut.model_validate(row) for row in rows], next_position)


@router.post(
    "",
    response_model=DeploymentOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def create_deployment(
    body: DeploymentIn, user: Annotated[User, require_scope("quant", "trade")], bots: Bots
) -> DeploymentOut:
    """Deploy a strategy version on one of the caller's accounts.

    An active bot holds the account's automation slot: 409 `automation_active` when another bot or
    agent already trades the account. The bot evaluates the strategy on every completed bar of the
    account's world and submits its orders with `source = bot`. An API token needs the scopes `quant` and
    `trade`, also for a bot that is created paused.
    """
    row = await bots.create(
        user.id,
        DeploymentCreate(
            name=body.name,
            strategy_id=body.strategy_id,
            account_id=body.account_id,
            version=body.version,
            symbols=body.symbols,
            params=body.params,
            active=body.active,
        ),
    )
    return DeploymentOut.model_validate(row)


@router.get("/{deployment_id}", response_model=DeploymentOut)
async def get_deployment(deployment_id: int, user: Annotated[User, require_scope("read")], bots: Bots) -> DeploymentOut:
    return DeploymentOut.model_validate(await bots.get(user.id, deployment_id))


@router.patch("/{deployment_id}", response_model=DeploymentOut, dependencies=[Depends(rate_limit_user("write"))])
async def update_deployment(
    deployment_id: int, body: DeploymentPatch, caller: Annotated[Principal, principal_with_scope("quant")], bots: Bots
) -> DeploymentOut:
    """Rename, re-parameterize, pause, resume or stop a bot.

    Pausing and stopping give the account's automation slot back; `cancel_orders` also cancels the
    bot's working orders. Resuming claims the slot again (409 `automation_active` when taken).
    An API token also needs the scope `trade` to activate a bot, and to change the version, symbols or
    parameters of one that stays active.
    """
    if body.status == "active":
        ensure_scope(caller, "trade")
    elif body.status is None and any(value is not None for value in (body.version, body.symbols, body.params)):
        if (await bots.get(caller.user.id, deployment_id)).status == "active":
            ensure_scope(caller, "trade")
    row = await bots.update(
        caller.user.id,
        deployment_id,
        DeploymentUpdate(
            name=body.name,
            status=body.status,
            version=body.version,
            symbols=body.symbols,
            params=body.params,
            cancel_orders=body.cancel_orders,
        ),
    )
    return DeploymentOut.model_validate(row)


@router.delete(
    "/{deployment_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_user("write"))]
)
async def delete_deployment(
    deployment_id: int,
    user: Annotated[User, require_scope("quant")],
    bots: Bots,
    cancel_orders: Annotated[bool, Query(description="Cancel the bot's working orders too.")] = True,
) -> Response:
    """Delete a bot with its run history. Positions it opened stay on the account."""
    await bots.delete(user.id, deployment_id, cancel_orders=cancel_orders)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{deployment_id}/runs", response_model=Page[DeploymentRunOut])
async def list_deployment_runs(
    deployment_id: int,
    user: Annotated[User, require_scope("read")],
    bots: Bots,
    page: Pagination,
    status_: Annotated[Literal["done", "failed", "skipped"] | None, Query(alias="status")] = None,
) -> Page[DeploymentRunOut]:
    """What the bot evaluated on each bar: the rules that fired, its order ids and rejections."""
    rows, next_id = await bots.runs(user.id, deployment_id, status=status_, limit=page.limit, before_id=page.before_id)
    return id_page([DeploymentRunOut.model_validate(row) for row in rows], next_id)


@router.post("/{deployment_id}/run", response_model=DeploymentRunOut, dependencies=[Depends(rate_limit_user("write"))])
async def run_deployment(
    deployment_id: int, user: Annotated[User, require_scope("quant", "trade")], bots: Bots
) -> DeploymentRunOut:
    """Evaluate an active bot now, on the latest completed bar of its world (409
    `deployment_not_active` otherwise). An API token needs the scopes `quant` and `trade`."""
    return DeploymentRunOut.model_validate(await bots.run_now(user.id, deployment_id))
