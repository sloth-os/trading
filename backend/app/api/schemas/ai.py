"""Schemas of the LLM provider and AI feature routes.

API keys only ever travel inwards: request models hold them as ``SecretStr`` and no response model has a
key field (responses carry ``has_key`` and ``api_key_hint``).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import Field, SecretStr

from app.ai.agents import MAX_INSTRUCTION_CHARS, AgentConfig
from app.ai.copilot import MAX_MESSAGE_CHARS, ThreadContext
from app.ai.training import TrainingState
from app.api.schemas.common import ApiModel, Page, RequestModel, UtcDateTime

__all__ = [
    "AgentIn",
    "AgentMemoryOut",
    "AgentOut",
    "AgentPatch",
    "AgentRunDetailOut",
    "AgentRunIn",
    "AgentRunOut",
    "AnalysisIn",
    "AnalysisOut",
    "CapabilityProbeOut",
    "ChatMessageIn",
    "ChatMessageOut",
    "ConnectionOut",
    "ModelsOut",
    "PresetOut",
    "ProbeIn",
    "ProposalOut",
    "ProviderIn",
    "ProviderOut",
    "ProviderPatch",
    "QuotaOut",
    "StrategyBuildIn",
    "SystemProviderIn",
    "SystemProviderPatch",
    "ThreadDetailOut",
    "ThreadIn",
    "ThreadOut",
    "ThreadPatch",
    "TrainingOut",
    "UsageBucketOut",
    "UsageOut",
]

Protocol = Literal["openai", "anthropic"]


class TrainingOut(ApiModel):
    """What the training of a model has to do with a period: `after` (the period begins after the training data
    ends), `known`, `partly`, `unknown` (nobody entered the month), `generated` (prices that no model can know) or
    `untrained` (the demo model follows fixed rules)."""

    state: TrainingState
    #: Last month of the training data (`YYYY-MM`) as entered by the owner of the provider.
    until: str | None


class PresetOut(ApiModel):
    id: str
    name: str
    protocol: str
    base_url: str
    #: A private address: works only when the operator allowlisted the host.
    needs_allowlist: bool
    #: The URL contains a placeholder to replace.
    template: bool
    #: What a key of this vendor usually looks like.
    key_hint: str


class ProviderOut(ApiModel):
    id: int
    name: str
    protocol: str
    #: Empty for shared system providers seen by an ordinary user.
    base_url: str
    #: Where requests actually go (base URL plus the protocol's path).
    request_url: str
    default_model: str
    #: Month (`YYYY-MM`) up to which the default model was trained, when somebody entered it.
    training_until: str | None
    models: list[str]
    params: dict[str, Any]
    capabilities: dict[str, Any]
    effective_capabilities: dict[str, Any]
    enabled: bool
    is_default: bool
    shared: bool
    system: bool
    demo: bool
    editable: bool
    has_key: bool
    #: The last characters of the stored key, for recognition only.
    api_key_hint: str
    last_test_at: UtcDateTime | None
    last_test_ok: bool | None
    last_error: str
    created_at: UtcDateTime | None
    updated_at: UtcDateTime | None


class ProviderIn(RequestModel):
    name: str = Field(min_length=1, max_length=64)
    protocol: Protocol
    base_url: str = Field(min_length=1, max_length=500)
    #: Write-only. Leave empty for endpoints that need no key (a local model server).
    api_key: SecretStr = SecretStr("")
    default_model: str = Field(default="", max_length=128)
    #: Month (`YYYY-MM`) up to which the default model was trained. The protocols do not report it.
    training_until: str = Field(default="", max_length=7)
    #: Request defaults: `max_output_tokens`, `effort`, `temperature`, `timeout_s`.
    params: dict[str, Any] = Field(default_factory=dict)
    #: Capability flag overrides.
    capabilities: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    is_default: bool = False


class SystemProviderIn(ProviderIn):
    #: Usable (never readable) by every user, metered against their daily allowance.
    shared: bool = True


class ProviderPatch(RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    base_url: str | None = Field(default=None, min_length=1, max_length=500)
    #: Write-only: a new key, or an empty string to remove the stored key. Omit to keep it.
    api_key: SecretStr | None = None
    default_model: str | None = Field(default=None, max_length=128)
    #: `YYYY-MM`, or an empty string to remove it. Another default model removes it as well.
    training_until: str | None = Field(default=None, max_length=7)
    params: dict[str, Any] | None = None
    capabilities: dict[str, Any] | None = None
    enabled: bool | None = None
    is_default: bool | None = None


class SystemProviderPatch(ProviderPatch):
    shared: bool | None = None


class ProbeIn(RequestModel):
    protocol: Protocol
    base_url: str = Field(min_length=1, max_length=500)
    api_key: SecretStr = SecretStr("")
    #: Without a model the endpoint's model list is fetched instead of sending a test request.
    model: str = Field(default="", max_length=128)
    #: Reuse the stored key of this provider when `api_key` is empty and the host is unchanged.
    provider_id: int | None = None
    list_models: bool = False


class ConnectionOut(ApiModel):
    ok: bool
    latency_ms: int
    model: str
    error_kind: str | None
    status: int | None
    message: str
    hint: str
    note: str
    suggested_base_url: str | None
    degraded: list[str]
    #: The base URL as it is (or would be) stored, and where requests go.
    base_url: str
    request_url: str
    models: list[str]


class ModelsOut(ApiModel):
    models: list[str]


class CapabilityProbeOut(ApiModel):
    flags: dict[str, Any]
    probes: list[dict[str, Any]]
    requests: int


class UsageBucketOut(ApiModel):
    day: str
    feature: str
    model: str
    requests: int
    errors: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    total_tokens: int
    #: Tokens that counted against the daily allowance on shared providers.
    shared_tokens: int


class QuotaOut(ApiModel):
    #: Daily token allowance on shared system providers; 0 = unlimited, or none at all when `remaining` is 0.
    limit: int
    used: int
    remaining: int | None
    resets_at: UtcDateTime


class UsageOut(ApiModel):
    days: int
    start: UtcDateTime
    end: UtcDateTime
    totals: dict[str, int]
    buckets: list[UsageBucketOut]
    quota: QuotaOut


class SharedUsageTotalsOut(ApiModel):
    requests: int
    failed_requests: int
    #: Including tokens the provider read from or wrote to its cache.
    input_tokens: int
    output_tokens: int
    total_tokens: int


class SharedUsageRowOut(SharedUsageTotalsOut):
    user_id: int
    username: str
    display_name: str
    status: Literal["active", "disabled"]
    #: Tokens used today (UTC).
    tokens_today: int
    #: The daily allowance they count against; 0 = unlimited, or none at all when `blocked`.
    daily_limit: int
    #: The user may not use the shared models: the allowance of their own is 0.
    blocked: bool


class SharedUsageOut(Page[SharedUsageRowOut]):
    """Use of the shared system providers, most tokens first. Users without a request are not listed."""

    days: int
    start: UtcDateTime
    end: UtcDateTime
    #: When today's allowances start anew.
    resets_at: UtcDateTime
    #: Number of users with at least one request, on all pages.
    users: int
    #: Sums over all of these users, on all pages.
    totals: SharedUsageTotalsOut


class StrategyBuildIn(RequestModel):
    prompt: str = Field(min_length=3, max_length=4000)
    #: The spec to edit; omit to build from scratch.
    current_spec: dict[str, Any] | None = None
    #: Metrics of the latest backtest of `current_spec`, for "improve this" requests.
    backtest_metrics: dict[str, Any] | None = None
    provider_id: int | None = None
    model: str | None = Field(default=None, max_length=128)


class AnalysisIn(RequestModel):
    symbol: str = Field(min_length=1, max_length=32)
    world_id: int = 1
    horizon: Literal["swing", "position", "long_term"] = "swing"
    provider_id: int | None = None
    model: str | None = Field(default=None, max_length=128)


class AnalysisOut(ApiModel):
    id: int
    symbol: str
    world_id: int
    #: The world's clock the analysis refers to.
    as_of: UtcDateTime
    provider_id: int | None
    model: str
    status: Literal["queued", "running", "done", "failed", "refused", "canceled"]
    horizon: str
    #: The structured signal; empty until the analysis is done.
    signal: dict[str, Any]
    report_md: str
    #: Exactly what the model was given ("Data used").
    data_pack: dict[str, Any]
    usage: dict[str, Any]
    error: str
    job_id: int | None
    created_at: UtcDateTime
    finished_at: UtcDateTime | None


class AnalysisOutcomeOut(ApiModel):
    """What the price did in the first ``sessions`` sessions after the analysis (returns are fractions)."""

    sessions: int
    #: ``open``: not due yet, or the price is still awaited. ``no_price``: it never came. ``other_prices``: the
    #: installation has changed between real and generated prices since. ``world_gone``: the replay ended or was deleted.
    status: Literal["done", "no_price", "other_prices", "open", "world_gone"]
    #: The session whose open is the first price after the analysis, and the last session that counts.
    entry_day: date | None
    exit_day: date | None
    #: Adjusted for splits up to the day of the measurement.
    entry_price: float | None
    exit_price: float | None
    #: With dividends reinvested.
    symbol_return: float | None
    #: Empty when there is nothing to compare with.
    benchmark_symbol: str
    benchmark_return: float | None


class AnalysisDetailOut(AnalysisOut):
    #: After 5, 21 and 63 sessions; empty until the analysis is done.
    outcomes: list[AnalysisOutcomeOut]


class ScorecardRatingOut(ApiModel):
    rating: Literal["strong_buy", "buy", "hold", "sell", "strong_sell"]
    count: int
    median_return: float | None
    #: Measurements with a benchmark beside them, and those that did better than it.
    compared: int
    beat: int
    beat_share: float | None


class ScorecardDirectionOut(ApiModel):
    """How often the direction of a rating was right. "Hold" names none."""

    count: int
    right: int
    right_share: float | None
    rises: int
    falls: int
    #: The direction that was more frequent among the same analyses, and what always naming it would have reached.
    frequent: Literal["up", "down"] | None
    frequent_share: float | None


class ScorecardBandOut(ApiModel):
    #: The band of confidence: from ``low`` to below ``high``; the last one includes 1.
    low: float
    high: float
    count: int
    right: int
    #: Mean stated confidence, and the share that was right.
    stated: float | None
    actual: float | None


class ScorecardSummaryOut(ApiModel):
    measured: int
    #: Distinct symbols among them. Analyses of one symbol within the same sessions are not independent.
    symbols: int
    ratings: list[ScorecardRatingOut]
    direction: ScorecardDirectionOut
    confidence: list[ScorecardBandOut]


class ScorecardModelOut(ApiModel):
    model: str
    analyses: int


class ScorecardWorldOut(ApiModel):
    id: int
    #: Empty when the world was deleted.
    name: str
    kind: Literal["live", "replay"]
    analyses: int


class ScorecardOut(ApiModel):
    """How the caller's analyses turned out. A median or a share of fewer than ``minimum`` measurements is null."""

    sessions: int
    #: Finished analyses the filters let through; those not measured are counted by their reason.
    analyses: int
    no_price: int
    other_prices: int
    open: int
    world_gone: int
    summary: ScorecardSummaryOut
    minimum: int
    #: What the filters can be set to, with the number of finished analyses.
    models: list[ScorecardModelOut]
    worlds: list[ScorecardWorldOut]


