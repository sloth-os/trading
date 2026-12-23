"""Application settings.

Every setting can be supplied as an environment variable with the ``SQ_`` prefix (or in a ``.env`` file),
for example ``SQ_DATABASE_URL`` or ``SQ_REGISTRATION_MODE``. Defaults are chosen so that a fresh checkout
starts with no configuration at all.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

__all__ = ["ConfigurationError", "Settings", "get_settings", "production_config_errors", "reset_settings_cache"]

CsvList = Annotated[list[str], NoDecode]

_ENV_ALIASES = {"production": "prod", "development": "dev"}
_DATABASE_DRIVERS = {
    "sqlite": "sqlite+aiosqlite",
    "postgresql": "postgresql+asyncpg",
    "postgres": "postgresql+asyncpg",
}


class ConfigurationError(RuntimeError):
    """The configuration is not safe to start with; the message names every offending setting."""


def _database_address(value: str) -> str:
    """``value`` for the drivers in use: what hosting services give out, ``postgres://…?sslmode=require``, is
    understood. The messages do not quote it, because it holds a password."""
    if value.count("@") > 1 and value.strip().startswith("postgres"):
        # Otherwise the end of the password would be taken for the name of the server and appear in messages.
        raise ConfigurationError(
            "SQ_DATABASE_URL: write an @ in the password as %40 (and %, / and # as %25, %2F and %23)"
        )
    try:
        url = make_url(value.strip())
    except (ArgumentError, ValueError):
        raise ConfigurationError("SQ_DATABASE_URL is not the address of a database") from None
    driver = _DATABASE_DRIVERS.get(url.get_backend_name())
    if driver is None:
        raise ConfigurationError("SQ_DATABASE_URL: only SQLite and PostgreSQL databases are supported")
    query = dict(url.query)
    if driver.startswith("postgresql"):
        if "channel_binding" in query:
            raise ConfigurationError("SQ_DATABASE_URL: the driver cannot do channel_binding, leave this parameter out")
        if "ssl" in query:  # the way the driver spells it in Python
            query["sslmode"] = query.pop("ssl")
    return url.set(drivername=driver, query=query).render_as_string(hide_password=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SQ_", env_file=".env", extra="ignore")

    # --- general -------------------------------------------------------------------------------
    #: ``prod`` (or ``production``) enables the start-up checks of :func:`production_config_errors`.
    env: Literal["dev", "prod", "test"] = "dev"
    app_name: str = "SlothQuant"
    log_level: str = "INFO"
    log_json: bool = False
    data_dir: Path = Path("./data")
    #: ``postgresql://user:password@host/database``. Empty = SQLite file inside ``data_dir``.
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
    #: The interactive API documentation. Its page runs a viewer loaded from a public CDN on the origin of the
    #: application. ``None`` = served outside production only.
    docs_enabled: bool | None = None

    # --- identity ------------------------------------------------------------------------------
    registration_mode: Literal["open", "invite", "closed"] = "open"
    #: Optional bootstrap administrator, created (or promoted) at start-up.
    admin_username: str = ""
    admin_password: SecretStr | None = None
    session_ttl_hours: int = 24 * 7
    session_absolute_ttl_hours: int = 24 * 30
    cookie_secure: bool | None = None
    password_min_length: int = 10
    login_max_failures: int = Field(default=8, ge=1)
    #: The first lock; the second one lasts 4 times and every further one 24 times as long.
    login_lock_minutes: int = Field(default=15, ge=1)

    # --- per-user limits -----------------------------------------------------------------------
    max_accounts_per_user: int = 12
    max_worlds_per_user: int = 6
    max_agents_per_user: int = 5
    max_deployments_per_user: int = 10
    max_strategies_per_user: int = 200
    #: Competitions a user may organize at the same time (finished ones do not count).
    max_competitions_per_user: int = 5
    max_competition_members: int = 100
    #: Trials that repeat an agent: unfinished ones per user, runs of the agent and sessions of one trial.
    max_agent_trials_per_user: int = Field(default=1, ge=1)
    max_agent_trial_runs: int = Field(default=300, ge=2)
    max_agent_trial_sessions: int = Field(default=260, ge=2, le=1000)
    max_concurrent_jobs_per_user: int = 2
    max_open_orders_per_account: int = 200
    default_starting_cash: str = "100000"

    # --- outbound HTTP ------------------------------------------------------------------------
    #: Proxy URL for every outbound request (market data and LLM endpoints). Empty = market data
    #: honours the standard proxy environment variables, LLM endpoints are reached directly.
    #: Hosts in ``llm_allowed_private_hosts`` are always reached directly.
    outbound_proxy: str = ""
    #: PEM bundle with extra trusted certificate authorities. Empty = the system trust store.
    ca_bundle: str = ""

    # --- market data ---------------------------------------------------------------------------
    #: ``auto``: probe the public sources at start-up and use them when they answer, otherwise fall
    #: back to ``synthetic``. ``live``: public sources only. ``hybrid``: public sources with labelled
    #: synthetic data as the last resort. ``synthetic``: deterministic generated data, no network.
    market_data_mode: Literal["auto", "live", "hybrid", "synthetic"] = "auto"
    #: Browser-like User-Agent some public endpoints require. Must not identify a person.
    http_user_agent: str = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    #: Provider ids to switch off, for example ``nasdaq,coinbase``.
    market_providers_disabled: CsvList = Field(default_factory=list)
    #: Seconds between live simulator ticks (quote refresh and order matching).
    live_tick_seconds: float = 15.0
    quote_ttl_seconds: float = 15.0
    #: Background quote polling and data refresh jobs (switched off in tests).
    market_poller_enabled: bool = True
    market_backfill_years: int = 20
    market_max_hot_symbols: int = 100
    #: Seed of the synthetic market generator.
    synthetic_seed: int = Field(default=1, ge=-(2**31), lt=2**31)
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
    #: Most backtests one walk-forward analysis may need (windows times parameter sets).
    walk_forward_max_runs: int = 5000

    # --- retention -----------------------------------------------------------------------------
    #: Days after which entries are deleted; 0 keeps them.
    retention_audit_days: int = Field(default=365, ge=0)
    #: Read notifications only: unread ones stay.
    retention_notifications_days: int = Field(default=180, ge=0)
    retention_news_days: int = Field(default=90, ge=0)

    @field_validator("env", mode="before")
    @classmethod
    def _normalize_env(cls, value: object) -> object:
        if isinstance(value, str):
            name = value.strip().lower()
            return _ENV_ALIASES.get(name, name)
        return value

    @field_validator("trusted_proxies", "market_providers_disabled", "llm_allowed_private_hosts", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return _database_address(self.database_url)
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
    def docs_served(self) -> bool:
        return self.env != "prod" if self.docs_enabled is None else self.docs_enabled

    @property
    def resolved_worker_processes(self) -> int:
        if self.worker_processes > 0:
            return self.worker_processes
        return max(1, (os.cpu_count() or 2) - 1)


def production_config_errors(settings: Settings, environ: Mapping[str, str] | None = None) -> list[str]:
    """What makes ``settings`` unsafe for a production deployment (empty outside production).

    ``environ`` is the process environment; it is consulted for the worker count that ASGI servers read
    from ``WEB_CONCURRENCY``.
    """
    if settings.env != "prod":
        return []
    environ = os.environ if environ is None else environ
    errors: list[str] = []
    if settings.secret_key is None or not settings.secret_key.get_secret_value().strip():
        errors.append(
            "SQ_SECRET_KEY is not set: production needs an explicit encryption key for stored LLM API keys "
            "that is kept outside the data directory and backed up"
        )
    if not settings.public_url.lower().startswith("https://"):
        errors.append(
            "SQ_PUBLIC_URL must be the public https:// origin of the deployment: Secure cookies and the "
            "Origin check depend on it"
        )
    if settings.cookie_secure is False:
        errors.append("SQ_COOKIE_SECURE=false sends the session cookie over plain HTTP: remove it")
    if "registration_mode" not in settings.model_fields_set:
        errors.append(
            "SQ_REGISTRATION_MODE is not set: choose open, invite or closed explicitly (the default lets "
            "anyone who reaches the server create an account)"
        )
    workers = environ.get("WEB_CONCURRENCY", "").strip()
    if workers and workers != "1":
        errors.append(
            f"WEB_CONCURRENCY={workers}: the application must run as exactly one server process (schedulers, "
            "rate limits and the event bus live in process)"
        )
    return errors


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Forget the cached settings (tests change the environment between cases)."""
    get_settings.cache_clear()
