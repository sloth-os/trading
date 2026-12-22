# 06 — Technology stack: versions and backend

> **State: partial.** The report covers the version matrices for both halves of the application (section 1), the backend (section 2) and
> the log of the backend validation (section 6). Sections 3 (frontend), 4 (deployment), 5 (reference architecture), 7 (sources) and
> 8 (open questions) were planned and never written; they have been removed and the other sections keep their numbers.
> What was built instead of them is described in [`08-frontend.md`](../design/08-frontend.md),
> [`10-operations.md`](../design/10-operations.md) and [`00-overview.md`](../design/00-overview.md).

Research track 6 of 6. Date of all live checks: **2026-12-10**.
Scope: concrete, mutually compatible versions, and backend recommendations, for a
multi-user AI quant trading platform with a built-in paper-trading simulator
(FastAPI backend, React SPA, SQLite by default / optional Postgres, single-container deploy).

Evidence labels used throughout:

- **[V]** verified-live — observed today on this machine (registry JSON, a resolved lockfile, an executed script, a build).
- **[D]** documented — taken from current upstream documentation / changelog / source shipped in the installed package.
- **[I]** inferred — engineering judgement or extrapolation; not directly tested.

Throwaway validation projects live outside the repo (scratch directory); the commands, resolved versions and
every problem met are recorded in section 6.

---

## 1. Decision summary

### 1.1 Headline corrections to the working assumptions

| Assumption going in | What the live check shows (2026-12-10) | Consequence |
|---|---|---|
| "Starlette 0.x, FastAPI 0.11x" | FastAPI **0.166.0** requires `starlette>=1.6.0`; Starlette is **1.10.0** (1.0.0 shipped 2026-03-22). FastAPI also hard-depends on `opentelemetry-api>=1.44.0` and ships `fastapi.sse`. [V] | Use Starlette 1.x APIs only; native SSE is available. |
| "SQLAlchemy 2.0" | **SQLAlchemy 2.1.10** (2.1.0 shipped 2026-09-24). [V] | Follow the 2.1 SQLite transaction guidance (section 2.4). |
| "pandas 2.x" | **pandas 3.1.2** (3.0.0 shipped 2026-01-21) with numpy **2.5.5**. `exchange_calendars 4.13.4` installs and works on top of it. [V] | Write pandas-3-clean code from day one (section 2.5). |
| "httpx is the HTTP client" | `anthropic 2.19.0` and `openai 3.66.0` both depend on **`httpx2`** (`github.com/pydantic/httpx2`, 2.18.1) and *reject* an `httpx.AsyncClient`. `httpx` itself is at 0.29.0 with one release in 12 months. `respx` does not intercept httpx2 traffic. [V] | Standardise the application on `httpx2`; mock with `httpx2.MockTransport` (section 2.6). |
| "APScheduler 4 might be ready" | Latest stable **3.11.3** (2026-06-28); 4.x is still `4.0.0a6` from 2025-04-27. [V] | Use 3.11.x behind an adapter, in-memory job store only (section 2.7). |
| "TypeScript 5.x, Vite 6/7, ESLint" | `create-vite 9.4.0` scaffolds **TypeScript 7.0.2**, **Vite 8.4.2**, `@vitejs/plugin-react 6.3.1`, and **oxlint** as the default linter (ESLint is opt-in via `--eslint`). [V] | Versions in section 1.3. |
| "React Router 7" | **react-router 8.5.4** (engines `node >=22.22.0`, peer `react >=19.2.7`). `react-router-dom` stays on 7.x (shim only). [V] | Import from `react-router`; build image must have Node >= 22.22. |
| "TanStack Table v8" | **@tanstack/react-table 9.3.1**. [V] | Use the v9 API. |

### 1.2 Backend version matrix (all resolved together by `uv lock` on CPython 3.13.18) [V]

