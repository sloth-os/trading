"""Parameter optimizations: queue a search, follow it, apply a parameter set."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import Pagination, id_page, rate_limit_user, require_scope
from app.api.routers.quant import Optimizations, issues_out
from app.api.schemas.common import Page
from app.api.schemas.quant import (
    OptimizationApplyIn,
    OptimizationDetailOut,
    OptimizationIn,
    OptimizationOut,
    OptimizationPlanOut,
    RunStatus,
    StrategyOut,
    StrategySavedOut,
)
from app.db.models import User

router = APIRouter(prefix="/optimizations", tags=["optimizations"])


@router.post(
    "",
    response_model=OptimizationOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit_user("expensive"))],
)
async def create_optimization(
    body: OptimizationIn, user: Annotated[User, require_scope("quant")], optimizations: Optimizations
) -> OptimizationOut:
    """Queue a parameter search with an out-of-sample check of the best candidates.

    With `config.walk_forward` the search is repeated in every window of a walk-forward analysis instead:
    parameters are chosen on each training part and traded on the test part after it (`oos_fraction` is
    ignored). Answers 202 with the optimization in status `queued`; 422 `walk_forward_too_short` when no
    window fits into the period and `walk_forward_too_large` when windows times parameter sets exceed the
    limit of the installation.
    """
    row = await optimizations.create(
        user.id, body.config, spec=body.spec, strategy_id=body.strategy_id, version=body.version, name=body.name
    )
    return OptimizationOut.model_validate(row)


@router.post("/plan", response_model=OptimizationPlanOut, dependencies=[Depends(rate_limit_user("write"))])
async def plan_optimization(
    body: OptimizationIn, user: Annotated[User, require_scope("read")], optimizations: Optimizations
) -> OptimizationPlanOut:
    """Count the windows and backtests of a walk-forward request without starting anything.

    A request that is too short or too large answers 200 with the reason in `problem` and `message`.
    """
    plan = await optimizations.plan(
        user.id, body.config, spec=body.spec, strategy_id=body.strategy_id, version=body.version
    )
    return OptimizationPlanOut.model_validate(plan)


@router.get("", response_model=Page[OptimizationOut])
async def list_optimizations(
    user: Annotated[User, require_scope("read")],
    optimizations: Optimizations,
    page: Pagination,
    strategy_id: int | None = None,
    status_: Annotated[RunStatus | None, Query(alias="status")] = None,
) -> Page[OptimizationOut]:
    """The caller's optimizations, newest first, without their trial tables."""
    rows, next_id = await optimizations.list_optimizations(
        user.id, strategy_id=strategy_id, status=status_, limit=page.limit, before_id=page.before_id
    )
    return id_page([OptimizationOut.model_validate(row) for row in rows], next_id)


@router.get("/{optimization_id}", response_model=OptimizationDetailOut)
async def get_optimization(
    optimization_id: int, user: Annotated[User, require_scope("read")], optimizations: Optimizations
) -> OptimizationDetailOut:
    """The summary (best parameters, in-sample / out-of-sample table, warnings), every trial and, for a
    walk-forward analysis, its windows, parameter paths and joined out-of-sample curve. `tries` says how often the
    strategy had been tried up to this report."""
    row = await optimizations.get(user.id, optimization_id, report=True)
    return OptimizationDetailOut.of(row, await optimizations.tries(row), await optimizations.searched_version(row))


@router.delete(
    "/{optimization_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_user("write"))]
)
async def delete_optimization(
    optimization_id: int, user: Annotated[User, require_scope("quant")], optimizations: Optimizations
) -> Response:
    await optimizations.delete(user.id, optimization_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{optimization_id}/cancel", response_model=OptimizationOut, dependencies=[Depends(rate_limit_user("write"))]
)
async def cancel_optimization(
    optimization_id: int, user: Annotated[User, require_scope("quant")], optimizations: Optimizations
) -> OptimizationOut:
    """Ask a queued or running optimization to stop. A finished one is returned unchanged."""
    return OptimizationOut.model_validate(await optimizations.cancel(user.id, optimization_id))


@router.post(
    "/{optimization_id}/apply",
    response_model=StrategySavedOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def apply_optimization(
    optimization_id: int,
    user: Annotated[User, require_scope("quant")],
    optimizations: Optimizations,
    body: OptimizationApplyIn | None = None,
) -> StrategySavedOut:
    """Write a parameter set back as a new version of the optimized strategy.

    Nothing is applied automatically: this is the explicit step. The new version has the rules that were searched
    (`strategy_version` of the optimization), so changes saved since are not in it; with `base: "current"` it has the
    rules of the strategy's current version, and 422 `invalid_parameters` names the parameters that one does not have.
    An optimization of an unsaved spec (or of a strategy deleted since) creates a new strategy instead.
    """
    choice = body or OptimizationApplyIn()
    saved = await optimizations.apply(
        user.id, optimization_id, params=choice.params, rank=choice.rank, note=choice.note, base=choice.base
    )
    return StrategySavedOut(**StrategyOut.model_validate(saved.strategy).model_dump(), issues=issues_out(saved.issues))
