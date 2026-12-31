# Operations

## 1. Deployment shapes

| Shape | When | Notes |
|---|---|---|
| **Single container, SQLite** (default) | personal use, classrooms, small teams | one process serves the API, the web client, the scheduler and the job runner; data in one volume |
| Single container, PostgreSQL | the data must not live on the machine of the application, or a PostgreSQL server is already run and backed up | `SQ_DATABASE_URL=postgresql://…`; still one application process with one connection that writes, so it is not faster. See *PostgreSQL* below |
| Several replicas | not supported in v1 | the event bus, rate limits and quote cache are in-process; the scheduler lease only prevents double scheduling |

The process must run with **one worker**. CPU-bound work (backtests, optimizations) runs in spawned worker
processes managed by the job runner, so the event loop stays responsive.

```bash
cp .env.example .env            # set SQ_SECRET_KEY (make secret-key), SQ_PUBLIC_URL, SQ_REGISTRATION_MODE, SQ_ADMIN_*
docker compose up -d            # builds the image, serves 127.0.0.1:8000 for the reverse proxy
```

The image (`Dockerfile`) builds the web client with pnpm from its lockfile, installs the backend with uv from
its lockfile without the development group, and runs one uvicorn process as an unprivileged user with the
data directory as the volume `/data` and a health check on `/api/v1/health`. It starts in production mode.
`docker-compose.yml` runs it without Linux capabilities, on a read-only root file system (only `/data` and a small
`/tmp` in memory are writable) and with a limit on the number of processes. It sets no memory limit, because the need depends
on the number of worker processes: add `mem_limit` when other services share the machine.

Put a TLS-terminating reverse proxy in front, set `SQ_PUBLIC_URL` to the public origin (this enables `Secure`
cookies and strict `Origin` checks) and list the proxy in `SQ_TRUSTED_PROXIES`. Response buffering must be off
for `/api/v1/stream` and the streaming POST endpoints. For a trial on one machine over plain HTTP, set
`SQ_ENV=dev` and `SQ_REGISTRATION_MODE=open` in `.env`: nothing is refused then, cookies are not marked `Secure`, and the
first user who registers becomes the administrator.

### PostgreSQL

SQLite is the default and enough for what one process serves. On PostgreSQL the application behaves the same: write
transactions follow each other on one connection, and a unit of work that reads sees one state of the data
(`01-data-model.md` §10).

1. Create an empty database with the encoding UTF8 and a role that owns it. The server creates and migrates the tables itself.
2. Set `SQ_DATABASE_URL=postgresql://user:password@host/database`. When the connection leaves the machine, add
   `?sslmode=verify-full&sslrootcert=/path/ca.pem`, or at least `?sslmode=require`. Use the address of the server itself and not
   that of a connection pooler such as PgBouncer: the lock below and prepared statements belong to one connection. The image
   contains the driver, a checkout gets it with `uv sync --extra postgres`. In the password write `@`, `%`, `/` and `#` as
   `%40`, `%25`, `%2F` and `%23`.
3. Keep the data directory: it holds the generated key when `SQ_SECRET_KEY` is not set.
4. Back up with `pg_dump` or the tools of the provider, and the secret key separately. `scripts/backup.py` is for SQLite.

In production the connection that writes holds a lock in the database, and a second server refuses to start. When an update
replaces the container, the new one waits ten seconds for the old one to end; after that it stops with a message, and the restart
policy of the container starts it again. When that connection is lost, the next one takes the lock again before anything is written.
If another server has taken it meanwhile, the first one writes nothing any more and its health check fails.

**When the database is away.** A restart or a failover of the database needs no restart of the application:

* A request waits up to 30 seconds, counted from the beginning of the absence, and is then answered with 503
  `database_unavailable`. Once the database has been away for longer, the answer comes at once. Nobody is signed out.
* A transaction that was under way is lost as a whole, and its request is answered with 503. When the connection breaks during the
  commit, the change may have been stored all the same: an order with a client order id can be sent again without being placed twice.
