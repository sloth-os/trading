# Schema Reference

Generated from the ORM models by `backend/scripts/gen_schema_doc.py` — do not edit by hand.
`01-data-model.md` explains the concepts; where the two differ, this file is authoritative.

Conventions: `DecimalText` columns hold exact decimals as text; `UTCDateTime` columns are UTC instants;
columns ending in `_ts` are world time, columns ending in `_at` are wall time.

## Identity

### `api_tokens`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; indexed |
| `name` | String(64) | no |  |
| `prefix` | String(16) | no |  |
| `token_hash` | String(64) | no | unique |
| `scopes` | JSON | no |  |
| `last_used_at` | UTCDateTime | yes |  |
| `expires_at` | UTCDateTime | yes |  |
| `revoked_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`token_hash`).

### `app_settings`

| Column | Type | Null | Notes |
|---|---|---|---|
| `key` | String(64) | no | primary key |
| `value` | JSON | no |  |
| `updated_at` | UTCDateTime | no |  |
| `updated_by` | BigInteger | yes | → `users.id`, on delete set null |

### `audit_log`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `ts` | UTCDateTime | no | indexed |
| `user_id` | BigInteger | yes | → `users.id`, on delete set null |
| `action` | String(64) | no |  |
| `target_type` | String(32) | no |  |
| `target_id` | String(64) | no |  |
| `ip` | String(64) | no |  |
| `meta` | JSON | no |  |

Constraints and indexes: index (`user_id`, `ts`).

### `auth_sessions`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; indexed |
| `token_hash` | String(64) | no | unique |
| `csrf_token` | String(64) | no |  |
| `expires_at` | UTCDateTime | no |  |
| `absolute_expires_at` | UTCDateTime | no |  |
| `last_seen_at` | UTCDateTime | no |  |
| `ip` | String(64) | no |  |
| `user_agent` | String(255) | no |  |
| `revoked_at` | UTCDateTime | yes |  |
| `browser_id` | BigInteger | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`token_hash`).

### `invite_uses`

The account that was made with an invitation. ``Invite.uses`` also counts accounts that are gone since.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `invite_id` | BigInteger | no | → `invites.id`, on delete cascade; indexed |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; unique |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`user_id`).

### `invites`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `code_hash` | String(64) | no | unique |
| `note` | String(200) | no |  |
| `created_by` | BigInteger | yes | → `users.id`, on delete set null |
| `max_uses` | Integer | no |  |
| `uses` | Integer | no |  |
| `expires_at` | UTCDateTime | yes |  |
| `revoked_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`code_hash`).

### `known_browsers`

A browser in which the user has signed in before. It has a lock of its own for wrong passwords, so that nobody
else can keep the user out of it. Users who share a browser share the value of its cookie, not the row.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; indexed |
| `token_hash` | String(64) | no |  |
| `failed_logins` | Integer | no |  |
| `lock_rounds` | Integer | no |  |
| `locked_until` | UTCDateTime | yes |  |
| `last_used_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`token_hash`, `user_id`).

### `notifications`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade |
| `kind` | String(32) | no |  |
| `title` | String(200) | no |  |
| `body` | Text | no |  |
| `ref_type` | String(32) | no |  |
| `ref_id` | String(64) | no |  |
| `read_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`user_id`, `id`).

### `users`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `username` | String(32) | no | unique |
| `email` | String(254) | yes | unique |
| `display_name` | String(64) | no |  |
| `password_hash` | String(255) | no |  |
| `role` | String(16) | no |  |
| `status` | String(16) | no |  |
| `locale` | String(16) | no |  |
| `settings` | JSON | no |  |
| `llm_daily_token_limit` | Integer | yes |  |
| `failed_logins` | Integer | no |  |
| `lock_rounds` | Integer | no |  |
| `locked_until` | UTCDateTime | yes |  |
| `failed_since_login` | Integer | no |  |
| `must_change_password` | Boolean | no |  |
| `temporary_password_expires_at` | UTCDateTime | yes |  |
| `last_login_at` | UTCDateTime | yes |  |
| `updated_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`email`); unique (`username`).

## LLM providers and usage

### `llm_providers`

An LLM endpoint: protocol + base URL + encrypted key + default model.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | yes | → `users.id`, on delete cascade; indexed |
| `name` | String(64) | no |  |
| `protocol` | String(16) | no |  |
| `base_url` | String(500) | no |  |
| `api_key_enc` | Text | no |  |
| `api_key_hint` | String(16) | no |  |
| `default_model` | String(128) | no |  |
| `training_until` | String(7) | yes |  |
| `models` | JSON | no |  |
| `params` | JSON | no |  |
| `capabilities` | JSON | no |  |
| `enabled` | Boolean | no |  |
| `is_default` | Boolean | no |  |
| `shared` | Boolean | no |  |
| `last_test_at` | UTCDateTime | yes |  |
| `last_test_ok` | Boolean | yes |  |
| `last_error` | Text | no |  |
| `updated_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`user_id`, `name`).