# --------------------------------------------------------------------------------------------------
# Copilot threads
# --------------------------------------------------------------------------------------------------

TradePermissionName = Literal["none", "propose"]


class ThreadIn(RequestModel):
    title: str = Field(default="", max_length=200)
    #: What the user is looking at: world, account (binds the thread's tools to it), symbol, strategy.
    context: ThreadContext = Field(default_factory=ThreadContext)
    provider_id: int | None = None
    model: str | None = Field(default=None, max_length=128)
    #: `none`: trade tools refuse. `propose`: they create trade proposals the user approves or rejects.
    trade_permission: TradePermissionName = "none"


class ThreadPatch(RequestModel):
    title: str | None = Field(default=None, max_length=200)
    archived: bool | None = None
    context: ThreadContext | None = None
    trade_permission: TradePermissionName | None = None
    provider_id: int | None = None
    model: str | None = Field(default=None, max_length=128)
    #: Go back to the caller's default provider.
    default_provider: bool = False


class ThreadOut(ApiModel):
    id: int
    title: str
    context: ThreadContext
    trade_permission: TradePermissionName
    provider_id: int | None
    model: str
    archived: bool
    #: Older messages were replaced by a summary in what the model is sent (they are still listed).
    compacted: bool
    created_at: UtcDateTime
    updated_at: UtcDateTime