* A statement may take 60 seconds, and a request waits 60 seconds for a free connection; both then end in the same 503. Migrations have no limit.
* Worlds that are playing stand still and play on. Bots and agents decide later on the bars of the time in between. A backtest,
  an optimization or a trial that needed the database starts again from the beginning, once; an agent run that was under way
  is recorded as failed. An approved proposal is closed when the database is back, by the orders that its account then has.
  A tool of the AI whose write got no answer says that nobody knows whether it was carried out, so that the model looks first.
  The answer of a model that arrives meanwhile is kept until it can be stored with the tokens it has used; the chat waits for that.
* The health check answers within three seconds and fails while the database does not answer. Nothing is gained by restarting the application then.

At the start the server waits 30 seconds for the database. It stops with a message when the password is wrong, the encoding is not
UTF8, the role may not create tables, the database holds tables of another application, or it was migrated by a newer version. Messages
and logs name the host, the database and the role, never the password.

 There is no tool that moves the data of an
SQLite installation to PostgreSQL.

### First administrator

In production registering never grants the administrator role, so set `SQ_ADMIN_USERNAME` and
`SQ_ADMIN_PASSWORD` for the first start. This is not checked at start-up: with `invite` or `closed` registration
and no administrator the server runs, but nobody can sign in or issue an invitation. Setting both and
restarting repairs that.

### Production start-up checks

With `SQ_ENV=production` (alias of `prod`) the server refuses to start, naming every problem, when

| Rule | Why |
|---|---|
| `SQ_SECRET_KEY` is missing or blank | the key for stored LLM keys must be chosen and backed up by the operator, not generated next to the database |
| `SQ_PUBLIC_URL` is not an `https://` origin | `Secure` cookies, HSTS and the `Origin` check derive from it |
| `SQ_COOKIE_SECURE=false` | the session cookie would travel over plain HTTP |
| `SQ_REGISTRATION_MODE` is not set | open registration must be a decision, not a default |
| `WEB_CONCURRENCY` is above 1 | one process only (see above) |
| another server process holds `<data dir>/server.lock` | catches `--workers N`, a second container on the volume and a restore under a running server |
| another server process works on the PostgreSQL database | the same for a second container with a data directory of its own |

In every mode a `SQ_SECRET_KEY` or `secret.key` that does not hold a key stops the start as well. The checks run before the database is opened, the last one before it is migrated. The lock of the data directory is an advisory
file lock held for the life of the process, so it disappears with it.

## 2. Configuration

All settings are environment variables with the prefix `SQ_` (or lines in a `.env` file: in the repository root
for docker compose, in `backend/` for a server started there). The complete list with
defaults lives in `backend/app/core/config.py`, and `.env.example` documents every one of them (it is
generated by `backend/scripts/env_example.py`; a test fails when it is out of date). The ones operators
usually touch:

