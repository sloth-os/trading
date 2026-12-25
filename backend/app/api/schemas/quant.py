"""Request and response models of the quant workbench routes.

Strategy specs travel as plain JSON objects: they are checked by the strategy validator, which reports
every problem with a JSON path (``$.signals.long_entry``) instead of stopping at the first schema error.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import Field, model_validator

from app.api.schemas.common import ApiModel, DailyRatio, RequestModel, UtcDateTime
from app.db.models.quant import Backtest, Optimization
from app.quant.metrics import MIN_RATIO_RETURNS, MIN_RATIO_TRADES
from app.quant.spec import BacktestConfig, OptimizationConfig
from app.workbench.tries import Tries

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
    "OptimizationPlanOut",
    "ReferenceOut",
    "StrategyIn",
    "StrategyOut",
    "StrategyPatch",
    "StrategySavedOut",
    "StrategyVersionOut",
    "TemplateOut",
    "ValidateIn",
    "ValidationOut",
    "WalkForwardReportOut",
]

Spec = dict[str, Any]
RunStatus = Literal["queued", "running", "done", "failed", "canceled"]
DeploymentStatus = Literal["active", "paused", "stopped", "error"]
Visibility = Literal["private", "public"]
VersionSource = Literal["user", "ai", "template", "fork", "optimizer"]
#: Who wrote a spec that is saved: ``ai`` for a draft of the strategy builder. The version history shows it.
AuthorSource = Literal["user", "ai"]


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
    #: The spec as it is stored: defaults filled in, empty values left out. Null when it has errors.
    normalized: dict[str, Any] | None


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
    source: AuthorSource = "user"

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
    source: AuthorSource = "user"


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
    #: Backtests of all versions that ran to a result, those of parameter searches included. Never falls.
    tries: int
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


# --- tries ---------------------------------------------------------------------------------------------


class LuckOut(ApiModel):
    """An achieved annual Sharpe ratio beside the one expected from the best of all tries if none had any merit."""

    #: Daily returns behind the ratio; null in the report of a search from before tries were counted, whose
    #: Deflated Sharpe Ratio corrects for its own parameter sets only.
    days: int | None
    sharpe: float
    lucky_sharpe: float
    #: Variance across tries: measured among the parameter sets of the ``search``, or the ``sampling`` error of a
    #: worthless strategy's Sharpe ratio over ``days``.
    spread: Literal["search", "sampling"]


class TriesOut(ApiModel):
    """How often the strategy had been tried up to this report. Tries do not disappear with their reports."""

    #: Backtests of this report: one, or the parameter sets of a search (times its walk-forward windows).
    own: int
    #: Tries before it; null when the report ran on a strategy that was not saved.
    earlier: int | None
    total: int
    #: Null when the report has no Sharpe ratio.
    luck: LuckOut | None
    #: Where a forked strategy was taken from (its count began at zero); otherwise empty.
    origin: str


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
    metrics: dict[str, Any] = Field(
        description="Performance figures; empty until the backtest is done. Volatility, the ratios of daily returns "
        f"and the comparison with the benchmark are null below {MIN_RATIO_RETURNS} daily returns, "
        f"win rate, payoff ratio and profit factor below {MIN_RATIO_TRADES} closed trades."
    )
    error: str
    job_id: int | None
    created_at: UtcDateTime
    started_at: UtcDateTime | None
    finished_at: UtcDateTime | None


class BacktestDetailOut(BacktestOut):
    #: Null until the backtest is done.
    tries: TriesOut | None

    @classmethod
    def of(cls, row: Backtest, tries: Tries | None) -> BacktestDetailOut:
        listed = BacktestOut.model_validate(row).model_dump()
        return cls(**listed, tries=None if tries is None else TriesOut.model_validate(tries))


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
    #: candidates (``top``), the objective surface and warnings; only ``grid_size`` until done. A
    #: walk-forward analysis adds its key figures as ``walk_forward`` and has no ``top``; ``best_params``
    #: and the surface are then those of the last window.
    summary: dict[str, Any]
    error: str
    job_id: int | None
    created_at: UtcDateTime
    started_at: UtcDateTime | None
    finished_at: UtcDateTime | None


class SampleStatsOut(ApiModel):
    """The figures of one parameter set over one part of the period (returns are fractions)."""

    total_return: float | None
    cagr: float | None
    volatility: DailyRatio
    sharpe: DailyRatio
    sortino: DailyRatio
    calmar: DailyRatio
    profit_factor: float | None
    max_drawdown: float
    trades: int
    #: Like the profit factor null for fewer than 20 closed trades.
    win_rate: float | None


class WalkForwardWindowOut(ApiModel):
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    train_bars: int
    test_bars: int
    #: The test part is shorter than requested because the data ends.
    partial: bool
    #: The parameters that traded the test part; ``null`` while no window had found any (cash).
    params: dict[str, float] | None
    #: The parameters come from this window's own search; ``false`` when no trial was valid and those of
    #: the window before stayed in force.
    chosen: bool
    valid_trials: int
    in_sample_objective: float | None
    out_of_sample_objective: float | None
    in_sample: SampleStatsOut | None
    out_of_sample: SampleStatsOut
    benchmark_return: float | None


class WalkForwardParameterOut(ApiModel):
    name: str
    low: float
    high: float
    #: The choice of each window; ``null`` for a window without a valid trial.
    values: list[float | None]
    changes: int
    #: 1 = never moved, 0 = jumped across the whole range every time.
    stability: float | None


class WalkForwardCurveOut(ApiModel):
    #: Epoch seconds; the first point is the close before the first test session.
    t: list[int]
    equity: list[float | None]
    drawdown: list[float | None]
    benchmark: list[float | None] | None


class WalkForwardReportOut(ApiModel):
    windows: list[WalkForwardWindowOut]
    parameters: list[WalkForwardParameterOut]
    #: The metrics of a backtest, for the joined test parts.
    metrics: dict[str, Any]
    curve: WalkForwardCurveOut


class OptimizationDetailOut(OptimizationOut):
    #: Every trial, best first: parameters, objective, eligibility and in-sample statistics. For a
    #: walk-forward analysis those of its last window.
    trials: list[dict[str, Any]]
    #: Windows, parameter paths and the joined out-of-sample curve of a finished walk-forward analysis.
    walk_forward: WalkForwardReportOut | None = None
    #: Null until the search is done.
    tries: TriesOut | None
    #: The version of the strategy whose rules were searched; null for an unsaved spec or a deleted strategy.
    strategy_version: int | None

    @classmethod
    def of(cls, row: Optimization, tries: Tries | None, strategy_version: int | None) -> OptimizationDetailOut:
        listed = OptimizationOut.model_validate(row).model_dump()
        return cls(
            **listed,
            trials=row.trials,
            walk_forward=row.walk_forward,
            tries=None if tries is None else TriesOut.model_validate(tries),
            strategy_version=strategy_version,
        )


class OptimizationPlanOut(ApiModel):
    """What a walk-forward request amounts to, before it is started."""

    #: Sessions of the period by the trading calendar; instruments listed later have fewer.
    sessions: int
    windows: int
    trials_per_window: int
    #: Backtests of the whole analysis: windows times parameter sets.
    runs: int
    max_runs: int
    #: Sessions at the end that are too few for another test part.
    unused_sessions: int
    #: Why ``POST /optimizations`` would refuse the request, if it would.
    problem: Literal["", "walk_forward_too_short", "walk_forward_too_large"]
    message: str


class OptimizationApplyIn(RequestModel):
    """Which parameter set to apply: explicit ``params``, the trial at ``rank`` (0 = best), or the
    best parameters when both are omitted."""

    params: dict[str, float] | None = None
    rank: int | None = Field(default=None, ge=0)
    note: str = Field(default="", max_length=300)
    #: The rules that get the values: the ones that were searched, or those of the strategy's current version, which
    #: must still have the parameters.
    base: Literal["searched", "current"] = "searched"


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
