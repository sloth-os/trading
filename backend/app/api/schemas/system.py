"""Response models of the meta and administration overview routes."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.api.schemas.common import ApiModel, UtcDateTime


class HealthOut(ApiModel):
    status: Literal["ok"]
    database: Literal["ok"]
    market_data: str = Field(description="The data mode, as in `GET /meta`. `connecting` is healthy.")
    time: UtcDateTime


class MetaOut(ApiModel):
    name: str
    version: str
    registration_mode: Literal["open", "invite", "closed"]
    data_mode: str = Field(
        description="`live`, `hybrid` or `synthetic`; `connecting` while the server still waits for its data sources."
    )
    features: dict[str, bool]
    token_scopes: list[str]
    password_min_length: int
    disclaimers: list[str]


class UserStats(ApiModel):
    total: int
    active: int
    disabled: int
    admins: int


class ModelUsageStats(ApiModel):
    requests_24h: int
    input_tokens_24h: int
    output_tokens_24h: int
    requests_total: int


class StatsOut(ApiModel):
    users: UserStats
    accounts: int
    orders: int
    #: Number of jobs per status.
    jobs: dict[str, int]
    jobs_running_now: int
    model_usage: ModelUsageStats
    open_streams: int