| Variable | Default | Purpose |
|---|---|---|
| `SQ_DATA_DIR` | `./data` | database file, generated secret key; a new directory and the files in it are readable by the server's user only |
| `SQ_DATABASE_URL` | SQLite in the data directory | `postgresql://user:password@host/database` (§1) |
| `SQ_ENV` | `dev` | `dev`, `production`, `test`; production enables the start-up checks |
| `SQ_SECRET_KEY` | generated on first start (required in production) | Fernet key(s) for stored LLM keys; comma-separated while the key is changed (below), the first one encrypts |
| `SQ_PUBLIC_URL` | empty | public origin of the deployment |
| `SQ_REGISTRATION_MODE` | `open` (must be set in production) | `open`, `invite`, `closed` |
| `SQ_ADMIN_USERNAME`, `SQ_ADMIN_PASSWORD` | empty | bootstrap administrator; set both for the first production start. A common password stops the start |
| `SQ_PASSWORD_MIN_LENGTH` | `10` | 15 is recommended for a server that is open to everybody |
| `SQ_RETENTION_AUDIT_DAYS`, `SQ_RETENTION_NOTIFICATIONS_DAYS`, `SQ_RETENTION_NEWS_DAYS` | `365`, `180`, `90` | when audit entries, read notifications and stored headlines are deleted; 0 keeps them |
| `SQ_MARKET_DATA_MODE` | `auto` | `auto`, `live`, `hybrid` (for demonstrations), `synthetic`; accounts of the other kind of prices stand still after a change ([02](02-market-data.md) section 3) |
| `SQ_MARKET_PROVIDERS_DISABLED` | empty | for example `nasdaq,coinbase` |
| `SQ_OUTBOUND_PROXY`, `SQ_CA_BUNDLE` | empty | egress proxy and extra trust anchors |
| `SQ_DEMO_LLM_ENABLED` | `true` | built-in demo model for users without a provider |
| `SQ_SYSTEM_LLM_PROTOCOL` / `_BASE_URL` / `_API_KEY` / `_MODEL` | empty | optional shared provider for all users |
| `SQ_LLM_DEFAULT_DAILY_TOKEN_LIMIT` | `300000` | per-user allowance on shared providers; 0 = no limit. A single user can have another one, there 0 = no use at all |
| `SQ_LLM_ALLOWED_PRIVATE_HOSTS` | empty | `host:port` pairs users may reach although private (local model servers) |
| `SQ_DOCS_ENABLED` | outside production only | interactive API page under `/api/v1/docs`; its viewer is loaded from a public CDN and runs on the application's origin |
| `SQ_SCHEDULER_ENABLED` | `true` | background ticks (live simulator, bots, agents, data refresh) |
| `SQ_WORKER_PROCESSES` | CPUs − 1 | concurrent CPU jobs |
| `SQ_WALK_FORWARD_MAX_RUNS` | `5000` | most backtests (windows × parameter sets) of one walk-forward analysis |

Administrators change the registration mode, the demo model, the starting cash and the limits per user, except those
of competitions and agent trials, while the server runs (Admin → Registration and limits). Such a value is stored in
`app_settings` and wins over the variable, also after a restart with another configuration:
`app.identity.runtime_settings` lays it over the settings. Choosing the value of the configuration removes it. The
server writes one line into its log at the start,
`settings changed by an administrator win over the configuration: …`, with the names and values.

## 3. Data, migrations, backups

* Schema migrations are Alembic revisions applied automatically at start-up; downgrade is not supported.
* SQLite runs in WAL mode with one writer connection and a separate read pool. Keep the data directory on a
  local filesystem (not a network share).
* Backups: for SQLite use `VACUUM INTO` or the online backup API while the service runs — never copy the live
  file; for PostgreSQL use `pg_dump`. Back up the secret key separately: without it stored LLM keys cannot
  be decrypted (everything else remains usable and users re-enter their keys).
* Market data is a cache: deleting bars only costs a re-download.

Backup and restore of a SQLite deployment (`backend/scripts/backup.py`, also in the image):

```bash
# while the server runs: online backup API, integrity check, one directory per backup
docker compose exec app python scripts/backup.py create /data/backups     # or: make backup BACKUP_DIR=…
docker compose cp app:/data/backups ./backups                             # move it off the volume

# restore: stop the server, move the old database files away, then restore into the data directory
docker compose down
docker compose run --rm --no-deps app sh -c 'mkdir /data/old && mv /data/slothquant.db* /data/old/'
docker compose run --rm --no-deps app python scripts/backup.py restore /data/backups/slothquant-<stamp>
docker compose up -d                                                      # migrations run at start-up
```

A backup directory (mode 0700) holds `slothquant.db` (a self-contained file, no WAL) and `secret.key` when the key was
generated into the data directory. Both files, and the restored ones, are created with mode 0600, and the directories above them, where they are missing, with 0700. With `SQ_SECRET_KEY` set there is no key file: keep that value with the
deployment configuration. `restore` never overwrites: it refuses when the target already has a database, when
a different key file is present or when a production server holds the data directory.

### Forgotten passwords

Administrators reset the password of another user under Admin → Users. When nobody can sign in as an administrator
any more, the operator does the same on the server (`backend/scripts/reset_password.py`, also in the image):

