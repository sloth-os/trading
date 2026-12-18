"""Request and response models of the quant workbench routes.

Strategy specs travel as plain JSON objects: they are checked by the strategy validator, which reports
every problem with a JSON path (``$.signals.long_entry``) instead of stopping at the first schema error.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from app.api.schemas.common import ApiModel, RequestModel, UtcDateTime
from app.quant.spec import BacktestConfig, OptimizationConfig

__all__ = [
    "ArtifactsOut",
    "BacktestIn",
    "BacktestOut",
    "DeploymentIn",
    "DeploymentOut",
    "DeploymentPatch",
    "DeploymentRunOut",
    "ForkIn",
    "GalleryStrategyOut",
    "IssueOut",
    "OptimizationApplyIn",
    "OptimizationDetailOut",
    "OptimizationIn",
    "OptimizationOut",
    "ReferenceOut",
    "StrategyIn",
    "StrategyOut",
    "StrategyPatch",
    "StrategySavedOut",
    "StrategyVersionOut",
    "TemplateOut",
    "ValidateIn",
    "ValidationOut",
]

Spec = dict[str, Any]
RunStatus = Literal["queued", "running", "done", "failed", "canceled"]
DeploymentStatus = Literal["active", "paused", "stopped", "error"]
Visibility = Literal["private", "public"]
VersionSource = Literal["user", "ai", "template", "fork", "optimizer"]


# --- reference and validation -----------------------------------------------------------------------


class IssueOut(ApiModel):
    level: Literal["error", "warning"]
    #: JSON path into the spec, for example ``$.signals.long_entry``.
    path: str
    message: str


class ValidateIn(RequestModel):
    spec: Spec


class ValidationOut(ApiModel):
    #: True when the spec has no errors (warnings do not block saving or running).
    valid: bool
    issues: list[IssueOut]


class ReferenceOut(ApiModel):
    #: The expression language: syntax notes, price fields, groups and the function catalogue.
    language: dict[str, Any]
    #: JSON Schema of the strategy spec (schema version 1).
    spec_schema: dict[str, Any]
    backtest_config_schema: dict[str, Any]
    optimization_config_schema: dict[str, Any]
    limits: dict[str, int]


class TemplateOut(ApiModel):
    key: str
    title: str
    category: str
    summary: str
    spec: Spec


# --- strategies -------------------------------------------------------------------------------------


class StrategyIn(RequestModel):
    """Either ``spec`` or ``template`` (a template key)."""

    spec: Spec | None = None
    template: str | None = Field(default=None, max_length=64)
    #: Defaults to the spec's (or the template's) name.
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=10)
    visibility: Visibility = "private"
    note: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def _one_source(self) -> StrategyIn:
        if (self.spec is None) == (self.template is None):
            raise ValueError("give either spec or template")
        return self


class StrategyPatch(RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    #: A spec that differs from the current one becomes the next version.
    spec: Spec | None = None
    tags: list[str] | None = Field(default=None, max_length=10)
    visibility: Visibility | None = None
    archived: bool | None = None
    #: Describes the spec change in the version history.
    note: str = Field(default="", max_length=300)


class ForkIn(RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)


class StrategyOut(ApiModel):
    id: int
    name: str
    description: str
    spec: Spec
    version: int
    visibility: Visibility
    forked_from_id: int | None
    tags: list[str]
    archived: bool
    created_at: UtcDateTime
    updated_at: UtcDateTime


class StrategySavedOut(StrategyOut):
    #: Validation warnings of the saved spec.
    issues: list[IssueOut] = Field(default_factory=list)


class StrategyVersionOut(ApiModel):
    version: int
    spec: Spec
    note: str
    source: VersionSource
    created_at: UtcDateTime


class GalleryStrategyOut(ApiModel):
    id: int
    name: str
    description: str
    #: The owner's display name.
    author: str
    tags: list[str]
    version: int
    spec: Spec
    updated_at: UtcDateTime


# --- backtests --------------------------------------------------------------------------------------


class BacktestIn(RequestModel):
    """Run a version of a stored strategy (``strategy_id``) or an unsaved ``spec``."""

    strategy_id: int | None = None
    #: Version of the strategy; the current one when omitted.
    version: int | None = Field(default=None, ge=1)
    spec: Spec | None = None
    config: BacktestConfig
    name: str = Field(default="", max_length=150)

    @model_validator(mode="after")
    def _one_source(self) -> BacktestIn:
        if (self.spec is None) == (self.strategy_id is None):
            raise ValueError("give either strategy_id or spec")
        return self


class BacktestOut(ApiModel):
    id: int
    name: str
    strategy_id: int | None
    strategy_version: int | None
    spec: Spec
    config: dict[str, Any]
    status: RunStatus
    #: Completed fraction in ``[0, 1]``.
    progress: float
    #: Performance figures; empty until the backtest is done.
    metrics: dict[str, Any]
    error: str
    job_id: int | None
    created_at: UtcDateTime
    started_at: UtcDateTime | None
    finished_at: UtcDateTime | None


class ArtifactsOut(ApiModel):
    """The requested parts of a backtest result; parts that were not asked for are ``null``."""

    #: Columns ``t`` (epoch seconds), ``equity``, ``cash``, ``exposure``, ``drawdown``, ``benchmark``.
    equity: dict[str, list[Any]] | None = None
    trades: list[dict[str, Any]] | None = None
    orders: list[dict[str, Any]] | None = None
    fills: list[dict[str, Any]] | None = None
    per_symbol: list[dict[str, Any]] | None = None
    monthly_returns: list[dict[str, Any]] | None = None
    #: Per symbol: closes, plotted indicators and trade markers.
    series: dict[str, Any] | None = None
    warnings: list[str] | None = None
    logs: list[Any] | None = None


# --- optimizations ----------------------------------------------------------------------------------


class OptimizationIn(RequestModel):
    strategy_id: int | None = None
    version: int | None = Field(default=None, ge=1)
    spec: Spec | None = None
    config: OptimizationConfig
    name: str = Field(default="", max_length=150)

    @model_validator(mode="after")
    def _one_source(self) -> OptimizationIn:
        if (self.spec is None) == (self.strategy_id is None):
            raise ValueError("give either strategy_id or spec")
        return self


class OptimizationOut(ApiModel):
    id: int
    name: str
    strategy_id: int | None
    spec: Spec
    config: dict[str, Any]
    status: RunStatus
    progress: float
    #: Objective, method, ranges, best parameters, the in-sample / out-of-sample table of the top
    #: candidates (``top``), the objective surface and warnings; only ``grid_size`` until done.
    summary: dict[str, Any]
    error: str
    job_id: int | None
    created_at: UtcDateTime
    started_at: UtcDateTime | None
    finished_at: UtcDateTime | None


class OptimizationDetailOut(OptimizationOut):
    #: Every trial, best first: parameters, objective, eligibility and in-sample statistics.
    trials: list[dict[str, Any]]


class OptimizationApplyIn(RequestModel):
    """Which parameter set to apply: explicit ``params``, the trial at ``rank`` (0 = best), or the
    best parameters when both are omitted."""

    params: dict[str, float] | None = None
    rank: int | None = Field(default=None, ge=0)
    note: str = Field(default="", max_length=300)


# --- deployments ------------------------------------------------------------------------------------


class DeploymentIn(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    strategy_id: int
    #: Version of the strategy; the current one when omitted.
    version: int | None = Field(default=None, ge=1)
    account_id: int
    #: Overrides the strategy's universe.
    symbols: list[str] | None = Field(default=None, min_length=1, max_length=50)
    params: dict[str, float] = Field(default_factory=dict)
    #: Start trading at once; ``false`` creates the bot paused.
    active: bool = True


class DeploymentPatch(RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    status: Literal["active", "paused", "stopped"] | None = None
    version: int | None = Field(default=None, ge=1)
    symbols: list[str] | None = Field(default=None, max_length=50)
    params: dict[str, float] | None = None
    #: Also cancel the orders the bot still has working.
    cancel_orders: bool = False


class DeploymentOut(ApiModel):
    id: int
    name: str
    strategy_id: int | None
    strategy_version: int | None
    account_id: int
    spec: Spec
    symbols: list[str]
    params: dict[str, Any]
    status: DeploymentStatus
    #: Bar key of the last evaluated bar (world time).
    last_run_ts: UtcDateTime | None
    consecutive_failures: int
    error: str
    created_at: UtcDateTime
    updated_at: UtcDateTime


class DeploymentRunOut(ApiModel):
    id: int
    deployment_id: int
    #: Bar key of the evaluated bar (world time).
    world_ts: UtcDateTime
    status: Literal["done", "failed", "skipped"]
    #: ``fired`` (rules per symbol), ``intents``, ``rejections`` and ``notes`` of the evaluation.
    signals: dict[str, Any]
    order_ids: list[int]
    log: str
    started_at: UtcDateTime
    finished_at: UtcDateTime | None