### `llm_usage`

One row per model request: the basis of quotas and the usage page.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `ts` | UTCDateTime | no |  |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade |
| `provider_id` | BigInteger | yes | → `llm_providers.id`, on delete set null |
| `shared` | Boolean | no |  |
| `protocol` | String(16) | no |  |
| `model` | String(128) | no |  |
| `feature` | String(16) | no |  |
| `ref_type` | String(32) | no |  |
| `ref_id` | String(64) | no |  |
| `input_tokens` | Integer | no |  |
| `output_tokens` | Integer | no |  |
| `cache_read_tokens` | Integer | no |  |
| `cache_write_tokens` | Integer | no |  |
| `duration_ms` | Integer | no |  |
| `status` | String(16) | no |  |
| `error_code` | String(64) | no |  |

Constraints and indexes: index (`user_id`, `ts`).

## Market data

### `bar_series`

Coverage bookkeeping for the bar cache of one instrument and timeframe.

| Column | Type | Null | Notes |
|---|---|---|---|
| `instrument_id` | BigInteger | no | primary key; → `instruments.id`, on delete cascade |
| `timeframe` | String(8) | no | primary key |
| `source` | String(32) | no |  |
| `coverage_start` | UTCDateTime | yes |  |
| `coverage_end` | UTCDateTime | yes |  |
| `refreshed_at` | UTCDateTime | yes |  |
| `actions_checked_at` | UTCDateTime | yes |  |

### `bars`

OHLCV bar. Canonical basis: split-adjusted, not dividend-adjusted.

| Column | Type | Null | Notes |
|---|---|---|---|
| `instrument_id` | BigInteger | no | primary key; → `instruments.id`, on delete cascade |
| `timeframe` | String(8) | no | primary key |
| `ts` | UTCDateTime | no | primary key |
| `open` | Float | no |  |
| `high` | Float | no |  |
| `low` | Float | no |  |
| `close` | Float | no |  |
| `volume` | Float | no |  |

### `corporate_actions`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `instrument_id` | BigInteger | no | → `instruments.id`, on delete cascade; indexed |
| `ex_date` | Date | no |  |
| `kind` | String(16) | no |  |
| `value` | Float | no |  |
| `source` | String(32) | no |  |
| `carried_from` | UTCDateTime | yes |  |

Constraints and indexes: unique (`instrument_id`, `ex_date`, `kind`).

### `fundamentals`

| Column | Type | Null | Notes |
|---|---|---|---|
| `instrument_id` | BigInteger | no | primary key; → `instruments.id`, on delete cascade |
| `kind` | String(16) | no | primary key |
| `payload` | JSON | no |  |
| `as_of` | UTCDateTime | yes |  |
| `source` | String(32) | no |  |
| `fetched_at` | UTCDateTime | no |  |

### `instruments`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `symbol` | String(32) | no | unique |
| `name` | String(200) | no |  |
| `exchange` | String(32) | no |  |
| `asset_class` | String(16) | no |  |
| `currency` | String(8) | no |  |
| `timezone` | String(64) | no |  |
| `calendar` | String(16) | no |  |
| `tradable` | Boolean | no |  |
| `shortable` | Boolean | no |  |
| `fractionable` | Boolean | no |  |
| `provider_symbols` | JSON | no |  |
| `meta` | JSON | no |  |
| `updated_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`symbol`).

### `news_items`

A headline from an external source. Always treated as untrusted text.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `uid` | String(64) | no | unique |
| `instrument_id` | BigInteger | yes | → `instruments.id`, on delete cascade |
| `symbol` | String(32) | no |  |
| `published_at` | UTCDateTime | no |  |
| `title` | String(500) | no |  |
| `url` | String(1000) | no |  |
| `source` | String(100) | no |  |
| `summary` | Text | no |  |
| `fetched_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`uid`); index (`symbol`, `published_at`).

