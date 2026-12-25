"""Schemas of the agent trial routes. The seed of a generated market is in none of them."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import Field

from app.ai.agents import MAX_UNIVERSE, AgentConfig
from app.ai.trials import MAX_DECIDE_EVERY, MAX_REPETITIONS, MIN_REPETITIONS, MIN_SESSIONS
from app.api.schemas.ai import QuotaOut, TrainingOut
from app.api.schemas.common import ApiModel, DecimalStr, RequestModel, UtcDateTime

__all__ = [
    "AgentTrialDetailOut",
    "AgentTrialOut",
    "RepetitionDetailOut",
    "TrialIn",
    "TrialPlanOut",
]


class TrialIn(RequestModel):
    """The market is history from `start` with either `end` or a number of `sessions`, or a generated one."""

    market: Literal["history", "generated"] = "history"
    #: First session. A generated market without it ends with the last completed session.
    start: date | None = None
    end: date | None = None
    sessions: int | None = Field(default=None, ge=MIN_SESSIONS, le=1000)
    #: The agent decides before the first session and then after every so many.
    decide_every: int = Field(default=1, ge=1, le=MAX_DECIDE_EVERY)
    repetitions: int = Field(default=5, ge=MIN_REPETITIONS, le=MAX_REPETITIONS)
    #: Omit for the starting cash of the agent's account.
    starting_cash: DecimalStr | None = None
    #: Generated market only: the generated symbols the agent trades. Omit for those it is configured with.
    symbols: list[str] | None = Field(default=None, max_length=MAX_UNIVERSE)
    #: A strategy of the library to compare with, and its version (default: the current one).
    strategy_id: int | None = None
    strategy_version: int | None = Field(default=None, ge=1)
    #: Take market, days, rhythm and cash from this trial, to lay the two over each other. For a generated market
    #: this is the only way to use the same prices again.
    same_market_as_id: int | None = None
    #: The provider the plan named: starting answers 409 `provider_changed` when another one would be used by now.
    expected_provider_id: int | None = None


class TokenEstimateOut(ApiModel):
    per_run: int
    total: int
    #: `measured`: the average of `measured_runs` finished runs of this agent with the same model. `budget`: an upper
    #: bound, the most tokens a run may use.
    basis: Literal["measured", "budget"]
    measured_runs: int


class TrialProviderOut(ApiModel):
    #: `null` when the provider was removed since.
    id: int | None
    name: str
    protocol: str
    demo: bool


class TrialPlanOut(ApiModel):
    market: Literal["history", "generated"]
    calendar: str
    first_session: date
    last_session: date
    sessions: int
    decide_every: int
    repetitions: int
    #: Runs of the agent in one repetition and in all of them.
    decisions: int
    runs: int
    tokens: TokenEstimateOut
    #: Today's allowance when the model is shared; `null` for a provider of one's own and the demo model.
    allowance: QuotaOut | None
    training: TrainingOut
    provider: TrialProviderOut
    model: str
    symbols: list[str]
    starting_cash: DecimalStr
    #: The agent normally proposes its trades. In a trial it places them itself, under the same limits.
    trades_directly: bool


class SpreadOut(ApiModel):
    median: float
    low: float
    high: float


class TrialSpreadsOut(ApiModel):
    """Median and range over the finished repetitions; `null` with fewer than two."""

    total_return: SpreadOut | None
    max_drawdown: SpreadOut | None
    trades: SpreadOut | None
    costs: SpreadOut | None


class RepetitionFiguresOut(ApiModel):
    total_return: float
    #: Largest decline from a peak, as a non-positive fraction.
    max_drawdown: float
    #: Executed orders, all orders of the agent, and positions opened and closed again.
    trades: int
    orders: int
    closed_trades: int
    #: Commissions and slippage.
    costs: float
    #: Interest and borrow fees paid, less interest received.
    financing: float
    dividends: float
    end_equity: float


class AlternativeOut(ApiModel):
    #: `benchmark` (bought and held), `equal_parts` (the agent's symbols, bought once in equal parts and held) or
    #: `strategy` (the comparison strategy with the trading rules of the agent's account).
    key: Literal["benchmark", "equal_parts", "strategy"]
    label: str
    symbols: list[str]
    total_return: float | None
    max_drawdown: float | None
    #: In how many of the finished repetitions the agent's return was higher.
    better: int | None
    #: Why there is no result.
    note: str


class AlternativeCurveOut(AlternativeOut):
    #: Value of one unit invested at the start, on each of `days`.
    curve: list[float] | None


class TrialUsageOut(ApiModel):
    """Tokens of all runs, those of an unfinished repetition included."""

    runs: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    #: Part of the output tokens.
    reasoning_tokens: int
    total_tokens: int
    #: At least one request came back without a count and was estimated.
    estimated: bool


class TrialStrategyOut(ApiModel):
    id: int
    version: int
    name: str


class AgentTrialOut(ApiModel):
    id: int
    #: `null` when the agent was deleted since.
    agent_id: int | None
    agent_name: str
    #: `stopped`: it ended early and `error` says why; the finished repetitions count.
    status: Literal["queued", "running", "done", "stopped", "failed", "canceled"]
    error: str
    provider: TrialProviderOut
    model: str
    training: TrainingOut
    market: Literal["history", "generated"]
    calendar: str
    first_session: date
    last_session: date
    sessions: int
    decide_every: int
    repetitions: int
    finished_repetitions: int
    #: Runs of the finished repetitions that failed or were refused: the agent decided nothing there.
    failed_runs: int
    #: The repetition at work and its completed sessions.
    current_repetition: int
    current_session: int
    starting_cash: DecimalStr
    strategy: TrialStrategyOut | None
    spreads: TrialSpreadsOut
    #: `null` until they are computed.
    alternatives: list[AlternativeOut] | None
    usage: TrialUsageOut
    created_at: UtcDateTime
    started_at: UtcDateTime | None
    finished_at: UtcDateTime | None


class RepetitionOut(ApiModel):
    number: int
    figures: RepetitionFiguresOut
    #: Value of one unit invested at the start, on each of `days`.
    curve: list[float]
    usage: TrialUsageOut
    #: What to know about this repetition, such as a drawdown stop or failed runs.
    note: str
    started_at: UtcDateTime
    finished_at: UtcDateTime


class AgentTrialDetailOut(AgentTrialOut):
    #: The agent as it was when the trial was started.
    instructions: str
    config: AgentConfig
    account_kind: Literal["cash", "margin"]
    account_settings: dict[str, Any]
    #: The day whose close is the start, then every session.
    days: list[date]
    #: The median of the repetitions on each day; `null` with fewer than two.
    median_curve: list[float] | None
    alternatives: list[AlternativeCurveOut] | None  # type: ignore[assignment]
    results: list[RepetitionOut]


class TrialOrderOut(ApiModel):
    submitted_ts: UtcDateTime
    symbol: str
    side: str
    type: str
    qty: DecimalStr | None
    notional: DecimalStr | None
    limit_price: DecimalStr | None
    stop_price: DecimalStr | None
    status: str
    filled_qty: DecimalStr
    avg_fill_price: DecimalStr | None
    reject_reason: str
    #: `agent`, or `system` for an order of the platform (a margin call).
    source: str
    note: str


class TrialRunOut(ApiModel):
    number: int
    world_ts: UtcDateTime
    status: Literal["running", "done", "failed", "refused", "skipped", "canceled"]
    #: The report at the end of the run.
    summary: str
    market_view: str
    actions: list[str]
    confidence: float | None
    orders: int
    error: str
    model: str
    tokens: int


class RepetitionDetailOut(RepetitionOut):
    orders: list[TrialOrderOut]
    runs: list[TrialRunOut]
