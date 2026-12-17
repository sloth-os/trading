# Operations

## 1. Deployment shapes

| Shape | When | Notes |
|---|---|---|
| **Single container, SQLite** (default) | personal use, classrooms, small teams | one process serves the API, the web client, the scheduler and the job runner; data in one volume |
| Single container, PostgreSQL | larger installs | `SQ_DATABASE_URL=postgresql+asyncpg://…`; still one application process |
| Several replicas | not supported in v1 | the event bus, rate limits and quote cache are in-process; the scheduler lease only prevents double scheduling |

The process must run with **one worker**. CPU-bound work (backtests, optimizations) runs in spawned worker
processes managed by the job runner, so the event loop stays responsive.

```bash
docker compose up -d            # builds the image, serves http://localhost:8000
```

Put a TLS-terminating reverse proxy in front for anything but local use, set `SQ_PUBLIC_URL` to the public
origin (this enables `Secure` cookies and strict `Origin` checks) and list the proxy in `SQ_TRUSTED_PROXIES`.
Response buffering must be off for `/api/v1/stream` and the streaming POST endpoints.

## 2. Configuration

All settings are environment variables with the prefix `SQ_` (or a `.env` file). The complete list with
defaults lives in `backend/app/core/config.py`; the ones operators usually touch:

| Variable | Default | Purpose |
|---|---|---|
| `SQ_DATA_DIR` | `./data` | database file, generated secret key |
| `SQ_DATABASE_URL` | SQLite in the data directory | SQLAlchemy async URL |
| `SQ_SECRET_KEY` | generated on first start | Fernet key(s) for stored LLM keys; comma-separated for rotation, first one encrypts |
| `SQ_PUBLIC_URL` | empty | public origin of the deployment |
| `SQ_REGISTRATION_MODE` | `open` | `open`, `invite`, `closed` |
| `SQ_ADMIN_USERNAME`, `SQ_ADMIN_PASSWORD` | empty | bootstrap administrator |
| `SQ_MARKET_DATA_MODE` | `auto` | `auto`, `live`, `hybrid`, `synthetic` |
| `SQ_MARKET_PROVIDERS_DISABLED` | empty | for example `sina,tencent` |
| `SQ_HTTP_CONTACT` | empty | contact string for sources that require a declared client |
| `SQ_OUTBOUND_PROXY`, `SQ_CA_BUNDLE` | empty | egress proxy and extra trust anchors |
| `SQ_DEMO_LLM_ENABLED` | `true` | built-in demo model for users without a provider |
| `SQ_SYSTEM_LLM_PROTOCOL` / `_BASE_URL` / `_API_KEY` / `_MODEL` | empty | optional shared provider for all users |
| `SQ_LLM_DEFAULT_DAILY_TOKEN_LIMIT` | `300000` | per-user allowance on shared providers |
| `SQ_LLM_ALLOWED_PRIVATE_HOSTS` | empty | `host:port` pairs users may reach although private (local model servers) |
| `SQ_SCHEDULER_ENABLED` | `true` | background ticks (live simulator, bots, agents, data refresh) |
| `SQ_WORKER_PROCESSES` | CPUs − 1 | concurrent CPU jobs |

## 3. Data, migrations, backups

* Schema migrations are Alembic revisions applied automatically at start-up; downgrade is not supported.
* SQLite runs in WAL mode with one writer connection and a separate read pool. Keep the data directory on a
  local filesystem (not a network share).
* Backups: for SQLite use `VACUUM INTO` or the online backup API while the service runs — never copy the live
  file; for PostgreSQL use the usual tools. Back up the secret key separately: without it stored LLM keys cannot
  be decrypted (everything else remains usable and users re-enter their keys).
* Market data is a cache: deleting bars only costs a re-download.

## 4. Background work

| Loop | Cadence | Work |
|---|---|---|
| Live simulator tick | `SQ_LIVE_TICK_SECONDS` (15 s) | refresh quotes of symbols with working orders or positions, match orders, publish updates |
| Session maintenance | at session open and close | dividends on ex-dates, expiry of day orders, financing accrual, margin checks, equity snapshots |
| Replay worlds | on demand / while playing | step the virtual clock, run bots and agents bound to the world |
| Bots | after each completed session | evaluate deployed strategies |
| Agents | per agent schedule | run model-driven agents within their budgets |
| Market data | continuous, paced | quote polling, incremental bar refresh, corporate-action checks |
| Housekeeping | hourly | session expiry, proposal expiry, job retention |
| Job runner | continuous | backtests and optimizations in worker processes, analyses and agent runs as async tasks |

Jobs that were running when the process stopped are marked failed (or re-queued where safe) at the next start.

## 5. Observability

* Logs to stdout, optionally JSON (`SQ_LOG_JSON`), with request ids and redaction of key-like values.
* `GET /api/v1/health` checks the database; the admin pages show market-data source health (per-source circuit
  state, last success and last error), job queue state and model usage per user.
* The usage ledger records every model request (tokens, duration, status) without prompt or completion text.

## 6. Capacity notes

* SQLite handles several hundred small write transactions per second through the async stack; write-heavy
  paths are batched (bars, quote snapshots) and throttled (job progress).
* Upstream data load scales with distinct symbols, not with users: 20 hot symbols cost about four requests per
  minute per source at the default cadence; the number of hot symbols is capped.
* A 20-year daily backtest of ten symbols takes on the order of seconds on one core; optimizations parallelize
  across worker processes.

## 7. Development

```bash
cd backend && uv sync && uv run pytest -q            # backend tests (offline)
SQ_LIVE_TESTS=1 uv run pytest tests/live -q          # opt-in: paced probes of the public data sources
uv run uvicorn app.main:app --reload                 # API on :8000
cd frontend && pnpm install && pnpm dev              # web client on :5173, proxying /api
```

Quality gates in CI: `ruff format --check`, `ruff check`, `mypy --strict`, `pytest`, the web client's type
check, unit tests and build, the OpenAPI drift check, and the end-to-end suite against synthetic data and the
demo model.