```bash
docker compose exec app python scripts/reset_password.py <username>       # or: make reset-password USERNAME=…
```

The script needs the server's settings (`SQ_DATA_DIR` or `SQ_DATABASE_URL`) and a database of the same version. It
prints the temporary password to standard output and everything else to standard error, exits with status 1 for an
unknown user and writes an audit entry marked `command_line`. The server may keep running: it holds no copy of users
or sessions, so the old password, the sessions and the API tokens stop working with the next request; an event stream that
is already open ends within about a minute, when the server checks its session again.

### Changing the master key

Put the new key in front of the old one, restart, run the script, remove the old key, restart (steps in the
[guide](../guide/operations.md#change-the-master-key)). `backend/scripts/reencrypt_secrets.py`, also in the image and as
`make reencrypt-secrets`, encrypts every stored secret with the first key of `SQ_SECRET_KEY`. Each is a transaction of its own, so the
server may run and an interrupted run can be repeated. It prints counts only and exits with status 1 when a secret can be opened with
none of the keys; that one stays as it is.

## 4. Background work

| Loop | Cadence | Work |
|---|---|---|
| Live simulator tick | `SQ_LIVE_TICK_SECONDS` (15 s) | refresh quotes of symbols with working orders or positions, match orders, publish updates |
| Session maintenance | at session open and close | dividends on ex-dates, expiry of day orders, financing accrual, margin checks, equity snapshots |
| Replay worlds | on demand / while playing | step the virtual clock, run bots and agents bound to the world |
| Bots | after each completed session of the exchange; for symbols that trade round the clock once a day after 00:00 UTC. Missing bars are asked for again every five minutes, for up to six hours | evaluate deployed strategies |
| Agents | per agent schedule | run model-driven agents within their budgets |
| Market data | continuous, paced | quote polling, incremental bar refresh, corporate-action checks; while the sources are silent, or `auto` serves generated prices: asking them again after 30 seconds and then with growing pauses of up to 30 minutes |
| Housekeeping | sessions every 6 hours, proposals every 30 s, retention at the start and once a day | removal of expired sessions and of browsers unused for a year, expiry of trade proposals, deletion of old audit entries, read notifications, headlines and valuations within the day (`sim/standings.py`) in batches of 500 |
| Outcomes of analyses | at the start and every 15 minutes; a replay world after each step | record what the price did 5, 21 and 63 sessions after every analysis (`06-ai-features.md` §5) |
| Job runner | continuous | backtests and optimizations in worker processes, analyses and agent trials as async tasks |

Jobs that were running when the process stopped are marked failed (or re-queued where safe) at the next start.

When an administrator disables a user, or a user deletes their account, their work in progress ends at once
(`AppContext.end_user_work`): event streams are closed, jobs, agent runs, copilot turns and strategy builds are
cancelled and stored as such, and a bot that is just deciding places no order. A request that was still under way
starts no job and no model call any more (`account_disabled`). Orders that were already working stay in the book. Bots
and agents keep their settings and go on when the user is enabled again.

## 5. Observability

* Logs to stdout, optionally JSON (`SQ_LOG_JSON`), with request ids and redaction of key-like values. A record is one line:
  control characters in it are escaped, and a traceback follows on indented lines, so text from outside cannot forge a record.
* `GET /api/v1/health` checks the database and answers 503 `database_unavailable` when it does not reply within three seconds. It answers as soon as the database is migrated, a few seconds after the
  start: the server does not wait for its market data sources, and `market_data` is `connecting` until they have answered
  (at most eight seconds; [02](02-market-data.md) section 3). `sources_answering` is `false` while no source has prices; the server is healthy then, too, and must not be restarted for it. The health check of the container is content with that; the admin pages show market-data source health (per-source circuit
  state, last success and last error), job queue state and the model usage, in total and for shared providers per user; a user sees their own usage under Settings → Model providers.
* The usage ledger records every model request (tokens, duration, status) without prompt or completion text.

## 6. Capacity notes

* SQLite handles several hundred small write transactions per second through the async stack; write-heavy
  paths are batched (bars, quote snapshots) and throttled (job progress).
* Upstream data load scales with distinct symbols, not with users: 20 hot symbols cost about four requests per
  minute per source at the default cadence; the number of hot symbols is capped.
* A 20-year daily backtest of ten symbols takes on the order of seconds on one core; optimizations parallelize
  across worker processes.

### A class with open pages

The pages of a replay world ask again after every session, and all of them at the same moment, so a class costs most when
the clock of its competition moves. Three things keep that cost small: an event refetches only what it changes and what is on
screen, and less often on a slow server ([08](08-frontend.md)); all accounts of a page are read and valued with a constant
number of statements; and a SQLite statement takes one trip to the worker thread ([01](01-data-model.md)).

Measured in December 2026 with thirty members in one competition on a generated market, fifteen with the page of the
competition open and fifteen with the trading page, everybody with positions, one server process with SQLite on a virtual
machine with 4 cores (the server uses one of them; the simulated pages ran on the same machine). All values are medians:

| | Without these measures | With them | With them, all cores busy with other programs |
|---|---|---|---|
| a step of one session, seen by the organizer | 4.0 s | 0.3 s | 0.5 s |
| until the pages show the new standings | 4.4 s | 1.2 s | 1.6 s |
| sessions played in 40 s at one session per second | 8 to 11 | 39 to 40 | 29 to 36 |
| an order while the clock plays | 1.6 to 2.2 s | 0.1 to 0.2 s | 0.4 to 0.6 s |

* A step alone, with no page open, takes about a quarter of a second of processor time for thirty accounts. That bounds the
  speed at which a full class can play.
* **Sixty members with sixty open pages** still play 33 sessions in 40 s. A step takes 0.5 s, the pages show the new
  standings after 1.6 s, and an order while the clock plays takes 0.4 s; the server then uses one core completely.
* **A page left open for a lesson** does not grow: in 45 minutes at one session in four seconds, a page asked 31 to 46
  times a minute from beginning to end, its memory stayed below 9 MB, and the server went from 224 to 235 MB.
* **The live world** costs less: thirty open trading pages and an order every five seconds take 6 % of one core, and an
  account is answered in 14 ms.
* **Thirty sign-ins within three seconds**, with the password hash of production (0.27 s of processor time each), are all
  through seven seconds after the first. Whoever is in already waits 0.2 s for the list of accounts meanwhile, one time in
  ten 1.3 s.
* The number of statements behind each request of an open page is fixed by
  `tests/integration/api_sim/test_api_sim_page_load.py`, which fails when it grows. Seconds are not tested: they depend on
  the machine.

## 7. Development

`make help` lists the common tasks (`install`, `dev`, `test`, `lint`, `build`, `e2e`, `generate`,
`audit`, `secret-key`, `backup`, `reset-password`, `reencrypt-secrets`, `docker-build`, `docker-up`, …); the underlying commands:

```bash
cd backend && uv sync && uv run pytest -q            # backend tests (offline)
TEST_POSTGRES_URL=postgresql+asyncpg://postgres@127.0.0.1:5432/postgres \
  uv run --extra postgres pytest -q                  # the same on a scratch PostgreSQL server, one database per test
SQ_LIVE_TESTS=1 uv run pytest tests/live -q          # opt-in: paced probes of the public data sources
uv run uvicorn app.main:app --reload                 # API on :8000
cd frontend && pnpm install && pnpm dev              # web client on :5173, proxying /api
```

Quality gates in CI: `ruff format --check`, `ruff check`, `mypy --strict`, `pytest` on both databases, the web client's type
check, lint, unit tests and build, the OpenAPI and `.env.example` drift checks, a look at the public
vulnerability databases (`make audit`, also weekly) and a start of the built image in production mode. The end-to-end suite against synthetic data and the demo model (`make e2e`) needs a
Chromium installation and is run before a release, not in the workflow. The workflow definition is `ci/github-actions.yml`; copy it to `.github/workflows/ci.yml` to
activate it.
