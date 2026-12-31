"""Write ``.env.example`` at the repository root from the application settings.

Every field of :class:`app.core.config.Settings` must be described here exactly once; defaults are read from
the settings class, so the file cannot drift from the code. A field without a description (or a description
of a field that no longer exists) is an error.

Usage: ``uv run python scripts/env_example.py [--check] [output path]``
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from pydantic_core import PydanticUndefined

from app.core.config import Settings

DEFAULT_OUTPUT = Path(__file__).resolve().parents[2] / ".env.example"


class Kind(Enum):
    OPTIONAL = "optional"
    #: Start-up is refused with ``SQ_ENV=production`` while the variable is missing.
    REQUIRED_IN_PRODUCTION = "required in production"
    CREDENTIAL = "secret"
    REQUIRED_CREDENTIAL = "secret, required in production"


@dataclass(frozen=True)
class Entry:
    field: str
    help: str
    kind: Kind = Kind.OPTIONAL
    #: Value written uncommented instead of the commented default.
    value: str | None = None


OPT = Kind.OPTIONAL
REQ = Kind.REQUIRED_IN_PRODUCTION
SECRET = Kind.CREDENTIAL

GROUPS: tuple[tuple[str, tuple[Entry, ...]], ...] = (
    (
        "General",
        (
            Entry(
                "env", "dev, production or test; production refuses unsafe settings at start-up.", value="production"
            ),
            Entry(
                "secret_key",
                "Fernet key(s) encrypting stored LLM API keys, comma-separated for rotation (first encrypts); "
                "create one with `make secret-key` and back it up apart from the database.",
                Kind.REQUIRED_CREDENTIAL,
                value="",
            ),
            Entry(
                "public_url",
                "Public https:// origin of the deployment (Secure cookies, Origin check), no trailing slash.",
                REQ,
                value="",
            ),
            Entry("data_dir", "Directory of the database file and the generated key (a volume in the image)."),
            Entry("database_url", "postgresql://user:password@host/database; empty = SQLite file inside SQ_DATA_DIR."),
            Entry("static_dir", "Directory with the built web client; empty = API only (set by the image)."),
            Entry("trusted_proxies", "Comma-separated reverse-proxy addresses whose X-Forwarded-For is trusted."),
            Entry(
                "docs_enabled",
                "Serve the interactive API documentation under /api/v1/docs (its viewer is loaded from a public CDN); "
                "empty = outside production only.",
            ),
            Entry("app_name", "Product name shown in the API description."),
            Entry("log_level", "DEBUG, INFO, WARNING or ERROR."),
            Entry("log_json", "One JSON object per log line."),
        ),
    ),
    (
        "Identity",
        (
            Entry(
                "registration_mode",
                "open (anyone can sign up), invite (only with a code from an administrator) or closed.",
                REQ,
                value="invite",
            ),
            Entry(
                "admin_username",
                "Bootstrap administrator created (or promoted) at start-up; in production the only way to the first administrator.",
            ),
            Entry("admin_password", "Its initial password; an existing user's password is never changed.", SECRET),
            Entry("session_ttl_hours", "Sliding session lifetime."),
            Entry("session_absolute_ttl_hours", "Absolute session lifetime."),
            Entry("cookie_secure", "Force the Secure cookie flag; empty = derived from SQ_PUBLIC_URL."),
            Entry(
                "password_min_length",
                "Minimum password length; 15 is recommended for a server that is open to everybody.",
            ),
            Entry("login_max_failures", "Failed sign-ins before a lock."),
            Entry(
                "login_lock_minutes",
                "Duration of the first lock; the second lasts 4 times, every further one 24 times as long.",
            ),
        ),
    ),
    (
        "Per-user limits (Admin > Registration and limits changes them at run time, except those of competitions and agent trials)",
        (
            Entry("max_accounts_per_user", "Trading accounts per user."),
            Entry("max_worlds_per_user", "Replay and synthetic worlds per user."),
            Entry("max_agents_per_user", "Trading agents per user."),
            Entry("max_deployments_per_user", "Deployed bots per user."),
            Entry("max_strategies_per_user", "Saved strategies per user."),
            Entry("max_competitions_per_user", "Unfinished competitions one user may organize."),
            Entry("max_competition_members", "Members of one competition."),
            Entry("max_agent_trials_per_user", "Unfinished agent trials (an agent repeated over one market) per user."),
            Entry("max_agent_trial_runs", "Runs of the agent in one trial, all repetitions together."),
            Entry("max_agent_trial_sessions", "Trading sessions of one repetition of a trial."),
            Entry("max_concurrent_jobs_per_user", "Backtests, optimizations and analyses running at once per user."),
            Entry("max_open_orders_per_account", "Working orders per account."),
            Entry("default_starting_cash", "Simulated cash of a new account."),
        ),
    ),
    (
        "Outbound HTTP",
        (
            Entry(
                "outbound_proxy",
                "Proxy URL for market data and LLM requests; empty = direct. Allowed private model hosts are always reached directly.",
            ),
            Entry("ca_bundle", "PEM file with extra trusted certificate authorities."),
        ),
    ),
    (
        "Market data",
        (
            Entry(
                "market_data_mode",
                "auto (real prices when the sources answer; accounts keep their kind), live, hybrid (demonstrations) or synthetic (no network).",
            ),
            Entry("http_user_agent", "User-Agent for public data endpoints; must not identify a person."),
            Entry("market_providers_disabled", "Comma-separated provider ids to switch off, e.g. nasdaq,coinbase."),
            Entry("live_tick_seconds", "Seconds between live simulator ticks (quote refresh, order matching)."),
            Entry("quote_ttl_seconds", "How long a cached quote counts as fresh."),
            Entry("market_poller_enabled", "Background quote polling and data refresh."),
            Entry("market_backfill_years", "Years of daily history fetched for a new symbol."),
            Entry("market_max_hot_symbols", "Symbols one live tick asks for; with more, the users take turns."),
            Entry("synthetic_seed", "Seed of the synthetic market generator."),
            Entry("benchmark_symbol", "Benchmark for performance comparisons."),
        ),
    ),
    (
        "LLM",
        (
            Entry("demo_llm_enabled", "Built-in keyless demo model for users without a provider."),
            Entry(
                "llm_allowed_private_hosts", "host[:port] entries users may reach although private, e.g. ollama:11434."
            ),
            Entry("llm_allow_insecure_http", "Allow plain http:// base URLs for public hosts."),
            Entry("llm_request_timeout_seconds", "Timeout of one model request."),
            Entry("llm_max_concurrency_per_user", "Model requests in flight per user."),
            Entry(
                "llm_default_daily_token_limit",
                "Daily tokens per user on shared providers (0 = unlimited); administrators can give a user another number.",
            ),
            Entry("system_llm_protocol", "Shared provider for all users: openai or anthropic; empty = none."),
            Entry("system_llm_base_url", "Its base URL."),
            Entry("system_llm_api_key", "Its API key.", SECRET),
            Entry("system_llm_model", "Its model id."),
            Entry("system_llm_name", "Its display name."),
        ),
    ),
    (
        "Background work",
        (
            Entry("scheduler_enabled", "Background ticks (live simulator, bots, agents, housekeeping)."),
            Entry("worker_processes", "Worker processes for backtests and optimizations (0 = CPUs minus one)."),
            Entry("job_timeout_seconds", "Time limit of one job."),
            Entry("walk_forward_max_runs", "Most backtests of one walk-forward analysis (windows x parameter sets)."),
        ),
    ),
    (
        "Retention (0 keeps the entries)",
        (
            Entry("retention_audit_days", "Days after which entries of the audit log are deleted."),
            Entry("retention_notifications_days", "Days after which read notifications are deleted."),
            Entry(
                "retention_news_days", "Days after which stored headlines that no source lists any more are deleted."
            ),
        ),
    ),
)

HEADER = """\
# SlothQuant configuration. Copy to .env and edit; .env is never committed.
# Generated by backend/scripts/env_example.py from app/core/config.py - do not edit by hand.
#
# Commented lines show the default. Lines marked [required in production] must be set in production
# mode, otherwise the server refuses to start; lines marked [secret] hold credentials.
# What an administrator has changed on the page Registration and limits wins over this file.
# The server must run as ONE process: never set WEB_CONCURRENCY or --workers above 1.
"""

COMPOSE_SECTION = """\
# --- docker compose (read by docker-compose.yml, not by the application) ---
# Host port the service is published on (bound to 127.0.0.1; put a TLS reverse proxy in front).
# HOST_PORT=8000
"""


def variable_name(field: str) -> str:
    return f"{Settings.model_config.get('env_prefix', '')}{field}".upper()


def _default_text(field: str) -> str:
    default: Any = Settings.model_fields[field].default
    if default is PydanticUndefined:
        factory = Settings.model_fields[field].default_factory
        default = factory() if factory is not None else None  # type: ignore[call-arg]
    if default is None:
        return ""
    if isinstance(default, SecretStr):
        raise ValueError(f"{field}: a secret must not have a default")
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, list):
        return ",".join(str(item) for item in default)
    return str(default)


def check_coverage() -> None:
    """Every setting is described exactly once and nothing else is."""
    described = [entry.field for _, entries in GROUPS for entry in entries]
    duplicates = sorted({name for name in described if described.count(name) > 1})
    missing = sorted(set(Settings.model_fields) - set(described))
    unknown = sorted(set(described) - set(Settings.model_fields))
    problems = [
        f"{label}: {', '.join(names)}"
        for label, names in (("described twice", duplicates), ("not described", missing), ("unknown", unknown))
        if names
    ]
    if problems:
        raise ValueError("scripts/env_example.py does not match Settings - " + "; ".join(problems))


def render() -> str:
    check_coverage()
    lines = [HEADER]
    for title, entries in GROUPS:
        lines.append(f"# --- {title} ---")
        for entry in entries:
            marker = "" if entry.kind is Kind.OPTIONAL else f" [{entry.kind.value}]"
            lines.append(f"# {entry.help}{marker}")
            if entry.value is not None:
                lines.append(f"{variable_name(entry.field)}={entry.value}")
            else:
                lines.append(f"# {variable_name(entry.field)}={_default_text(entry.field)}")
        lines.append("")
    lines.append(COMPOSE_SECTION)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="fail when the file on disk is out of date")
    args = parser.parse_args(argv)
    document = render()
    if args.check:
        current = args.output.read_text(encoding="utf-8") if args.output.exists() else ""
        if current != document:
            print(f"{args.output} is out of date: run scripts/env_example.py", file=sys.stderr)
            return 1
        return 0
    args.output.write_text(document, encoding="utf-8")
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
