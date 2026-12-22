"""Backtests: queue a run, follow it, read its result in parts."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import Pagination, id_page, rate_limit_user, require_scope
from app.api.routers.quant import Backtests
from app.api.schemas.common import Page
from app.api.schemas.quant import ArtifactsOut, BacktestDetailOut, BacktestIn, BacktestOut, RunStatus
from app.db.models import User
from app.workbench.backtests import ARTIFACT_PARTS

router = APIRouter(prefix="/backtests", tags=["backtests"])


@router.post(
    "",
    response_model=BacktestOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit_user("expensive"))],
)
async def create_backtest(
    body: BacktestIn, user: Annotated[User, require_scope("quant")], backtests: Backtests
) -> BacktestOut:
    """Queue a backtest of a stored strategy version or of an unsaved spec.

    Answers 202 with the backtest in status `queued`; follow it by polling this resource or through
    `job` events on the event stream. An invalid spec answers 422 `invalid_strategy`.
    """
    row = await backtests.create(
        user.id, body.config, spec=body.spec, strategy_id=body.strategy_id, version=body.version, name=body.name
    )
    return BacktestOut.model_validate(row)


@router.get("", response_model=Page[BacktestOut])
async def list_backtests(
    user: Annotated[User, require_scope("read")],
    backtests: Backtests,
    page: Pagination,
    strategy_id: int | None = None,
    status_: Annotated[RunStatus | None, Query(alias="status")] = None,
) -> Page[BacktestOut]:
    """The caller's backtests, newest first."""
    rows, next_id = await backtests.list_backtests(
        user.id, strategy_id=strategy_id, status=status_, limit=page.limit, before_id=page.before_id
    )
    return id_page([BacktestOut.model_validate(row) for row in rows], next_id)


@router.get("/{backtest_id}", response_model=BacktestDetailOut)
async def get_backtest(
    backtest_id: int, user: Annotated[User, require_scope("read")], backtests: Backtests
) -> BacktestDetailOut:
    """One backtest. `tries` says how often the strategy had been tried up to this report, and which Sharpe ratio the
    best of that many worthless strategies would show by luck."""
    row = await backtests.get(user.id, backtest_id)
    return BacktestDetailOut.of(row, await backtests.tries(row))


@router.delete(
    "/{backtest_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_user("write"))]
)
async def delete_backtest(
    backtest_id: int, user: Annotated[User, require_scope("quant")], backtests: Backtests
) -> Response:
    """Delete a backtest and its artifacts; a run still at work is cancelled first."""
    await backtests.delete(user.id, backtest_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{backtest_id}/cancel", response_model=BacktestOut, dependencies=[Depends(rate_limit_user("write"))])
async def cancel_backtest(
    backtest_id: int, user: Annotated[User, require_scope("quant")], backtests: Backtests
) -> BacktestOut:
    """Ask a queued or running backtest to stop. A finished backtest is returned unchanged."""
    return BacktestOut.model_validate(await backtests.cancel(user.id, backtest_id))


@router.get("/{backtest_id}/artifacts", response_model=ArtifactsOut)
async def get_backtest_artifacts(
    backtest_id: int,
    user: Annotated[User, require_scope("read")],
    backtests: Backtests,
    parts: Annotated[
        str,
        Query(
            max_length=200,
            description="Comma-separated parts: " + ", ".join(ARTIFACT_PARTS) + ".",
            examples=["equity,trades"],
        ),
    ] = "equity",
) -> ArtifactsOut:
    """The bulky parts of a result, on demand. Parts are empty until the backtest is done."""
    wanted = list(dict.fromkeys(part.strip() for part in parts.split(",") if part.strip()))
    return ArtifactsOut(**await backtests.artifacts(user.id, backtest_id, wanted))