class ChatMessageOut(ApiModel):
    id: int
    seq: int
    role: Literal["user", "assistant", "tool"]
    #: The message text without the platform's context block.
    text: str
    #: Normalized parts: `text`, `reasoning`, `tool_call`, `tool_result` (long results are shortened).
    parts: list[dict[str, Any]]
    #: Assistant turns: `tool_use`, `end_turn`, `max_tokens`, `refusal`, `tool_budget`, `timeout`,
    #: `canceled` or `error`.
    stop_reason: str
    usage: dict[str, Any]
    error: str
    created_at: UtcDateTime


class ThreadDetailOut(ThreadOut):
    #: The rolling summary that replaces the messages up to `summary_upto_seq` in model requests.
    summary: str
    summary_upto_seq: int
    messages: list[ChatMessageOut]


class ChatMessageIn(RequestModel):
    text: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    #: The user's current selection; omit to keep the thread's.
    context: ThreadContext | None = None
    #: The provider the user was told would answer. When another one would by now, the message is refused with 409
    #: `provider_changed` and sent to nobody.
    expected_provider_id: int | None = None


# --------------------------------------------------------------------------------------------------
# Trade proposals
# --------------------------------------------------------------------------------------------------


class ProposalOut(ApiModel):
    id: int
    account_id: int
    #: `chat` or `agent`.
    source_type: str
    #: `thread:<id>` or `agent:<id>:run:<run id>`.
    source_id: str
    #: Entries with `action` `submit` (symbol, side, type, qty or notional, prices as strings) or `cancel`.
    orders: list[dict[str, Any]]
    rationale: str
    status: Literal["pending", "approved", "rejected", "expired", "executed", "failed"]
    #: After approval: `entries` (the outcome of each order) and `order_ids`.
    result: dict[str, Any]
    world_ts: UtcDateTime | None
    expires_at: UtcDateTime | None
    decided_at: UtcDateTime | None
    created_at: UtcDateTime