### `provider_state`

Health and throttling state of a market-data provider (shown to administrators).

| Column | Type | Null | Notes |
|---|---|---|---|
| `provider` | String(32) | no | primary key |
| `ok_count` | Integer | no |  |
| `error_count` | Integer | no |  |
| `last_ok_at` | UTCDateTime | yes |  |
| `last_error_at` | UTCDateTime | yes |  |
| `last_error` | Text | no |  |
| `cooldown_until` | UTCDateTime | yes |  |

### `quote_snapshots`

Last known quote per instrument (also cached in memory).

| Column | Type | Null | Notes |
|---|---|---|---|
| `instrument_id` | BigInteger | no | primary key; → `instruments.id`, on delete cascade |
| `ts` | UTCDateTime | no |  |
| `price` | Float | no |  |
| `bid` | Float | yes |  |
| `ask` | Float | yes |  |
| `open` | Float | yes |  |
| `high` | Float | yes |  |
| `low` | Float | yes |  |
| `prev_close` | Float | yes |  |
| `volume` | Float | yes |  |
| `market_state` | String(16) | no |  |
| `source` | String(32) | no |  |
| `fetched_at` | UTCDateTime | no |  |

### `watchlist_items`

| Column | Type | Null | Notes |
|---|---|---|---|
| `watchlist_id` | BigInteger | no | primary key; → `watchlists.id`, on delete cascade |
| `instrument_id` | BigInteger | no | primary key; → `instruments.id`, on delete cascade |
| `position` | Integer | no |  |
| `added_at` | UTCDateTime | no |  |

### `watchlists`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; indexed |
| `name` | String(64) | no |  |
| `position` | Integer | no |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`user_id`, `name`).

## Simulator

### `accounts`

A paper trading account.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; indexed |
| `world_id` | BigInteger | no | → `worlds.id`, on delete cascade; indexed |
| `name` | String(100) | no |  |
| `kind` | String(16) | no |  |
| `currency` | String(8) | no |  |
| `starting_cash` | DecimalText(40) | no |  |
| `cash` | DecimalText(40) | no |  |
| `realized_pnl` | DecimalText(40) | no |  |
| `fees_paid` | DecimalText(40) | no |  |
| `dividends` | DecimalText(40) | no |  |
| `financing` | DecimalText(40) | no |  |
| `net_deposits` | DecimalText(40) | no |  |
| `settings` | JSON | no |  |
| `status` | String(16) | no |  |
| `price_kind` | String(16) | yes |  |
| `is_public` | Boolean | no |  |
| `margin_call_since_ts` | UTCDateTime | yes |  |
| `competition_id` | BigInteger | yes | → `competitions.id`, on delete set null |
| `last_bar_ts` | UTCDateTime | yes |  |
| `reset_count` | Integer | no |  |
| `blown_up_count` | Integer | no |  |
| `version` | Integer | no |  |
| `updated_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

### `cash_transactions`

The cash ledger. ``accounts.cash`` always equals the latest ``balance_after``.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `account_id` | BigInteger | no | → `accounts.id`, on delete cascade |
| `ts` | UTCDateTime | no |  |
| `kind` | String(16) | no |  |
| `amount` | DecimalText(40) | no |  |
| `balance_after` | DecimalText(40) | no |  |
| `ref_type` | String(16) | no |  |
| `ref_id` | String(64) | no |  |
| `memo` | String(200) | no |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`account_id`, `id`).

### `competition_members`

| Column | Type | Null | Notes |
|---|---|---|---|
| `competition_id` | BigInteger | no | primary key; → `competitions.id`, on delete cascade |
| `user_id` | BigInteger | no | primary key; → `users.id`, on delete cascade |
| `account_id` | BigInteger | no | → `accounts.id`, on delete cascade |
| `joined_at` | UTCDateTime | no |  |
| `withdrawn_at` | UTCDateTime | yes |  |
| `withdrawn_equity` | DecimalText(40) | yes |  |

### `competitions`

A game on equal terms: every member trades one account with the same cash, rules and market.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `name` | String(100) | no |  |
| `description` | Text | no |  |
| `world_id` | BigInteger | no | → `worlds.id`, on delete cascade |
| `created_by` | BigInteger | yes | → `users.id`, on delete set null |
| `starting_cash` | DecimalText(40) | no |  |
| `account_kind` | String(16) | no |  |
| `rules` | JSON | no |  |
| `start_at` | UTCDateTime | yes |  |
| `end_at` | UTCDateTime | yes |  |
| `visibility` | String(16) | no |  |
| `join_code_hash` | String(64) | no |  |
| `status` | String(16) | no |  |
| `closing_prices` | JSON | yes |  |
| `final_standings` | JSON | yes |  |
| `finished_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