| Concern | Choice | Version (released) | Python 3.13 | Notes |
|---|---|---|---|---|
| Language | CPython | 3.13.18 (local) | — | cp314/cp315 wheels exist for every compiled dependency below, so 3.14 is an open upgrade path |
| Web framework | `fastapi` | 0.166.0 (2026-12-09) | py>=3.11 | 117 releases in the last 365 days — pin and upgrade deliberately |
| ASGI toolkit | `starlette` | 1.10.0 (2026-10-24) | py>=3.11 | 1.0.0 on 2026-03-22 |
| Validation | `pydantic` / `pydantic-core` | 2.14.4 / 2.50.5 (2026-11-19) | cp313 wheel | pydantic v1 line still gets releases (1.10.27) but is not used |
| Settings | `pydantic-settings` | 2.16.4 (2026-12-03) | py>=3.11 | |
| Server | `uvicorn[standard]` | 0.56.0 (2026-12-07) | py>=3.11 | pulls `uvloop 0.24.0`, `httptools 0.9.0`, `websockets 17.4`, `watchfiles 1.3.0` |
| ORM / SQL | `sqlalchemy[asyncio]` | 2.1.10 (2026-12-04) | cp313 wheel | `greenlet 3.5.6` |
| SQLite driver | `aiosqlite` | 0.22.1 (2025-12-23) | pure Python | bundled SQLite library in this CPython build: 3.53.1 |
| Postgres driver | `asyncpg` | 0.32.0 (2026-10-06) | cp313 wheel | alternative `psycopg[binary,pool] 3.3.10` (LGPL-3.0) also installs |
| Migrations | `alembic` | 1.20.1 (2026-10-22) | py>=3.10 | |
| Numerics | `numpy` | 2.5.5 (2026-11-15) | cp313 wheel, py>=3.12 | 2.6.0rc1 published 2026-12-08 |
| Dataframes | `pandas` | 3.1.2 (2026-11-30) | cp313 wheel | `polars 2.2.0` installs too (optional, not adopted) |
| Calendars | `exchange-calendars` | 4.13.4 (2026-11-29) | pure Python | requires only `pandas>=1.5`, works on pandas 3.1.2 |
| HTTP client | `httpx2` | 2.18.1 (2026-12-07) | py>=3.11 | brought in by both LLM SDKs |
| LLM SDKs | `anthropic` / `openai` | 2.19.0 (2026-12-09) / 3.66.0 (2026-12-07) | py>=3.10 | both `httpx2<3,>=2` |
| Scheduler | `apscheduler` | 3.11.3 (2026-06-28) | py>=3.8 | 4.x alpha only |
| SSE | `fastapi.sse` (native) or `sse-starlette` | — / 3.7.1 (2026-11-22) | py>=3.11 | see 2.9 |
| Logging | `structlog` | 26.1.0 (2026-06-06) | py>=3.10 | JSON via `orjson 3.13.0` |
| Crypto | `cryptography`, `argon2-cffi`, `pyjwt` | 51.0.1, 25.1.0, 2.15.1 | abi3 / cffi wheels | |
| Tests | `pytest`, `pytest-asyncio`, `anyio`, `hypothesis`, `time-machine`, `coverage`, `pytest-cov`, `pytest-xdist` | 9.2.0, 1.5.0, 4.16.0, 6.170.40, 3.6.0, 7.18.0, 7.1.0, 3.8.0 | ok | `freezegun 1.5.5` has had no release since 2025-08 |
| Lint / format | `ruff` | 0.17.6 (2026-11-19) | — | |
| Types | `mypy` (gate) + `pyright` or `ty` (editor) | 2.4.1, 1.1.414, 1.3.0 | — | `ty` reached 1.0.0 only on 2026-12-01 |
| Packaging | `uv` | 0.13.13 on PyPI (local binary 0.11.32) | — | `uv.lock`, PEP 735 dependency groups |

### 1.3 Frontend version matrix (resolved together by pnpm on Node 22.23.5) [V]

| Concern | Choice | Version | Notes |
|---|---|---|---|
| UI runtime | `react`, `react-dom` | 19.3.1 | `@types/react 19.3.3`, `@types/react-dom 19.3.0` |
| Language | `typescript` | 7.0.2 (2026-07-08) | what `create-vite` scaffolds today |
| Bundler / dev server | `vite` + `@vitejs/plugin-react` | 8.4.2 + 6.3.1 | engines `^20.19.0 \|\| >=22.12.0` |
| Routing | `react-router` | 8.5.4 | engines `node >=22.22.0`; peer `react >=19.2.7` |
| Server state | `@tanstack/react-query` | 5.108.7 | |
| Client state | `zustand` | 5.1.0 | |
| Forms | `react-hook-form` + `zod` + `@hookform/resolvers` | 7.93.0 + 4.6.7 + 7.0.13 | resolvers peer `zod ^3.25.0 \|\| ^4.0.0` |
| Styling | `tailwindcss` + `@tailwindcss/vite` | 4.3.5 | |
| Components | shadcn/ui (CLI `shadcn 4.24.1`) on `radix-ui 1.8.4` | — | copy-in components, `class-variance-authority 0.7.1`, `clsx 2.1.1`, `tailwind-merge 3.7.3`, `lucide-react 1.89.0` |
| Tables | `@tanstack/react-table` + `@tanstack/react-virtual` | 9.3.1 + 3.14.34 | |
| Financial charts | `lightweight-charts` | 5.4.0 (2026-12-09) | Apache-2.0, attribution required |
| General charts | `recharts` | 3.11.3 | `echarts 6.1.0` is the heavier alternative |
| Markdown (LLM chat) | `react-markdown` + `remark-gfm` + `rehype-sanitize` | 10.1.0 + 4.0.1 + 6.0.0 | |
| Code/JSON editor | CodeMirror 6 (`codemirror 6.0.2`, `@codemirror/lang-json 6.0.2`) | — | |
| i18n | `i18next` + `react-i18next` | 27.2.11 + 18.0.3 | en + zh-CN |
| API client | `openapi-typescript` + `openapi-fetch` | 7.13.0 + 0.17.0 | generated from FastAPI's OpenAPI document |
| Unit tests | `vitest`, `jsdom`, Testing Library, `msw` | 5.1.2, 31.1.0, `@testing-library/react 16.3.3`, 3.0.10 | |
| E2E | `@playwright/test` | 1.65.2 | |
| Lint | `oxlint` | 1.97.0 | default in the Vite React template |
| Package manager | pnpm | 10.28.0 (local) | |

