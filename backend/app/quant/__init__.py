"""The quant workbench: strategy specs, validation, the strategy runner, backtests, metrics, optimization.

Everything here is pure (no database, no network) and works on picklable values, so runs can execute in
worker processes. Orders are executed by ``app.engine``, the engine the simulator uses.
"""

from app.quant.backtest import BacktestCancelled, BacktestError, run_backtest
from app.quant.compiler import Issue, SpecError
from app.quant.metrics import Metrics, compute_metrics
from app.quant.optimize import (
    OptimizationError,
    OptimizationResult,
    SegmentStats,
    Trial,
    TrialBatch,
    parameter_grid,
    run_optimization,
    run_trial_batch,
)
from app.quant.results import (
    BacktestResult,
    EquityCurve,
    FillRecord,
    Marker,
    OrderRecord,
    SymbolSeries,
    SymbolSummary,
    Trade,
)
from app.quant.runner import (
    Bracket,
    Decision,
    OrderIntent,
    PortfolioView,
    PositionView,
    Prepared,
    StrategyRunner,
    Submission,
    SymbolData,
    WorkingOrderView,
    closing_marks,
    expected_proceeds,
    portfolio_view,
    submit_intents,
    to_order_request,
)
from app.quant.spec import BacktestConfig, OptimizationConfig, StrategySpec
from app.quant.templates import TEMPLATES, Template, get_template, template_catalog
from app.quant.tries import Luck, luck_among, luck_of_run
from app.quant.validate import has_errors, validate_spec
from app.quant.walk_forward import (
    StitchTask,
    WalkForwardResult,
    WalkForwardTooShort,
    plan_windows,
    run_stitched,
    run_walk_forward,
)

__all__ = [
    "TEMPLATES",
    "BacktestCancelled",
    "BacktestConfig",
    "BacktestError",
    "BacktestResult",
    "Bracket",
    "Decision",
    "EquityCurve",
    "FillRecord",
    "Issue",
    "Luck",
    "Marker",
    "Metrics",
    "OptimizationConfig",
    "OptimizationError",
    "OptimizationResult",
    "OrderIntent",
    "OrderRecord",
    "PortfolioView",
    "PositionView",
    "Prepared",
    "SegmentStats",
    "SpecError",
    "StitchTask",
    "StrategyRunner",
    "StrategySpec",
    "Submission",
    "SymbolData",
    "SymbolSeries",
    "SymbolSummary",
    "Template",
    "Trade",
    "Trial",
    "TrialBatch",
    "WalkForwardResult",
    "WalkForwardTooShort",
    "WorkingOrderView",
    "closing_marks",
    "compute_metrics",
    "expected_proceeds",
    "get_template",
    "has_errors",
    "luck_among",
    "luck_of_run",
    "parameter_grid",
    "plan_windows",
    "portfolio_view",
    "run_backtest",
    "run_optimization",
    "run_stitched",
    "run_trial_batch",
    "run_walk_forward",
    "submit_intents",
    "template_catalog",
    "to_order_request",
    "validate_spec",
]