### `equity_snapshots`

Account valuation over time (floats; analytics only).

| Column | Type | Null | Notes |
|---|---|---|---|
| `account_id` | BigInteger | no | primary key; → `accounts.id`, on delete cascade |
| `ts` | UTCDateTime | no | primary key |
| `kind` | String(8) | no |  |
| `equity` | Float | no |  |
| `cash` | Float | no |  |
| `long_value` | Float | no |  |
| `short_value` | Float | no |  |
| `net_flow` | Float | no |  |
| `priced_at` | JSON | yes |  |

### `fills`

An execution. Immutable.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `order_id` | BigInteger | no | → `orders.id`, on delete cascade; indexed |
| `account_id` | BigInteger | no | → `accounts.id`, on delete cascade |
| `instrument_id` | BigInteger | no | → `instruments.id` |
| `symbol` | String(32) | no |  |
| `side` | String(8) | no |  |
| `qty` | DecimalText(40) | no |  |
| `price` | DecimalText(40) | no |  |
| `notional` | DecimalText(40) | no |  |
| `commission` | DecimalText(40) | no |  |
| `realized_pnl` | DecimalText(40) | no |  |
| `ts` | UTCDateTime | no |  |
| `market_ts` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`account_id`, `id`).

### `order_events`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `order_id` | BigInteger | no | → `orders.id`, on delete cascade; indexed |
| `ts` | UTCDateTime | no |  |
| `kind` | String(16) | no |  |
| `data` | JSON | no |  |
| `created_at` | UTCDateTime | no |  |

### `orders`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `account_id` | BigInteger | no | → `accounts.id`, on delete cascade |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade |
| `instrument_id` | BigInteger | no | → `instruments.id` |
| `symbol` | String(32) | no |  |
| `client_order_id` | String(64) | yes |  |
| `side` | String(8) | no |  |
| `type` | String(16) | no |  |
| `qty` | DecimalText(40) | yes |  |
| `notional` | DecimalText(40) | yes |  |
| `limit_price` | DecimalText(40) | yes |  |
| `stop_price` | DecimalText(40) | yes |  |
| `trail_amount` | DecimalText(40) | yes |  |
| `trail_percent` | DecimalText(40) | yes |  |
| `trail_ref_price` | DecimalText(40) | yes |  |
| `tif` | String(8) | no |  |
| `status` | String(20) | no |  |
| `filled_qty` | DecimalText(40) | no |  |
| `filled_notional` | DecimalText(40) | no |  |
| `avg_fill_price` | DecimalText(40) | yes |  |
| `ref_price` | DecimalText(40) | yes |  |
| `triggered` | Boolean | no |  |
| `reduce_only` | Boolean | no |  |
| `parent_order_id` | BigInteger | yes | → `orders.id`, on delete cascade; indexed |
| `oco_group` | String(32) | yes |  |
| `reject_reason` | String(64) | no |  |
| `source` | String(16) | no |  |
| `source_ref` | String(64) | no |  |
| `note` | Text | no |  |
| `meta` | JSON | no |  |
| `submitted_ts` | UTCDateTime | no |  |
| `expires_ts` | UTCDateTime | yes |  |
| `closed_ts` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |
| `updated_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`account_id`, `client_order_id`); index (`account_id`, `status`); index (`instrument_id`, `status`); index (`user_id`, `id`).

### `positions`

Signed quantity plus the total opening cost of that quantity. Deleted when flat.

| Column | Type | Null | Notes |
|---|---|---|---|
| `account_id` | BigInteger | no | primary key; → `accounts.id`, on delete cascade |
| `instrument_id` | BigInteger | no | primary key; → `instruments.id` |
| `symbol` | String(32) | no |  |
| `qty` | DecimalText(40) | no |  |
| `cost_basis` | DecimalText(40) | no |  |
| `realized_pnl` | DecimalText(40) | no |  |
| `last_price` | DecimalText(40) | yes |  |
| `opened_ts` | UTCDateTime | no |  |
| `updated_at` | UTCDateTime | no |  |

### `worlds`

A market timeline. World 1 is the live world; replay worlds have a virtual clock.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `kind` | String(16) | no |  |
| `name` | String(100) | no |  |
| `owner_user_id` | BigInteger | yes | → `users.id`, on delete cascade; indexed |
| `data_mode` | String(16) | no |  |
| `calendar` | String(16) | no |  |
| `timeframe` | String(8) | no |  |
| `start_ts` | UTCDateTime | yes |  |
| `end_ts` | UTCDateTime | yes |  |
| `cursor_ts` | UTCDateTime | yes |  |
| `status` | String(16) | no |  |
| `phase` | String(16) | no |  |
| `speed` | Float | no |  |
| `seed` | Integer | no |  |
| `market_seed` | String(64) | yes |  |
| `trial_id` | Integer | yes | indexed |
| `settings` | JSON | no |  |
| `last_advanced_at` | UTCDateTime | yes |  |
| `updated_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