Section 2 gives the reasons for the backend choices. For the frontend only the versions were checked.

---

## 2. Backend

### 2.1 FastAPI, Starlette, Pydantic, pydantic-settings

- `fastapi 0.166.0` core requirements read from PyPI today: `starlette>=1.6.0`, `anyio>=4.1.0`, `pydantic>=2.9.0`,
  `typing-extensions>=4.8.0`, `typing-inspection>=0.4.2`, `annotated-doc>=0.0.2`, `opentelemetry-api>=1.44.0`.
  Extras: `standard`, `standard-no-fastapi-cloud-cli`, `opentelemetry`, `all`. `requires-python >=3.11`. [V]
- The installed package contains modules that did not exist in 2025-era FastAPI: `fastapi/sse.py`,
  `fastapi/telemetry/`, `fastapi/_body_limit.py`, `fastapi/_form_limits.py`. [V]
- Install plain `fastapi` plus `uvicorn[standard]` and `python-multipart` rather than `fastapi[standard]`
  (which adds the FastAPI CLI and cloud CLI that a containerised service does not need). [I]
- Release cadence is very high (117 stable releases in the last 365 days). Pin exact versions in `uv.lock` and upgrade
  through a scheduled dependency PR, not opportunistically. [V for cadence, I for policy]
- `pydantic 2.14.4` (2.14.0 on 2026-10-08). `pydantic-settings 2.16.4` requires `python-dotenv>=1.2.2`. [V]

Settings skeleton (spec):

```python
# app/core/config.py
from functools import lru_cache
from pathlib import Path
from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="APP_", env_file=".env", env_nested_delimiter="__", extra="ignore")

    env: str = "dev"                                   # dev | test | prod
    database_url: str = "sqlite+aiosqlite:///./data/app.db"
    secret_key: SecretStr                              # session / token signing, required
    encryption_key: SecretStr                          # encrypts per-user LLM API keys at rest, required
    static_dir: Path | None = None                     # built SPA; None in dev (Vite dev server proxies /api)
    cors_origins: list[str] = []                       # only needed when the SPA is served from another origin
    log_level: str = "INFO"
    log_json: bool = True
    scheduler_enabled: bool = True                     # set false on non-leader replicas / in most tests
    backtest_workers: int = 2
    trusted_proxies: str = "127.0.0.1"                 # uvicorn --forwarded-allow-ips

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, v: str) -> str:
        if v.startswith("postgresql://"):
            v = v.replace("postgresql://", "postgresql+asyncpg://", 1)
        if v.startswith("sqlite://"):
            v = v.replace("sqlite://", "sqlite+aiosqlite://", 1)
        return v

@lru_cache
def get_settings() -> Settings:
    return Settings()  # fails fast at startup when a required secret is missing
```

### 2.2 Uvicorn

- `uvicorn 0.56.0`, `uvicorn[standard]` resolves `uvloop 0.24.0` (released 2026-12-08, cp313/cp314/cp315 wheels),
  `httptools 0.9.0`, `websockets 17.4`, `watchfiles 1.3.0`, `python-dotenv`, `pyyaml`. [V]
- **Run one worker process** in the default (SQLite) deployment:
  `uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips <proxy>`.
  The scheduler, the job runner and the SSE event bus are in-process singletons; a second worker would duplicate
  them and split SSE subscribers from publishers (section 2.9). Multi-worker / multi-replica is supported only in
  Postgres mode with leader election and a cross-process bus. [I]
- `gunicorn 27.0.1`, `granian 2.8.10` and `hypercorn 0.18.0` exist and are maintained, but add nothing a
  single-process app needs. [V for versions]

### 2.3 SQLAlchemy 2.1 async, drivers, Alembic

- `sqlalchemy 2.1.10` (first 2.1.0 on 2026-09-24, 25 stable releases in 12 months), wheels for cp311 to cp315. [V]
- File-based `sqlite+aiosqlite` engines use `AsyncAdaptedQueuePool` (observed; documented as the default since
  2.0.38), and aiosqlite runs one background thread per connection. [V][D]
- `asyncpg 0.32.0` (Apache-2.0) is the Postgres default; `psycopg 3.3.10` (LGPL-3.0-only) is a working alternative and
  is what `procrastinate` requires. Pick one; asyncpg is recommended for licence simplicity and speed. [V for versions, I for pick]
- `alembic 1.20.1`. Use the async template (`alembic init -t async migrations`), `render_as_batch=True` (SQLite cannot
  `ALTER` most things in place) and a `MetaData(naming_convention=...)` so batch migrations can name constraints. [D]

Portable column rules (one schema for SQLite and Postgres) [I unless marked]:

