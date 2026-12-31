# Data Model

> The column-level reference generated from the code is `01a-schema-reference.md`; where it differs from
> the tables in this document, the generated reference is authoritative.

One relational schema, defined once in `backend/app/db/models/` and migrated with Alembic. The database
is SQLite by default and PostgreSQL on request (`10-operations.md` §1); the test suite runs on both.

## 1. Conventions

| Topic | Rule |
|---|---|
| Table names | plural `snake_case` |
| Primary keys | integer autoincrement `id` (`BigInteger`, `Integer` variant on SQLite) unless a natural composite key is stated |
| Enumerations | stored as short strings; the allowed values live in `StrEnum` classes in the domain packages and are validated at the application boundary |
| Time | `UTCDateTime`: always timezone-aware UTC in Python; naive UTC in SQLite, `timestamptz` in Postgres. *World time* (the simulator clock) and *wall time* are separate columns where both matter |
| Exact numbers | `DecimalText`: a `decimal.Decimal` stored as its canonical plain string (no exponent). Used for cash, quantities, prices of orders/fills and cost basis. Never used in SQL arithmetic or ordering |
| Analytics numbers | `Float` (market data bars, quotes, equity snapshots, metrics) |
| Structured blobs | `JSON` (on PostgreSQL too: `JSONB` would not keep the order of the keys); every JSON column has a Pydantic model that validates it on write |
| Secrets | only ciphertext (`*_enc`) or hashes (`*_hash`) are stored; plaintext secrets never touch the database |
| Ownership | every user-owned root resource has `user_id` (indexed, `ON DELETE CASCADE`); child rows are reached through their parent |
| Soft state | no soft-delete columns except `archived` flags where the UI needs them; deleting a user cascades |

### Decimal quantization

| Quantity | Quantum | Rounding |
|---|---|---|
| money (cash, notional, commission, fees, P&L, cost basis) | `0.01` | half-even |
| price | as quoted, at most 8 decimal places | half-even |
| quantity — equities/ETFs | `1` (whole shares) or `0.000001` when the account allows fractional trading | truncation toward zero (never round a quantity up) |
| quantity — crypto | `0.00000001` | truncation toward zero |

## 2. Identity

| Table | Columns (PK first) | Notes |
|---|---|---|
| `users` | `id`, `username` (unique, lowercase, 3–32 chars `[a-z0-9_.-]`), `email` (nullable, unique), `display_name`, `password_hash`, `must_change_password`, `temporary_password_expires_at`, `role` (`admin`\|`user`), `status` (`active`\|`disabled`), `locale`, `settings` JSON, `llm_daily_token_limit` (quota on system providers; null = the default, 0 = no use), `failed_logins`, `lock_rounds`, `locked_until`, `failed_since_login`, `last_login_at`, `created_at`, `updated_at` | the counters are those of unknown browsers; the bootstrap env user becomes `admin`; outside production the first registered user does too |
| `auth_sessions` | `id`, `user_id`, `token_hash` (unique SHA-256 of the cookie value), `csrf_token`, `created_at`, `expires_at`, `absolute_expires_at`, `last_seen_at`, `ip`, `user_agent`, `browser_id`, `revoked_at` | opaque server-side sessions |
| `known_browsers` | `id`, `user_id`, `token_hash` (unique with `user_id`), `failed_logins`, `lock_rounds`, `locked_until`, `last_used_at`, `created_at` | browsers the user signed in with; each has its own lock |
| `api_tokens` | `id`, `user_id`, `name`, `prefix`, `token_hash` (unique), `scopes` JSON, `created_at`, `last_used_at`, `expires_at`, `revoked_at` | bearer tokens for programmatic access; shown once |
| `invites` | `id`, `code_hash` (unique), `note`, `created_by`, `max_uses`, `uses`, `expires_at`, `revoked_at`, `created_at` | used when registration mode is `invite`; good for `max_uses` accounts, `uses` counts those made with it, also ones deleted since |
| `invite_uses` | `id`, `invite_id`, `user_id` (unique), `created_at` | the account made with an invitation; goes with either |
| `audit_log` | `id`, `ts`, `user_id` (nullable), `action`, `target_type`, `target_id`, `ip`, `meta` JSON | security-relevant events; deleted after `SQ_RETENTION_AUDIT_DAYS` |
| `notifications` | `id`, `user_id`, `kind`, `title`, `body`, `ref_type`, `ref_id`, `read_at`, `created_at` | in-app notifications |
| `app_settings` | `key`, `value` JSON, `updated_at`, `updated_by` | admin-editable runtime settings (registration mode, defaults, quotas) that differ from the configuration |

