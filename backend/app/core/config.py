"""Application settings.

Every setting can be supplied as an environment variable with the ``SQ_`` prefix (or in a ``.env`` file),
for example ``SQ_DATABASE_URL`` or ``SQ_REGISTRATION_MODE``. Defaults are chosen so that a fresh checkout
starts with no configuration at all.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

CsvList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SQ_", env_file=".env", extra="ignore")

    # --- general -------------------------------------------------------------------------------
    env: Literal["dev", "prod", "test"] = "dev"
    app_name: str = "SlothQuant"
    log_level: str = "INFO"
    log_json: bool = False
    data_dir: Path = Path("./data")
    #: SQLAlchemy async URL. Empty = SQLite file inside ``data_dir``.
    database_url: str = ""
    #: Fernet key(s) used to encrypt stored LLM API keys; comma-separated, first one encrypts.
    #: Empty = generated on first start and kept in ``<data_dir>/secret.key``.
    secret_key: SecretStr | None = None
    #: Public origin of the deployment (``https://quant.example.com``). Enables strict Origin checks
    #: and ``Secure`` cookies when it starts with ``https://``.
    public_url: str = ""
    #: Directory with the built web client (``index.html`` + assets). Empty = API only.
    static_dir: str = ""
    #: Comma-separated proxy addresses whose ``X-Forwarded-For`` header is trusted.
    trusted_proxies: CsvList = Field(default_factory=list)
    docs_enabled: bool = True

    # --- identity ------------------------------------------------------------------------------
    registration_mode: Literal["open", "invite", "closed"] = "open"
    #: Optional bootstrap administrator, created (or promoted) at start-up.
    admin_username: str = ""
    admin_password: SecretStr | None = None
    session_ttl_hours: int = 24 * 7
    session_absolute_ttl_hours: int = 24 * 30
    cookie_secure: bool | None = None
    password_min_length: int = 10
    login_max_failures: int = 8
    login_lock_minutes: int = 15

    # --- per-user limits -----------------------------------------------------------------------
    max_accounts_per_user: int = 12
    max_worlds_per_user: int = 6
    max_agents_per_user: int = 5
    max_deployments_per_user: int = 10
    max_strategies_per_user: int = 200
    max_concurrent_jobs_per_user: int = 2
    max_open_orders_per_account: int = 200
    default_starting_cash: str = "100000"

    # --- market data ---------------------------------------------------------------------------
    #: ``auto`` = public sources with a synthetic universe next to them; ``synthetic`` = no network.
    market_data_mode: Literal["auto", "synthetic"] = "auto"
    http_user_agent: str = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    #: Contact string some public APIs ask automated clients to send (for example SEC EDGAR).
    http_contact: str = ""
    market_providers_disabled: CsvList = Field(default_factory=list)
    alphavantage_api_key: SecretStr | None = None
    finnhub_api_key: SecretStr | None = None
    tiingo_api_key: SecretStr | None = None
    twelvedata_api_key: SecretStr | None = None
    fred_api_key: SecretStr | None = None
    live_tick_seconds: float = 15.0
    quote_ttl_seconds: float = 15.0
    benchmark_symbol: str = "SPY"

    # --- LLM -----------------------------------------------------------------------------------
    demo_llm_enabled: bool = True
    #: ``host`` or ``host:port`` entries that user-supplied LLM base URLs may reach even though they
    #: resolve to private addresses (for example ``localhost:11434`` for a local Ollama).
    llm_allowed_private_hosts: CsvList = Field(default_factory=list)
    #: Allow plain ``http://`` LLM base URLs for public hosts (never needed for hosted providers).
    llm_allow_insecure_http: bool = False
    llm_request_timeout_seconds: float = 180.0
    llm_max_concurrency_per_user: int = 2
    #: Daily token allowance per user on shared system providers (0 = unlimited).
    llm_default_daily_token_limit: int = 300_000
    #: Optional system-wide provider created at start-up and shared with every user.
    system_llm_protocol: Literal["", "openai", "anthropic"] = ""
    system_llm_base_url: str = ""
    system_llm_api_key: SecretStr | None = None
    system_llm_model: str = ""
    system_llm_name: str = "System model"

    # --- background work -----------------------------------------------------------------------
    scheduler_enabled: bool = True
    #: Worker processes for backtests and optimizations (0 = number of CPUs minus one, at least 1).
    worker_processes: int = 0
    job_timeout_seconds: int = 900

    @field_validator("trusted_proxies", "market_providers_disabled", "llm_allowed_private_hosts", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite+aiosqlite:///{(self.data_dir / 'slothquant.db').as_posix()}"

    @property
    def is_sqlite(self) -> bool:
        return self.resolved_database_url.startswith("sqlite")

    @property
    def cookies_secure(self) -> bool:
        if self.cookie_secure is not None:
            return self.cookie_secure
        return self.public_url.lower().startswith("https://")

    @property
    def resolved_worker_processes(self) -> int:
        if self.worker_processes > 0:
            return self.worker_processes
        return max(1, (os.cpu_count() or 2) - 1)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Forget the cached settings (tests change the environment between cases)."""
    get_settings.cache_clear()