| Need | Rule |
|---|---|
| Primary keys | `BigInteger().with_variant(Integer, "sqlite")` with `autoincrement=True`, or application-generated UUID/ULID strings |
| Money / quantities | SQLite has no fixed-point type. Store `Decimal` through a `TypeDecorator` (TEXT on SQLite, `NUMERIC(24, 8)` on Postgres) or as scaled integers. Never `Float`. |
| Timestamps | Always UTC; a `TypeDecorator` that rejects naive datetimes on the way in and re-attaches `UTC` on the way out (SQLite drops tzinfo) |
| JSON | `JSON().with_variant(JSONB, "postgresql")` |
| Enums | `String` + check constraint (native PG enums complicate migrations) |
| Upserts | dialect-specific `insert().on_conflict_do_update()` exists for both `sqlite` and `postgresql` dialects; wrap in one helper |
| Row claiming | `UPDATE ... RETURNING` works on both (SQLite >= 3.35); `SELECT ... FOR UPDATE SKIP LOCKED` is Postgres-only |

### 2.4 SQLite concurrency: pragmas, transactions, the single writer

#### What SQLite gives you

- WAL mode: any number of readers proceed while **one** writer writes; readers see the last committed snapshot.
- Only one write transaction exists at a time for the whole database file, regardless of threads, connections or
  processes. A second writer waits up to `busy_timeout` and then fails with `database is locked`.
- A transaction that started as a reader (`BEGIN` = deferred) and later tries to write fails **immediately** with
  `database is locked` if another connection committed in between (stale snapshot; `busy_timeout` does not help).

#### Experiments run today (SQLAlchemy 2.1.10 + aiosqlite 0.22.1, CPython 3.13.18, SQLite 3.53.1, 4 vCPU) [V]

| Scenario | Driver transaction mode | Result |
|---|---|---|
| Txn A: `SELECT`, wait 0.4 s, `UPDATE`; Txn B commits an `UPDATE` in between | legacy `sqlite3` transaction control (default) | A ok, B ok — because legacy mode does not open a transaction for the `SELECT` (reads are not repeatable) |
| same | real `BEGIN` (deferred) emitted by SQLAlchemy | **A fails: `OperationalError: database is locked`** at the `UPDATE`, without waiting |
| same | `BEGIN IMMEDIATE` | A ok; B ok after waiting 0.33 s for A |
| Writer holds the lock 1.0 s; second writer and a reader start meanwhile | one engine, `BEGIN IMMEDIATE` for every transaction | second writer ok after 0.93 s; **reader also blocked 0.94 s** (it asked for a write lock it did not need) |
| same, `busy_timeout=0` | `BEGIN IMMEDIATE` | both fail instantly with `database is locked` |
| same | **write engine (`BEGIN IMMEDIATE`, `pool_size=1`) + read engine (`BEGIN`, `query_only=ON`)** | second writer ok after 0.91 s (queued in the pool); **reader returns in 5 ms** |
| 8 concurrent tasks x 150 transactions of `SELECT` + `UPDATE` + `COMMIT` | legacy / immediate (pool 5) / immediate (pool 1) | 744 / 726 / 682 transactions per second, zero errors in all three |
| `UPDATE` through the read engine | `PRAGMA query_only=ON` | `OperationalError: attempt to write a readonly database` |
| `connect_args={"autocommit": False}` (the "modern" mode in the 2.1 docs) + PRAGMAs in a `connect` hook | — | **fails**: `Safety level may not be changed inside a transaction` (the driver keeps a transaction open at all times) |

#### Rules that follow

1. Do not rely on the legacy driver mode: SQLAlchemy 2.1's SQLite documentation states it stays the default through
   Python 3.15 and is removed as the default in 3.16, and it gives non-repeatable reads and broken SAVEPOINT
   semantics. [D]
2. Do not use `connect_args={"autocommit": False}` with aiosqlite: per-connection PRAGMAs (`synchronous`,
   `foreign_keys`) can no longer be applied in the connect hook (verified error above; `foreign_keys` is silently
   ignored inside a transaction, which is worse). [V][D]
3. Use the "SQLAlchemy emits BEGIN" recipe from the 2.1 docs (`isolation_level = None` in the `connect` hook plus a
   `begin` event), and split reads from writes with **two engines on the same file**. [V]
4. Never `await` external I/O (LLM call, market-data HTTP, `asyncio.sleep`) inside a write transaction: with a single
   writer connection it stalls every other writer in the process. Do the I/O first, then open the write transaction,
   write, commit. [I]
5. Never keep a session open for the life of an SSE stream: a long-lived read transaction pins the WAL and prevents
   checkpoints. Streaming endpoints read what they need, close the session, then stream from the event bus. [D for the WAL behaviour, I for the rule]
6. Keep the database on a local filesystem (named Docker volume). WAL needs shared memory; network filesystems are
   unsupported. Back up with `VACUUM INTO` or the SQLite online-backup API, not by copying the file. [D]

Engine factory (spec; the SQLite half is exactly what the experiment ran):