## 3. LLM

| Table | Columns | Notes |
|---|---|---|
| `llm_providers` | `id`, `user_id` (nullable — `NULL` means system-wide, admin-managed), `name`, `protocol` (`openai`\|`anthropic`\|`demo`), `base_url` (nullable = protocol default), `api_key_enc`, `api_key_hint` (last 4), `default_model`, `training_until` (month, entered by the owner), `models` JSON (cached discovery), `params` JSON (max output tokens, effort, temperature, timeout, refusal fallback, extra options), `capabilities` JSON (`user`: the overrides; `models`: what was found out, by model), `enabled`, `is_default`, `shared` (system providers only: usable by every user under quota), `last_test_at`, `last_test_ok`, `last_error`, `created_at`, `updated_at` | unique (`user_id`, `name`) |
| `llm_usage` | `id`, `ts`, `user_id`, `provider_id` (nullable, `SET NULL`), `protocol`, `model`, `feature` (`chat`\|`analysis`\|`strategy`\|`agent`\|`test`), `ref_type`, `ref_id`, `shared` (the request used a shared provider), `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `duration_ms`, `status` (`ok`\|`error`\|`refusal`\|`canceled`), `error_code` | one row per model request; the basis of quotas and the usage page |

## 4. Market data

| Table | Columns | Notes |
|---|---|---|
| `instruments` | `id`, `symbol` (unique canonical symbol, e.g. `AAPL`, `BRK.B`, `^SPX`, `BTC-USD`, `SYN-ALFA`), `name`, `exchange`, `asset_class` (`equity`\|`etf`\|`index`\|`crypto`\|`synthetic`), `currency`, `timezone` (IANA), `calendar` (`XNYS`\|`24x7`\|…), `tradable`, `shortable`, `fractionable`, `provider_symbols` JSON, `meta` JSON, `created_at`, `updated_at` | indexes are viewable but not tradable |
| `bar_series` | PK (`instrument_id`, `timeframe`); `source`, `coverage_start`, `coverage_end`, `refreshed_at`, `actions_checked_at` | coverage bookkeeping for the bar cache |
| `bars` | PK (`instrument_id`, `timeframe`, `ts`); `open`, `high`, `low`, `close`, `volume` | canonical basis is **split-adjusted, not dividend-adjusted**; daily bars are keyed by session date at 00:00 UTC, intraday bars by bar start |
| `corporate_actions` | `id`, `instrument_id`, `ex_date`, `kind` (`split`\|`dividend`), `value` (split ratio new/old, or cash per share on the split-adjusted basis), `source`; unique (`instrument_id`, `ex_date`, `kind`) | drive dividend credits, live position split adjustment and total-return series |
| `quote_snapshots` | PK `instrument_id`; `ts`, `price`, `bid`, `ask`, `open`, `high`, `low`, `prev_close`, `volume`, `market_state`, `source`, `fetched_at` | last known quote (also cached in memory) |
| `news_items` | `id`, `uid` (unique hash), `instrument_id` (nullable), `symbol`, `published_at`, `title`, `url`, `source`, `summary`, `fetched_at` | external text: always treated as untrusted |
| `fundamentals` | PK (`instrument_id`, `kind`); `payload` JSON, `as_of`, `source`, `fetched_at` | cached provider payloads normalized to our schema |
| `provider_state` | PK `provider`; `ok_count`, `error_count`, `last_ok_at`, `last_error_at`, `last_error`, `cooldown_until` | health and throttling state shown to admins |
| `watchlists` | `id`, `user_id`, `name`, `position`, `created_at`; unique (`user_id`, `name`) | |
| `watchlist_items` | PK (`watchlist_id`, `instrument_id`); `position`, `added_at` | |

## 5. Simulator

The world of a replay competition has no owner (`owner_user_id` is `NULL`): it belongs to the competition and is deleted
with it. Its accounts carry `competition_id`. The rules are in `03-simulator.md` §8.

| Table | Columns | Notes |
|---|---|---|
| `worlds` | `id`, `kind` (`live`\|`replay`), `name`, `owner_user_id` (nullable), `data_mode` (`market`\|`synthetic`), `calendar`, `timeframe` (replay step, `1d`), `start_ts`, `end_ts`, `cursor_ts` (replay: key of the last completed bar; `NULL` for live), `status` (`running`\|`paused`\|`finished`), `speed` (bars per second while playing), `phase`, `seed`, `market_seed` (secret: the generated market of a competition; never part of an answer, a log line or a representation of the row), `trial_id` (nullable, no foreign key: the hidden world of a repetition of a trial, which is found again after its trial was deleted), `settings` JSON, `last_advanced_at`, `created_at`, `updated_at` | world `1` is the live world, created by the first migration |
| `accounts` | `id`, `user_id`, `world_id`, `name`, `kind` (`cash`\|`margin`), `currency`, `starting_cash`*, `cash`*, `realized_pnl`*, `fees_paid`*, `dividends`*, `financing`*, `net_deposits`*, `settings` JSON (commission, slippage, fractional, shorting, leverage; and notes of the service that no request can write: `automation`, `paid_ahead`, `public_since`, `record_from`, `public_records`, `benchmark_start`, `03-simulator.md` §4.2, §6, §8), `is_public`, `status` (`active`\|`closed`), `price_kind` (`real`\|`generated`\|`mixed`, `NULL` before the first order for a real symbol; `03-simulator.md` §1), `margin_call_since_ts` (nullable world time), `last_bar_ts`, `competition_id` (nullable), `reset_count`, `blown_up_count`, `version`, `created_at`, `updated_at` | `*` = `DecimalText` |
| `orders` | `id`, `account_id`, `user_id`, `client_order_id` (nullable), `instrument_id`, `symbol`, `side` (`buy`\|`sell`), `type` (`market`\|`limit`\|`stop`\|`stop_limit`\|`trailing_stop`), `qty`*, `notional`* (market orders only; exactly one of `qty`/`notional`), `limit_price`*, `stop_price`*, `trail_amount`*, `trail_percent`*, `trail_ref_price`*, `tif` (`day`\|`gtc`\|`ioc`\|`fok`), `status` (`held`\|`new`\|`partially_filled`\|`filled`\|`canceled`\|`expired`\|`rejected`), `filled_qty`*, `filled_notional`*, `avg_fill_price`*, `ref_price`*, `triggered`, `reduce_only`, `parent_order_id`, `oco_group`, `reject_reason`, `source` (`user`\|`copilot`\|`agent`\|`bot`\|`api`\|`system`), `source_ref`, `note`, `meta` JSON, `submitted_ts`, `expires_ts`, `closed_ts` (world), `created_at`, `updated_at` (wall) | index (`account_id`, `status`), (`user_id`, `created_at`) |
| `order_events` | `id`, `order_id`, `ts` (world), `kind` (`accepted`\|`triggered`\|`fill`\|`replaced`\|`canceled`\|`expired`\|`rejected`\|`activated`), `data` JSON, `created_at` | lifecycle timeline |
| `fills` | `id`, `order_id`, `account_id`, `instrument_id`, `symbol`, `side`, `qty`*, `price`*, `notional`*, `commission`*, `realized_pnl`*, `ts` (world), `market_ts` (timestamp of the quote/bar used), `created_at` | immutable |
| `positions` | PK (`account_id`, `instrument_id`); `symbol`, `qty`* (signed), `cost_basis`* (≥ 0, opening notional of the open quantity), `realized_pnl`*, `last_price`* (nullable: the price of the latest equity snapshot), `opened_ts` (world), `updated_at` | row is deleted when `qty` returns to zero |
| `cash_transactions` | `id`, `account_id`, `ts` (world), `kind` (`deposit`\|`withdrawal`\|`trade`\|`commission`\|`fee`\|`dividend`\|`interest`\|`borrow_fee`\|`adjustment`\|`reset`), `amount`* (signed), `balance_after`*, `ref_type`, `ref_id`, `memo`, `created_at` | the cash ledger: `accounts.cash` always equals the last `balance_after` |
| `equity_snapshots` | PK (`account_id`, `ts`); `equity`, `cash`, `long_value`, `short_value`, `net_flow`, `kind` (`intraday`\|`eod`\|`flow`), `priced_at` JSON (when prices were made, by symbol: those of all shares for a `flow`, for the other kinds only those from before the session, usually none; for a dividend that is told later, `03-simulator.md` §4.2) | floats, analytics only; world time; `intraday` rows are deleted after 30 days except in competitions of up to two weeks |
| `competitions` | `id`, `name`, `description`, `world_id`, `created_by` (`NULL` when the organizer deleted their account), `starting_cash`*, `account_kind`, `rules` JSON (`settings`, `symbols`, `allow_bots`, `allow_agents`, `late_join`, `max_position_pct`, `min_price`, `min_trades`, `rank_by`; `benchmark` notes the level of the benchmark at the start, for later joiners and at the end of a live one), `start_at`, `end_at` (live only), `visibility` (`public`\|`private`), `join_code_hash`, `status` (`scheduled`\|`running`\|`finished`), `closing_prices` JSON, `final_standings` JSON, `finished_at`, `created_at` | `status` records what was done, it does not decide on orders: the clock does. The two JSON columns are written once, at the end |
| `competition_members` | PK (`competition_id`, `user_id`); `account_id`, `joined_at`, `withdrawn_at`, `withdrawn_equity`* | one account per member |

### Accounting invariants (enforced by tests)

1. `accounts.cash == Σ cash_transactions.amount` and equals the latest `balance_after`.
2. `equity == cash + Σ positions.qty × mark` (short quantities are negative).
3. For every instrument: `Σ fills.realized_pnl + open cost basis` reconciles with traded notional exactly (cost
   basis is removed pro rata in money units, the last close removes the remainder).
4. `orders.filled_qty == Σ fills.qty` for the order; `avg_fill_price == Σ notional / Σ qty` (displayed rounded).
5. No fill has a world timestamp earlier than its order’s `submitted_ts`, and no fill uses market data older
   than the order.

## 6. Quant

| Table | Columns | Notes |
|---|---|---|
| `strategies` | `id`, `user_id`, `name`, `description`, `spec` JSON, `version`, `visibility` (`private`\|`public`), `forked_from_id`, `tags` JSON, `archived`, `tries`, `created_at`, `updated_at` | `tries` counts backtests and parameter sets ever run (`04-quant.md` §6) and never falls |
| `strategy_versions` | `id`, `strategy_id`, `version`, `spec` JSON, `note`, `source` (`user`\|`ai`\|`template`\|`fork`\|`optimizer`), `created_at`; unique (`strategy_id`, `version`) | immutable history |
| `backtests` | `id`, `user_id`, `strategy_id` (nullable, `SET NULL`), `strategy_version`, `name`, `spec` JSON (snapshot), `config` JSON, `status` (`queued`\|`running`\|`done`\|`failed`\|`canceled`), `progress`, `metrics` JSON, `earlier_tries` (nullable), `error`, `job_id`, `created_at`, `started_at`, `finished_at` | |
| `backtest_artifacts` | PK `backtest_id`; `equity` JSON, `trades` JSON, `orders` JSON, `series` JSON, `logs` JSON, `extras` JSON | large payloads, loaded on demand |
| `optimizations` | `id`, `user_id`, `strategy_id`, `name`, `spec` JSON, `config` JSON, `status`, `progress`, `summary` JSON, `trials` JSON, `walk_forward` JSON (nullable), `earlier_tries` (nullable), `own_tries`, `error`, `job_id`, `created_at`, `started_at`, `finished_at` | `walk_forward` holds windows, parameter paths, figures and curve of a walk-forward analysis; `trials` is then that of the last window. Lists read neither from the database |
| `deployments` | `id`, `user_id`, `strategy_id`, `strategy_version`, `spec` JSON (snapshot), `account_id`, `name`, `symbols` JSON, `params` JSON, `status` (`active`\|`paused`\|`stopped`\|`error`), `state` JSON, `active_since`, `last_run_ts` (world), `consecutive_failures`, `error`, `created_at`, `updated_at` | a rule-based bot bound to one account |
| `deployment_runs` | `id`, `deployment_id`, `world_ts`, `status`, `signals` JSON, `order_ids` JSON, `log`, `started_at`, `finished_at` | |

## 7. AI

| Table | Columns | Notes |
|---|---|---|
| `chat_threads` | `id`, `user_id`, `title`, `kind` (`copilot`; `strategy` is reserved), `context` JSON (account, symbol, strategy), `provider_id`, `model`, `summary`, `summary_upto_seq` (what the model receives instead of the older messages), `archived`, `created_at`, `updated_at` | |
| `chat_messages` | `id`, `thread_id`, `seq`, `role` (`user`\|`assistant`\|`tool`), `parts` JSON (normalized), `provider_raw` JSON (verbatim assistant content for same-model replay), `provider_key`, `stop_reason`, `usage` JSON, `error`, `created_at`; unique (`thread_id`, `seq`) | append-only |
| `analyses` | `id`, `user_id`, `world_id`, `instrument_id`, `symbol`, `as_of`, `provider_id`, `model`, `status` (`queued`\|`running`\|`done`\|`failed`\|`refused`\|`canceled`), `horizon`, `signal` JSON, `report_md`, `data_pack` JSON, `usage` JSON, `error`, `job_id`, `created_at`, `finished_at` | |
| `analysis_outcomes` | `id`, `analysis_id` (`CASCADE`), `sessions` (5, 21 or 63), `status` (`done`\|`no_price`\|`other_prices`), `rating`, `confidence`, `entry_day`, `exit_day`, `entry_price`, `exit_price`, `symbol_return`, `benchmark_symbol`, `benchmark_return`, `created_at` | unique (`analysis_id`, `sessions`); written once when due |
| `agents` | `id`, `user_id`, `account_id`, `name`, `instructions`, `provider_id`, `model`, `config` JSON (universe, schedule, autonomy, budgets, risk limits, tools), `status` (`active`\|`paused`\|`stopped`\|`error`), `next_run_at` (wall), `last_run_at`, `last_world_ts`, `peak_equity`, `consecutive_failures`, `error`, `created_at`, `updated_at` | at most one active automation (agent or deployment) per account |
| `agent_runs` | `id`, `agent_id`, `user_id`, `account_id`, `trigger` (`schedule`\|`manual`\|`replay`), `world_ts`, `status` (`running`\|`done`\|`failed`\|`refused`\|`skipped`\|`canceled`), `summary`, `decision` JSON, `transcript` JSON, `order_ids` JSON, `usage` JSON, `steps`, `error`, `started_at`, `finished_at` | |
| `agent_memories` | `id`, `agent_id`, `world_ts`, `kind` (`journal`\|`lesson`), `content`, `created_at` | rolling notes the agent writes for its future runs |
| `agent_trials` | `id`, `user_id`, `agent_id` (nullable, `SET NULL`), `job_id`, `status` (`queued`\|`running`\|`done`\|`stopped`\|`failed`\|`canceled`), `error`, `current_repetition`, `current_session`, the agent as it was (`agent_name`, `instructions`, `provider_id`, `provider_name`, `protocol`, `model`, `training_until`, `config` JSON), the rules of its account (`account_kind`, `account_settings` JSON, `starting_cash`*), the market (`market` `history`\|`generated`, `calendar`, `start_ts`, `end_ts`, `sessions`, `decide_every`, `market_seed`: secret, `price_kind` `real`\|`generated`\|`mixed` and `NULL` when it was not recorded, `comparison_key`), `repetitions`, `strategy` JSON (snapshot), `alternatives` JSON, `usage` JSON, `created_at`, `started_at`, `finished_at` | an agent repeated over one market; trials with the same `comparison_key` and `price_kind` can be laid over each other |
| `agent_trial_repetitions` | `id`, `trial_id`, `number`, `figures` JSON, `curve` JSON (one unit invested at the start), `orders` JSON, `runs` JSON (reports), `usage` JSON, `note`, `started_at`, `finished_at`; unique (`trial_id`, `number`) | only finished repetitions; the world of one at work has `worlds.trial_id` |
| `trade_proposals` | `id`, `user_id`, `account_id`, `source_type` (`chat`\|`agent`), `source_id`, `orders` JSON, `rationale`, `status` (`pending`\|`approved`\|`rejected`\|`expired`\|`executed`\|`failed`), `result` JSON, `world_ts`, `expires_at`, `created_at`, `decided_at` | human-in-the-loop queue |

## 8. Jobs

| Table | Columns | Notes |
|---|---|---|
| `jobs` | `id`, `user_id` (nullable), `kind`, `ref_type`, `ref_id`, `payload` JSON, `status` (`queued`\|`running`\|`done`\|`failed`\|`canceled`), `progress`, `message`, `result` JSON, `error`, `cancel_requested`, `attempts`, `created_at`, `started_at`, `finished_at`, `heartbeat_at` | DB-backed queue for backtests, optimizations, analyses and agent trials (agent runs are tracked in `agent_runs`) |
| `scheduler_leases` | PK `name`; `owner`, `expires_at` | ensures a single scheduler when several processes share a database |

## 9. Ownership and scoping

Every route resolves resources through an *owned loader* that adds the ownership predicate to the query; a
missing row and a foreign row are indistinguishable (`404`).

| Resource | Ownership predicate |
|---|---|
| account, order, strategy, backtest, optimization, deployment, agent, agent run, agent trial, chat thread, analysis, proposal, watchlist, API token, session, job | `row.user_id == current_user.id` |
| fill, position, cash transaction, equity snapshot, order event | via `account.user_id` |
| chat message | via `thread.user_id` |
| LLM provider | `user_id == me`, or `user_id IS NULL AND shared` (read-only, key never exposed) |
| world | live world: everyone (read); replay world: `owner_user_id == me` and `trial_id IS NULL`: the hidden worlds of trials, with their accounts and agents, are nobody's |
| public strategy | read/fork by anyone; write by owner |
| instruments, bars, quotes, news | shared reference data (authenticated users) |
| admin resources | `role == admin` |

## 10. Concurrency rules

* **Per-account serialization.** Every mutation of an account’s cash, positions or orders happens inside
  `account_guard(account_id)`: an in-process `asyncio.Lock` plus one short write transaction that re-reads the
  account row and bumps `accounts.version`.
* **No I/O inside transactions.** Market data and LLM calls complete *before* a write transaction opens, and no lock
  is waited for inside one. A write transaction has begun when its block does, not with its first statement: whatever
  the block reads from memory or from the clock is later than everything that is stored, and nothing is written in
  between.
* **SQLite.** WAL journal, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout`; write transactions start
  with `BEGIN IMMEDIATE`; read-only requests use deferred transactions on a separate session factory so
  readers never block behind the writer. The driver (`app/db/sqlite.py`) sends a statement, its rows and the beginning
  of the transaction before it in one trip to the thread of the connection; four trips per `SELECT` cost more than the queries themselves.
* **PostgreSQL.** The same two pools: one connection writes, so write transactions follow each other as they do on SQLite and
  no rule that counts something first needs a lock of its own; 16 connections read at `REPEATABLE READ`, which is the snapshot
  of a deferred SQLite transaction. What PostgreSQL would refuse is settled before: the null character is refused in requests and
  stored as U+FFFD when a model or a news source sends it, and errors lose the detail that quotes the row. The server can go away
  while the application runs (`app/db/postgres.py`, `10-operations.md` §1). A unit of work then ends in `DatabaseUnavailable`, which is
  not a refusal: whoever catches errors to record a failure must let it pass, so that the job, the bar or the step is repeated.
  What has to be stored in the end goes through `Database.persistently` and must do no harm when it is stored twice.
* **World stepping.** A replay world advances under a per-world lock; a step is atomic per account.
* **Idempotency.** Order submission accepts an optional client order id, unique per account.
