"""Schemas of the LLM provider and AI feature routes.

API keys only ever travel inwards: request models hold them as ``SecretStr`` and no response model has a
key field (responses carry ``has_key`` and ``api_key_hint``).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, SecretStr

from app.api.schemas.common import ApiModel, RequestModel, UtcDateTime

__all__ = [
    "AnalysisIn",
    "AnalysisOut",
    "CapabilityProbeOut",
    "ConnectionOut",
    "ModelsOut",
    "PresetOut",
    "ProbeIn",
    "ProviderIn",
    "ProviderOut",
    "ProviderPatch",
    "QuotaOut",
    "StrategyBuildIn",
    "SystemProviderIn",
    "SystemProviderPatch",
    "UsageBucketOut",
    "UsageOut",
]

Protocol = Literal["openai", "anthropic"]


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
    #: Daily token allowance on shared system providers; 0 = unlimited.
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
    status: Literal["queued", "running", "done", "failed", "refused"]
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