```python
# app/core/db.py
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

SQLITE_PRAGMAS: dict[str, str | int] = {
    "journal_mode": "WAL",          # persistent in the file; must run outside a transaction
    "synchronous": "NORMAL",        # durable enough with WAL; cannot be changed inside a transaction
    "foreign_keys": "ON",           # OFF by default, per connection, no-op inside a transaction
    "busy_timeout": 5000,           # milliseconds, per connection
    "temp_store": "MEMORY",
    "cache_size": -65536,           # 64 MiB page cache per connection
    "journal_size_limit": 67108864,
}

def _sqlite_engine(url: str, *, begin: str, read_only: bool, **kw) -> AsyncEngine:
    engine = create_async_engine(url, **kw)

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_conn, _record) -> None:
        dbapi_conn.isolation_level = None            # the driver stops emitting BEGIN itself
        cur = dbapi_conn.cursor()
        for key, value in SQLITE_PRAGMAS.items():
            cur.execute(f"PRAGMA {key}={value}")
        if read_only:
            cur.execute("PRAGMA query_only=ON")
        cur.close()

    @event.listens_for(engine.sync_engine, "begin")
    def _on_begin(conn) -> None:
        conn.exec_driver_sql(f"BEGIN {begin}")       # IMMEDIATE for the writer, DEFERRED for readers

    return engine

def make_engines(url: str) -> tuple[AsyncEngine, AsyncEngine]:
    """Returns (write_engine, read_engine)."""
    if url.startswith("sqlite"):
        write = _sqlite_engine(url, begin="IMMEDIATE", read_only=False, pool_size=1, max_overflow=0, pool_timeout=30)
        read = _sqlite_engine(url, begin="DEFERRED", read_only=True, pool_size=8, max_overflow=0)
        return write, read
    engine = create_async_engine(url, pool_size=10, max_overflow=10, pool_pre_ping=True)
    return engine, engine                            # Postgres: MVCC, one engine serves both roles

# WriteSession = async_sessionmaker(write_engine, expire_on_commit=False)
# ReadSession  = async_sessionmaker(read_engine,  expire_on_commit=False)
```

Why `pool_size=1` for the writer: all in-process writers (HTTP handlers, the scheduler, the job runner) queue on the
SQLAlchemy pool in arrival order instead of racing on SQLite's lock with back-off sleeps; `busy_timeout` then only has to
cover other *processes* (the Alembic CLI, a maintenance shell). Measured cost: about 8 % lower peak throughput than a
free-for-all (682 vs 744 txn/s), which is irrelevant at this scale. [V]

Capacity reading: roughly 700 small read-modify-write transactions per second through the full async stack on a
4-vCPU machine. Order placement, fills, job progress and quote snapshots for hundreds of concurrent users fit; bulk
loads (historical bars) must be batched into few large transactions. Throttle high-frequency writers: job progress at
most once per second per job, quote ticks kept in memory and flushed in batches. [V for the number, I for the sizing]

### 2.5 numpy 2.5, pandas 3.1, polars