## Quant workbench

### `backtest_artifacts`

Large backtest outputs, loaded on demand.

| Column | Type | Null | Notes |
|---|---|---|---|
| `backtest_id` | BigInteger | no | primary key; → `backtests.id`, on delete cascade |
| `equity` | JSON | no |  |
| `trades` | JSON | no |  |
| `orders` | JSON | no |  |
| `series` | JSON | no |  |
| `extras` | JSON | no |  |
| `logs` | JSON | no |  |

### `backtests`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade |
| `strategy_id` | BigInteger | yes | → `strategies.id`, on delete set null |
| `strategy_version` | Integer | yes |  |
| `name` | String(150) | no |  |
| `spec` | JSON | no |  |
| `config` | JSON | no |  |
| `status` | String(16) | no |  |
| `progress` | Float | no |  |
| `metrics` | JSON | no |  |
| `earlier_tries` | Integer | yes |  |
| `error` | Text | no |  |
| `job_id` | Integer | yes |  |
| `started_at` | UTCDateTime | yes |  |
| `finished_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`user_id`, `id`).

### `deployment_runs`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `deployment_id` | BigInteger | no | → `deployments.id`, on delete cascade |
| `world_ts` | UTCDateTime | no |  |
| `status` | String(16) | no |  |
| `signals` | JSON | no |  |
| `order_ids` | JSON | no |  |
| `log` | Text | no |  |
| `started_at` | UTCDateTime | no |  |
| `finished_at` | UTCDateTime | yes |  |

Constraints and indexes: index (`deployment_id`, `id`).

### `deployments`

A rule-based bot: one strategy version bound to one paper account.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; indexed |
| `strategy_id` | BigInteger | yes | → `strategies.id`, on delete set null |
| `strategy_version` | Integer | yes |  |
| `spec` | JSON | no |  |
| `account_id` | BigInteger | no | → `accounts.id`, on delete cascade; indexed |
| `name` | String(100) | no |  |
| `symbols` | JSON | no |  |
| `params` | JSON | no |  |
| `status` | String(16) | no |  |
| `state` | JSON | no |  |
| `active_since` | UTCDateTime | yes |  |
| `last_run_ts` | UTCDateTime | yes |  |
| `consecutive_failures` | Integer | no |  |
| `error` | Text | no |  |
| `updated_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

### `optimizations`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade |
| `strategy_id` | BigInteger | yes | → `strategies.id`, on delete set null |
| `name` | String(150) | no |  |
| `spec` | JSON | no |  |
| `config` | JSON | no |  |
| `status` | String(16) | no |  |
| `progress` | Float | no |  |
| `summary` | JSON | no |  |
| `trials` | JSON | no |  |
| `walk_forward` | JSON | yes |  |
| `earlier_tries` | Integer | yes |  |
| `own_tries` | Integer | no |  |
| `error` | Text | no |  |
| `job_id` | Integer | yes |  |
| `started_at` | UTCDateTime | yes |  |
| `finished_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`user_id`, `id`).

### `strategies`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; indexed |
| `name` | String(100) | no |  |
| `description` | Text | no |  |
| `spec` | JSON | no |  |
| `version` | Integer | no |  |
| `visibility` | String(16) | no |  |
| `forked_from_id` | BigInteger | yes | → `strategies.id`, on delete set null |
| `tags` | JSON | no |  |
| `archived` | Boolean | no |  |
| `tries` | Integer | no |  |
| `updated_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

