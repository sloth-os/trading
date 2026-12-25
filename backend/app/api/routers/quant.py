"""Quant reference material: the expression language, the spec schema, templates and spec validation.

Also home of the dependencies the workbench routers use to reach their services.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.deps import get_context, rate_limit_user, require_scope
from app.api.schemas.quant import IssueOut, ReferenceOut, TemplateOut, ValidateIn, ValidationOut
from app.api.state import AppContext
from app.core.errors import ServiceUnavailable
from app.db.models import User
from app.quant import BacktestConfig, Issue, OptimizationConfig, StrategySpec, template_catalog
from app.quant.expr import MAX_WINDOW, catalog_json
from app.quant.spec import MAX_INDICATORS, MAX_PARAMS, MAX_SYMBOLS
from app.workbench.backtests import BacktestService
from app.workbench.bots import BotService
from app.workbench.data import MAX_YEARS
from app.workbench.optimizations import OptimizationService
from app.workbench.strategies import StrategyService

__all__ = ["Backtests", "Bots", "Optimizations", "Strategies", "issues_out", "router"]

router = APIRouter(prefix="/quant", tags=["quant"])


def _service(name: str) -> Any:
    def dependency(ctx: Annotated[AppContext, Depends(get_context)]) -> Any:
        service = ctx.services.get(name)
        if service is None:
            raise ServiceUnavailable("The quant workbench is not running.", code="workbench_unavailable")
        return service

    return Depends(dependency)


Strategies = Annotated[StrategyService, _service("strategies")]
Backtests = Annotated[BacktestService, _service("backtests")]
Optimizations = Annotated[OptimizationService, _service("optimizations")]
Bots = Annotated[BotService, _service("bots")]


def issues_out(issues: list[Issue]) -> list[IssueOut]:
    return [IssueOut(level=issue.level, path=issue.path, message=issue.message) for issue in issues]


@router.get("/reference", response_model=ReferenceOut)
async def get_quant_reference(
    user: Annotated[User, require_scope("read")], ctx: Annotated[AppContext, Depends(get_context)]
) -> ReferenceOut:
    """The expression language with its function catalogue, and the JSON Schema of a strategy spec."""
    settings = ctx.effective_settings
    return ReferenceOut(
        language=catalog_json(),
        spec_schema=StrategySpec.model_json_schema(),
        backtest_config_schema=BacktestConfig.model_json_schema(),
        optimization_config_schema=OptimizationConfig.model_json_schema(),
        limits={
            "max_symbols": MAX_SYMBOLS,
            "max_params": MAX_PARAMS,
            "max_indicators": MAX_INDICATORS,
            "max_window": MAX_WINDOW,
            "max_backtest_years": MAX_YEARS,
            "max_concurrent_jobs": settings.max_concurrent_jobs_per_user,
            "max_strategies": settings.max_strategies_per_user,
            "max_deployments": settings.max_deployments_per_user,
        },
    )


@router.get("/templates", response_model=list[TemplateOut])
async def list_strategy_templates(user: Annotated[User, require_scope("read")]) -> list[TemplateOut]:
    """The shipped strategy templates; create a strategy from one with `POST /strategies`."""
    return [TemplateOut.model_validate(item) for item in template_catalog()]


@router.post("/validate", response_model=ValidationOut, dependencies=[Depends(rate_limit_user("write"))])
async def validate_strategy_spec(
    body: ValidateIn, user: Annotated[User, require_scope("read")], strategies: Strategies
) -> ValidationOut:
    """Check a strategy spec without storing it. Always answers 200; `valid` is false when any issue
    has level `error`, and `normalized` is what a strategy with this spec would hold."""
    normalized, issues = await strategies.validate(body.spec)
    return ValidationOut(valid=normalized is not None, issues=issues_out(issues), normalized=normalized)
