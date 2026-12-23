# SlothQuant backend

A Python application (3.12 or newer, developed on 3.13): one FastAPI process that serves the HTTP API and the built web client, matches orders, runs the
schedulers and hands backtests to worker processes. Data is in SQLite, or in PostgreSQL on request. The [design documents](../docs/design/00-overview.md)
explain the architecture.

## Commands

Run these in `backend/`; `make help` in the repository root lists shortcuts.

| Command | What it does |
|---|---|
| `uv sync` | install the locked dependencies |
| `uv run uvicorn app.main:app --reload` | API on port 8000; the database is created in `data/` |
| `uv run pytest -q -n auto --dist worksteal` | all tests, offline |
| `uv run ruff format app tests scripts` / `uv run ruff check app tests scripts` / `uv run mypy app` | format, lint, strict types |
| `uv run python scripts/export_openapi.py` | rewrite `openapi.json` after a change of the API; then `pnpm gen:api` in `frontend/` |
| `uv run python scripts/env_example.py` | rewrite `../.env.example` after a change of the settings |
| `uv run python scripts/strategy_reference.py` | rewrite the function catalogue in `../docs/guide/strategies.md` after a change of the expression language |
| `uv run python scripts/gen_schema_doc.py` | rewrite the schema reference in the design documents after a change of the models |
| `uv run alembic check` | tells whether the models have changes without a migration (needs a migrated database: start the server once) |
| `uv run python scripts/backup.py create <directory>` | consistent backup of a running server |
| `uv run python scripts/reset_password.py <username>` | temporary password for a user (the server may run) |
| `uv run python scripts/reencrypt_secrets.py` | encrypt the stored model keys with the first key of `SQ_SECRET_KEY` (the server may run) |

`SQ_LIVE_TESTS=1 uv run pytest tests/live -q` also asks the public market-data sources, slowly and on purpose only.

Settings are environment variables with the prefix `SQ_`, or lines in `backend/.env`; see [`.env.example`](../.env.example).
`SQ_MARKET_DATA_MODE=synthetic` works without network.

## Layout

| Package | Responsibility |
|---|---|
| `app/core` | settings, clock, errors, events, logging, money, rate limits, encryption |
| `app/db` | models, sessions; migrations are in `alembic/versions/` |
| `app/engine` | orders, matching, accounting, margin: pure functions, no I/O |
| `app/quant` | expression language, strategy runner, backtester, metrics, optimizer: no database, no network |
| `app/marketdata` | sources, pacing, storage, calendars, the synthetic market |
| `app/sim` | worlds, accounts, the live tick, replay, corporate actions, snapshots, leaderboard, competitions |
| `app/workbench` | strategy library, backtest and optimization jobs, bots, screener |
| `app/llm` | both model protocols, demo model, tool loop, structured output: no database |
| `app/ai` | providers, copilot, analyst and its scorecard, strategy builder, agents and their trials, risk limits, proposals |
| `app/identity` | users, sessions, tokens, invitations, administration |
| `app/jobs` | scheduler, job queue, worker processes |
| `app/api` | routers and schemas |

## Rules

- `engine`, `quant` and `llm` never import `db`.
- Money, quantities and fill prices are `Decimal`, and strings in JSON. Market data is floating point.
- Whatever reads market data for a user goes through the view of a world, which cuts everything after its clock.
- Every query for user data is scoped to its owner; a foreign id answers 404.
- Outbound requests go through `app/marketdata/http.py` (paced) or `app/llm/guard.py` (address checks). Both use `httpx2`.
- Migrations only go forward, and the server applies them when it starts.