- `numpy 2.5.5` requires Python >= 3.12. `pandas 3.1.2` requires `numpy>=2.0.2` (`>=2.3.3` on Python 3.14). [V]
- pandas 3 behaviours observed today on 3.1.2 [V]:
  - String columns infer to the new `str` dtype, not `object` (`pd.Series(["a"]).dtype` is `str`).
  - Copy-on-Write is always on. Reading `pd.options.mode.copy_on_write` emits `Pandas4Warning` ("can no longer be
    disabled"). Chained assignment `df["a"][0] = 99` **does nothing** and raises a `ChainedAssignmentError` warning.
    Always assign through `.loc` / `.iloc` on the owning frame.
  - Default datetime resolution is **microseconds**: `pd.Timestamp("2026-01-01").unit == "us"`,
    `pd.to_datetime([...]).dtype == datetime64[us]`, `pd.date_range(...)` too. Any code doing
    `.astype("int64") // 10**9` to get epoch seconds is now wrong by a factor of 1000. Convert explicitly:
    `idx.as_unit("ns")` or, better, `(idx - pd.Timestamp(0, tz="UTC")) // pd.Timedelta("1s")`.
  - Legacy offset aliases are gone: `freq="M"`, `"H"`, `"T"` raise `ValueError`; use `"ME"`, `"h"`, `"min"`.
- `exchange_calendars 4.13.4` on pandas 3.1.2 [V]: `get_calendar("XNYS").sessions_in_range("2026-12-21", "2026-12-31")`
  returns 21, 22, 23, 24, 28, 29, 30, 31 (25th closed); the 24th closes at 18:00 UTC (13:00 New York);
  `get_calendar("XSHG")` exposes the lunch break (`session_break_start` 03:30 UTC, `session_break_end` 05:00 UTC);
  72 calendars; default bounds are 20 years back to 1 year ahead (2006-12-11 to 2027-12-10 today), so long backtests
  must pass an explicit `start=`.
- polars: `polars 2.2.0` (2.0.0 on 2026-10-06) installs fine, but the ecosystem pieces this project needs
  (`exchange_calendars`, most indicator code, data-provider libraries) speak pandas. Recommendation: **pandas + numpy
  for the quant core**, hot loops in vectorised numpy; revisit polars only for a measured bottleneck in bulk bar
  storage. Do not mix both in the first version. [I]

### 2.6 HTTP client: httpx vs httpx2

Observed facts [V]:

- `httpx2 2.18.1` — homepage `https://github.com/pydantic/httpx2`, first release 2.0.0 on 2026-05-12, 28 stable
  releases since, `requires-python >=3.11`, depends on `httpcore2==2.18.1`, `truststore>=0.10`, `anyio>=4.10`;
  extras `http2`, `socks`, `brotli`, `zstd`, `ws`, `cli`.
- `httpx 0.29.0` (2026-11-26) is the only httpx release in the last 365 days; `httpcore 1.0.9` dates from 2025-04.
- `anthropic 2.19.0` requires `httpx2<3,>=2.0.0`; `openai 3.66.0` requires `httpx2<3,>=2.12.0`. Neither requires `httpx`.
- Passing an `httpx.AsyncClient` to the SDK raises
  `TypeError: Invalid http_client argument; httpx.AsyncClient is from the httpx package, but this SDK uses httpx2. Use httpx2.AsyncClient instead.`
- `httpx2` exposes `ASGITransport` and `MockTransport`. Both SDKs work end to end against
  `httpx2.AsyncClient(transport=httpx2.MockTransport(handler))`, including an OpenAI-style SSE stream.
- `respx 0.23.1` (requires `httpx>=0.25`) does **not** intercept SDK traffic (route never called, SDK raised
  `APIConnectionError`). `pytest-httpx 0.36.2` pins `httpx==0.28.*`, which also held the resolver back from httpx 0.29.

Decision: **`httpx2` is the single HTTP client of the application** (market-data adapters, LLM gateway, tests). Keep
`httpx`, `respx` and `pytest-httpx` out of the dependency set. One shared `httpx2.AsyncClient` per upstream family is
created in the lifespan and injected; tests inject `httpx2.MockTransport`. [I, built on the facts above]

Observation for the LLM track: against the mock transport, `anthropic 2.19.0` constructed with `api_key=` sent the
headers `authorization` and `anthropic-version` and **no `x-api-key`** header. Gateways that only accept `x-api-key`
need checking. [V for the observation; meaning not investigated here]

### 2.7 Background work without Redis

Requirements: periodic system jobs (quote polling, order matching ticks, end-of-day marks), user schedules (run an
agent at 09:35 New York time), long CPU-bound backtests with progress and cancel, long I/O-bound agent runs.

| Option | Latest (date) | Broker | Verdict |
|---|---|---|---|
| asyncio tasks + own `jobs` table | stdlib | none | **Adopt** for user-visible jobs |
| APScheduler 3 | 3.11.3 (2026-06-28) | none (memory store) | **Adopt** for timing only, behind an adapter |
| APScheduler 4 | 4.0.0a6 (2025-04-27) | — | alpha for 20 months, do not use |
| arq | 0.28.0 (2026-04-16) | Redis (`redis<6`) | violates "no mandatory Redis" |
| Celery | 5.7.0 (2026-11-05) | Redis / RabbitMQ | heavyweight, separate worker processes |
| Dramatiq | 2.2.1 (2026-09-02), LGPL | Redis / RabbitMQ | same |
| taskiq | 0.13.0 (2026-09-26) | pluggable (needs a broker for real use) | same |
| procrastinate | 3.12.0 (2026-11-19) | Postgres only (`psycopg`) | good in Postgres mode, unusable on SQLite |
| huey / rq / saq | 3.5.4 / 3.1.0 / 0.26.5 | SQLite or Redis / Redis / Redis or Postgres | huey's SQLite mode is sync-consumer based; not needed |

Design (details in 6.4): APScheduler's `AsyncIOScheduler` with the default in-memory job store runs *system* ticks
registered in code at startup (verified working on 3.13: an interval job fired 3 times in 0.75 s). Do not use its
`SQLAlchemyJobStore`: it needs a second, synchronous engine (another SQLite writer) and pickles callables. User
schedules are rows in our own `schedules` table scanned by one tick. Work that users can see is a row in our own `jobs`
table. Domain code imports a small `Scheduler` protocol, never `apscheduler` directly.

#### CPU-bound backtests: processes, progress, cancellation [V]

Measured on CPython 3.13.18 / Linux:

- Default multiprocessing start method is still `fork` on 3.13; `ProcessPoolExecutor.terminate_workers()` does not
  exist on 3.13. Always pass `mp_context=multiprocessing.get_context("spawn")`: forking a process that runs an event
  loop, threads (aiosqlite) and open SQLite handles is unsafe.
- `anyio.to_process.run_sync(fn, arg, cancellable=True)` inside `anyio.move_on_after(0.5)`: a 5-second busy loop was
  cancelled after 0.56 s (anyio kills the worker). Good for hard cancellation, no progress channel.
- `ProcessPoolExecutor(spawn)` + `Manager().Queue()` for progress + `Manager().Event()` for cooperative cancel:
  progress tuples arrived while running and the task returned `("cancelled", 15)` about 0.3 s after the event was set.
- A dedicated `multiprocessing.Process` per job: `terminate()` gave exit code -15 immediately.

Recommended runner: one **dedicated spawned process per backtest**, bounded by an `asyncio.Semaphore(settings.backtest_workers)`,
with a `Pipe` for `(progress, message)` tuples and results, a cooperative cancel flag checked between bars, and
`terminate()` after a grace period. It is simpler to reason about than a shared pool (no poisoned workers, no leaked
state between users' strategies, hard kill always possible). The child receives plain data (strategy definition,
bars as numpy arrays or a path) and returns plain data; it never opens the application database. [I, built on the measurements]

#### Leader election

- SQLite mode: one process by construction. Still take a DB lease so that two containers accidentally pointed at the
  same volume do not both run schedulers.
- Postgres mode with several replicas: the same lease table works; `pg_try_advisory_lock` on a dedicated connection
  is the idiomatic alternative. [D]

Portable lease (valid on SQLite >= 3.24 and Postgres):

```sql
CREATE TABLE leases (name TEXT PRIMARY KEY, holder TEXT NOT NULL, expires_at TIMESTAMP NOT NULL);

INSERT INTO leases (name, holder, expires_at) VALUES (:name, :me, :now_plus_ttl)
ON CONFLICT (name) DO UPDATE SET holder = excluded.holder, expires_at = excluded.expires_at
WHERE leases.expires_at < :now OR leases.holder = excluded.holder
RETURNING holder;            -- a row comes back only when we hold (or just renewed) the lease
```

TTL 30 s, renew every 10 s, stop all leader-only services when a renewal fails, and make every leader-only side
effect idempotent (unique keys) because a lease is not a fencing token. [I]

### 2.8 Structured logging and rate limiting

- `structlog 26.1.0` with `contextvars` + JSON renderer through `orjson` produced, in the probe:
  `{"order_id":42,"qty":10,"event":"order_filled","request_id":"r-1","level":"info","timestamp":"2026-12-10T14:19:16.875358Z"}`. [V]
  One middleware binds `request_id`, `user_id`, `path`; job runners bind `job_id`. Route uvicorn's loggers through the
  same processor chain (`structlog.stdlib.ProcessorFormatter`). Never log API keys, prompts or full LLM payloads at INFO.
- Rate limiting candidates: `slowapi 0.1.10` (one release in 12 months, `limits>=2.3`), `limits 5.8.0`,
  `pyrate-limiter 4.6.0`, `fastapi-limiter 0.2.0` (Redis), `aiolimiter 1.3.0`. [V]
  Recommendation: a small in-process dependency (`RateLimit(key, capacity, per_seconds)`, token bucket in a dict
  guarded by the event loop) for login, order submission and LLM endpoints; per-user LLM concurrency via
  `asyncio.Semaphore`. A library adds little for a single process, and the Postgres multi-replica mode can add a
  shared store later behind the same dependency. Outbound provider throttling (market data hosts) is a separate
  per-host limiter in the adapter layer. [I]

### 2.9 Real-time: SSE vs WebSocket

All three live flows are server-to-client: quotes, order/portfolio/job updates, LLM tokens. Client-to-server
messages are ordinary REST calls. That makes **SSE the default transport**.

| | SSE | WebSocket |
|---|---|---|
| Direction | server to client | bidirectional |
| Protocol | plain HTTP response (`text/event-stream`), works on HTTP/1.1 and HTTP/2 | `Upgrade` handshake, separate framing |
| Reconnect | built into `EventSource`, with `Last-Event-ID` | hand-written |
| Auth | cookies automatically; headers only with a `fetch`-based reader | cookies or a token in the first message |
| Proxies | needs response buffering off; otherwise transparent | needs explicit upgrade support and long timeouts |
| Limits | HTTP/1.1: 6 connections per browser per origin, so multiplex topics | none comparable |
| Backpressure | TCP + server-side bounded queue | same |

Design consequences [I]:

1. **One multiplexed `EventSource` per tab**: `GET /api/v1/stream?topics=orders,portfolio,jobs,quotes:AAPL,quotes:MSFT`.
   Changing the quote subscription re-opens the stream (or use a `POST /stream/subscriptions` side channel).
2. **LLM chat** is a `POST` that itself returns `text/event-stream`; the browser reads it with `fetch` and a
   stream parser (EventSource cannot POST).
3. SSE carries deltas and invalidation hints; REST stays the source of truth. On every (re)connect the client
   refetches the affected queries, so no durable replay log is needed. A short per-topic ring buffer honours
   `Last-Event-ID` for brief disconnects.
4. Heartbeat comment (`: ping`) every 15 s, below every common proxy idle timeout.
5. Response headers on every stream: `Cache-Control: no-cache`, `X-Accel-Buffering: no`.

Server library: FastAPI now ships `fastapi/sse.py`; `sse-starlette 3.7.1` (requires `starlette>=0.49.1`, 27 releases in
12 months) is the established alternative. No API check of the native module was recorded.

### 2.10 REST, OpenAPI and the TypeScript client

- Version the API under `/api/v1`. Every route declares `response_model` and an explicit `operation_id`
  (`generate_unique_id_function=lambda route: route.name`) so generated client names are stable. [D]
- Errors use one envelope (`{"error": {"code": "...", "message": "...", "details": ...}}`) registered for
  `HTTPException`, `RequestValidationError` and domain errors, and declared in `responses=` so it is in the schema. [I]
- Money and quantities cross the wire as **strings** (Pydantic `Decimal` serialises to a JSON string); timestamps as
  RFC 3339 UTC. [D]
- The OpenAPI document is exported by a script (`python -m app.tools.export_openapi > frontend/openapi.json`),
  committed, and CI fails when it drifts. `openapi-typescript 7.13.0` turns it into `src/api/schema.d.ts`;
  `openapi-fetch 0.17.0` is the typed runtime (tiny, `fetch`-based). [V for versions]

### 2.11 Testing

- `pytest 9.2.0`; async tests through **anyio's pytest plugin** (bundled with `anyio 4.16.0`, already a FastAPI
  dependency) or `pytest-asyncio 1.5.0` (2.0.0a1 is in pre-release). Pick one; do not mix markers. [V for versions]