### `strategy_versions`

Immutable history of a strategy's spec.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `strategy_id` | BigInteger | no | → `strategies.id`, on delete cascade |
| `version` | Integer | no |  |
| `spec` | JSON | no |  |
| `note` | String(300) | no |  |
| `source` | String(16) | no |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`strategy_id`, `version`).

## AI features

### `agent_memories`

Notes an agent writes for its own future runs.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `agent_id` | BigInteger | no | → `agents.id`, on delete cascade |
| `world_ts` | UTCDateTime | no |  |
| `kind` | String(16) | no |  |
| `content` | Text | no |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`agent_id`, `id`).

### `agent_runs`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `agent_id` | BigInteger | no | → `agents.id`, on delete cascade |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade |
| `account_id` | Integer | no |  |
| `trigger` | String(16) | no |  |
| `world_ts` | UTCDateTime | no |  |
| `status` | String(16) | no |  |
| `summary` | Text | no |  |
| `decision` | JSON | no |  |
| `transcript` | JSON | no |  |
| `order_ids` | JSON | no |  |
| `usage` | JSON | no |  |
| `steps` | Integer | no |  |
| `error` | Text | no |  |
| `started_at` | UTCDateTime | no |  |
| `finished_at` | UTCDateTime | yes |  |

Constraints and indexes: index (`agent_id`, `id`).

### `agent_trial_repetitions`

A finished repetition of a trial. Its hidden world is gone when this row exists.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `trial_id` | BigInteger | no | → `agent_trials.id`, on delete cascade |
| `number` | Integer | no |  |
| `figures` | JSON | no |  |
| `curve` | JSON | no |  |
| `orders` | JSON | no |  |
| `runs` | JSON | no |  |
| `usage` | JSON | no |  |
| `note` | Text | no |  |
| `started_at` | UTCDateTime | no |  |
| `finished_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`trial_id`, `number`).

### `agent_trials`

An agent repeated over the same market. What it was when the trial was started is frozen here.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade |
| `agent_id` | BigInteger | yes | → `agents.id`, on delete set null; indexed |
| `job_id` | Integer | yes |  |
| `status` | String(16) | no |  |
| `error` | Text | no |  |
| `current_repetition` | Integer | no |  |
| `current_session` | Integer | no |  |
| `agent_name` | String(100) | no |  |
| `instructions` | Text | no |  |
| `provider_id` | BigInteger | yes | → `llm_providers.id`, on delete set null |
| `provider_name` | String(64) | no |  |
| `protocol` | String(16) | no |  |
| `model` | String(128) | no |  |
| `training_until` | String(7) | yes |  |
| `config` | JSON | no |  |
| `account_kind` | String(16) | no |  |
| `account_settings` | JSON | no |  |
| `starting_cash` | DecimalText(40) | no |  |
| `market` | String(16) | no |  |
| `calendar` | String(16) | no |  |
| `start_ts` | UTCDateTime | no |  |
| `end_ts` | UTCDateTime | no |  |
| `sessions` | Integer | no |  |
| `decide_every` | Integer | no |  |
| `market_seed` | String(64) | yes |  |
| `price_kind` | String(16) | yes |  |
| `comparison_key` | String(64) | no | indexed |
| `repetitions` | Integer | no |  |
| `strategy` | JSON | yes |  |
| `alternatives` | JSON | yes |  |
| `usage` | JSON | no |  |
| `started_at` | UTCDateTime | yes |  |
| `finished_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`user_id`, `id`).

### `agents`