# --------------------------------------------------------------------------------------------------
# Trading agents
# --------------------------------------------------------------------------------------------------


class AgentIn(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    account_id: int
    #: The owner's strategy or persona in prose. It cannot lift the risk limits.
    instructions: str = Field(default="", max_length=MAX_INSTRUCTION_CHARS)
    provider_id: int | None = None
    model: str | None = Field(default=None, max_length=128)
    config: AgentConfig = Field(default_factory=AgentConfig)


class AgentPatch(RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    instructions: str | None = Field(default=None, max_length=MAX_INSTRUCTION_CHARS)
    provider_id: int | None = None
    model: str | None = Field(default=None, max_length=128)
    default_provider: bool = False
    config: AgentConfig | None = None


class AgentOut(ApiModel):
    id: int
    account_id: int
    name: str
    instructions: str
    provider_id: int | None
    model: str
    config: AgentConfig
    #: `active` (holds the account's automation slot), `paused`, `stopped` or `error` (paused by the
    #: platform; `error` says why).
    status: Literal["active", "paused", "stopped", "error"]
    next_run_at: UtcDateTime | None
    last_run_at: UtcDateTime | None
    last_world_ts: UtcDateTime | None
    peak_equity: float | None
    consecutive_failures: int
    error: str
    #: Whether the model can know the days of the agent's replay world; `null` in the live world.
    training: TrainingOut | None
    created_at: UtcDateTime
    updated_at: UtcDateTime


class AgentRunIn(RequestModel):
    #: The provider the user was told of: 409 `provider_changed` when another one would get the instructions by now.
    expected_provider_id: int | None = None


class AgentRunOut(ApiModel):
    id: int
    agent_id: int
    account_id: int
    trigger: Literal["schedule", "manual", "replay"]
    world_ts: UtcDateTime
    status: Literal["running", "done", "failed", "refused", "skipped", "canceled"]
    summary: str
    #: The decision record: summary, market view, actions, confidence, order and proposal ids, trades the
    #: risk limits refused.
    decision: dict[str, Any]
    order_ids: list[int]
    #: Tokens used; once a request was answered also ``provider`` (``id``, ``name``, ``protocol``, ``demo``)
    #: and ``model``.
    usage: dict[str, Any]
    #: Whether the model can know this day; `null` in the live world and when no model was asked.
    training: TrainingOut | None = None
    steps: int
    error: str
    started_at: UtcDateTime
    finished_at: UtcDateTime | None


class AgentRunDetailOut(AgentRunOut):
    #: The run's conversation: system prompt, context snapshot, assistant turns and tool results.
    transcript: list[dict[str, Any]]


class AgentMemoryOut(ApiModel):
    id: int
    world_ts: UtcDateTime
    kind: str
    content: str
    created_at: UtcDateTime