- API tests: `httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test")`; the lifespan is
  entered explicitly in a fixture. `asgi-lifespan 2.1.0` has had no release since 2023-03. [V for versions]
- Outbound HTTP: `httpx2.MockTransport` (verified with both LLM SDKs, including streaming).
- Time: `time-machine 3.6.0` (active) rather than `freezegun 1.5.5` (no release since 2025-08); domain code takes an
  injected `Clock` so most tests need neither. [V for versions]
- Property tests: `hypothesis 6.170.40` for the matching engine, fee/lot rounding, portfolio accounting invariants.
- Coverage: `coverage 7.18.0` + `pytest-cov 7.1.0`; parallel runs with `pytest-xdist 3.8.0`.
- Contract fuzzing (optional): `schemathesis 4.35.3`.

### 2.12 Lint, format, types

- `ruff 0.17.6` for linting and formatting (replaces black, isort, flake8, pyupgrade). [V]
- Type checking: `mypy 2.4.1` (2.0.0 on 2026-05-06) as the CI gate with the pydantic and SQLAlchemy 2 typing it has
  supported longest; `pyright 1.1.414` or `ty 1.3.0` for editor speed. `ty` became 1.0.0 on 2026-12-01 — promising
  but nine days old as a stable product; revisit as the gate in a few months. `pyrefly 1.5.3` also exists. [V for versions, I for the pick]