An autonomous LLM trading agent bound to one paper account.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; indexed |
| `account_id` | BigInteger | no | → `accounts.id`, on delete cascade; indexed |
| `name` | String(100) | no |  |
| `instructions` | Text | no |  |
| `provider_id` | BigInteger | yes | → `llm_providers.id`, on delete set null |
| `model` | String(128) | no |  |
| `config` | JSON | no |  |
| `status` | String(16) | no |  |
| `next_run_at` | UTCDateTime | yes | indexed |
| `last_run_at` | UTCDateTime | yes |  |
| `last_world_ts` | UTCDateTime | yes |  |
| `peak_equity` | Double | yes |  |
| `consecutive_failures` | Integer | no |  |
| `error` | Text | no |  |
| `updated_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

### `analyses`

An AI analyst report for one symbol.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade |
| `instrument_id` | BigInteger | no | → `instruments.id` |
| `symbol` | String(32) | no |  |
| `world_id` | Integer | no |  |
| `as_of` | UTCDateTime | no |  |
| `provider_id` | BigInteger | yes | → `llm_providers.id`, on delete set null |
| `model` | String(128) | no |  |
| `status` | String(16) | no |  |
| `horizon` | String(16) | no |  |
| `signal` | JSON | no |  |
| `report_md` | Text | no |  |
| `data_pack` | JSON | no |  |
| `usage` | JSON | no |  |
| `error` | Text | no |  |
| `job_id` | Integer | yes |  |
| `finished_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`user_id`, `id`); index (`world_id`, `status`).

### `analysis_outcomes`

What the price did in the first ``sessions`` sessions after an analysis. Written once, when it is known.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `analysis_id` | BigInteger | no | → `analyses.id`, on delete cascade |
| `sessions` | Integer | no |  |
| `status` | String(16) | no |  |
| `rating` | String(16) | no |  |
| `confidence` | Double | no |  |
| `entry_day` | Date | no |  |
| `exit_day` | Date | no |  |
| `entry_price` | Double | yes |  |
| `exit_price` | Double | yes |  |
| `symbol_return` | Double | yes |  |
| `benchmark_symbol` | String(32) | no |  |
| `benchmark_return` | Double | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`analysis_id`, `sessions`).

### `chat_messages`

Append-only conversation history in the gateway's normalized form.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `thread_id` | BigInteger | no | → `chat_threads.id`, on delete cascade |
| `seq` | Integer | no |  |
| `role` | String(16) | no |  |
| `parts` | JSON | no |  |
| `provider_raw` | JSON | yes |  |
| `provider_key` | String(200) | no |  |
| `stop_reason` | String(16) | no |  |
| `usage` | JSON | no |  |
| `error` | Text | no |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: unique (`thread_id`, `seq`).

### `chat_threads`

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade; indexed |
| `title` | String(200) | no |  |
| `kind` | String(16) | no |  |
| `context` | JSON | no |  |
| `provider_id` | BigInteger | yes | → `llm_providers.id`, on delete set null |
| `model` | String(128) | no |  |
| `summary` | Text | no |  |
| `summary_upto_seq` | Integer | no |  |
| `archived` | Boolean | no |  |
| `updated_at` | UTCDateTime | no |  |
| `created_at` | UTCDateTime | no |  |

### `trade_proposals`

Orders proposed by the copilot or an agent that wait for the user's decision.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | no | → `users.id`, on delete cascade |
| `account_id` | BigInteger | no | → `accounts.id`, on delete cascade |
| `source_type` | String(16) | no |  |
| `source_id` | String(64) | no |  |
| `orders` | JSON | no |  |
| `rationale` | Text | no |  |
| `status` | String(16) | no |  |
| `result` | JSON | no |  |
| `world_ts` | UTCDateTime | yes |  |
| `expires_at` | UTCDateTime | yes |  |
| `decided_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`user_id`, `status`).

## Jobs

### `jobs`

A unit of background work (backtest, optimization, analysis, agent trial).

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | BigInteger | no | primary key |
| `user_id` | BigInteger | yes | → `users.id`, on delete cascade |
| `kind` | String(32) | no |  |
| `ref_type` | String(32) | no |  |
| `ref_id` | Integer | yes |  |
| `payload` | JSON | no |  |
| `status` | String(16) | no |  |
| `progress` | Float | no |  |
| `message` | String(300) | no |  |
| `result` | JSON | no |  |
| `error` | Text | no |  |
| `cancel_requested` | Boolean | no |  |
| `attempts` | Integer | no |  |
| `started_at` | UTCDateTime | yes |  |
| `finished_at` | UTCDateTime | yes |  |
| `heartbeat_at` | UTCDateTime | yes |  |
| `created_at` | UTCDateTime | no |  |

Constraints and indexes: index (`status`, `id`); index (`user_id`, `id`).

### `scheduler_leases`

Ensures a single scheduler when several processes share one database.

| Column | Type | Null | Notes |
|---|---|---|---|
| `name` | String(32) | no | primary key |
| `owner` | String(64) | no |  |
| `expires_at` | UTCDateTime | no |  |
