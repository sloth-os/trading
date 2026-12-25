"""Response models of the meta and administration overview routes."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.api.schemas.common import ApiModel, UtcDateTime


class HealthOut(ApiModel):
    status: Literal["ok"]
    database: Literal["ok"]
    market_data: str = Field(description="The data mode, as in `GET /meta`. `connecting` is healthy.")
    sources_answering: bool = Field(description="As in `GET /meta`. A server without an answer is healthy, too.")
    time: UtcDateTime


class MetaOut(ApiModel):
    name: str
    version: str
    registration_mode: Literal["open", "invite", "closed"]
    data_mode: str = Field(
        description="`live`, `hybrid` or `synthetic`; `connecting` while the server still waits for its data sources."
    )
    sources_answering: bool = Field(
        description="`false` while no source of prices for US stocks answers: prices keep their last value, orders "
        "wait, and work goes on by itself when the sources answer again."
    )
    features: dict[str, bool]
    token_scopes: list[str]
    password_min_length: int
    default_starting_cash: str = Field(
        description="What an account or a competition starts with when its `starting_cash` is left out."
    )
    disclaimers: list[str]


class MarketPricesOut(ApiModel):
    """Whether the installation runs on real or generated prices, why, and what a change would mean."""

    #: As in `GET /meta`.
    data_mode: str
    #: The setting `SQ_MARKET_DATA_MODE`; only `auto` decides by itself.
    configured_mode: Literal["auto", "live", "hybrid", "synthetic"]
    reason: str
    sources_answering: bool
    #: `auto` serves generated prices although real ones can be had: `POST /admin/market/real-prices` changes that.
    real_prices_available: bool
    #: Active accounts that trade at real and at generated prices of real symbols.
    accounts_real: int
    accounts_generated: int
    #: Active accounts that stand still because their prices are of another kind than those of the server.
    accounts_standing_still: int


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