- `pandas-stubs 3.1.2.261202` matches pandas 3.1. [V]

### 2.13 Packaging with uv

- `pyproject.toml` with `[project]` dependencies, PEP 735 `[dependency-groups] dev = [...]`, `uv.lock` committed,
  `requires-python = ">=3.13"`. `uv lock` resolved the whole backend set (93 packages) in 0.6 s and `uv sync`
  installed it in 2 s from a warm cache. [V]
- Local `uv 0.11.32` prints: "The `UV_NATIVE_TLS` environment variable is deprecated ... Use `UV_SYSTEM_CERTS`
  instead" — relevant for corporate-proxy build environments. [V]

---

## 6. Validation log

### 6.1 Backend throwaway project [V]

`pyproject.toml` with `requires-python = ">=3.13"` and the dependencies named in the task plus `polars`,
`psycopg[binary,pool]`, `sse-starlette`, `structlog`, `apscheduler`, `pyjwt`, `orjson`, `python-multipart`, and a `dev`
group (`pytest`, `pytest-asyncio`, `anyio`, `respx`, `pytest-httpx`, `hypothesis`, `time-machine`, `freezegun`, `coverage`,
`pytest-cov`, `pytest-xdist`, `asgi-lifespan`, `ruff`, `mypy`, `pyright`, `ty`).

- `uv lock --python 3.13`: "Resolved 93 packages in 585ms". `uv sync`: 2.1 s. No build from source was needed.
- Every import succeeded; async SQLite round trip returned `[(1, 'alice', 100), (2, 'bob', 50)]` with
  `journal_mode=wal`, `synchronous=1`, `foreign_keys=1`, `busy_timeout=5000`.

Problems met and fixes:

| # | Problem | Fix |
|---|---|---|
| 1 | Resolver chose `httpx 0.28.1` although 0.29.0 exists | `pytest-httpx 0.36.2` pins `httpx==0.28.*`. Irrelevant once the project standardises on `httpx2`; drop `pytest-httpx`/`respx`. |
| 2 | `anthropic`/`openai` reject `httpx.AsyncClient` (`TypeError ... this SDK uses httpx2`) | Build clients with `httpx2.AsyncClient`. |
| 3 | `respx` mock route never hit by SDK calls | Inject `httpx2.MockTransport` instead. |
| 4 | `connect_args={"autocommit": False}` + PRAGMA hook: `Safety level may not be changed inside a transaction` | `isolation_level=None` + `begin` event recipe (2.4). |
| 5 | One engine with blanket `BEGIN IMMEDIATE`: readers block behind the writer; with `busy_timeout=0` they fail with `database is locked` | Separate read engine with deferred `BEGIN` and `query_only=ON`. |
| 6 | `pd.options.mode.copy_on_write` access warns (`Pandas4Warning`); legacy freq aliases raise | Remove CoW toggles; use `ME`/`h`/`min`. |
