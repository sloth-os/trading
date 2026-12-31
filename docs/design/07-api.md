# HTTP API

The backend exposes one versioned JSON API under `/api/v1`, used by the web client and by users’ own scripts
(personal API tokens). The OpenAPI document is generated from the code (`/api/v1/openapi.json`); the web
client’s TypeScript types are generated from it and checked in, and CI fails when they drift.

## 1. Conventions

| Topic | Rule |
|---|---|
| Format | JSON, `snake_case` fields. Unknown request fields are rejected (`422`). |
| Time | ISO 8601 UTC with `Z`. Calendar dates as `YYYY-MM-DD`. Fields ending in `_ts` are *world* time, fields ending in `_at` are wall time. |
| Exact numbers | Cash, quantities, order and fill prices and cost basis are **strings** containing decimals (`"1250.00"`). Market data and analytics are JSON numbers. |
| Identifiers | Integers. Symbols are canonical upper-case strings (`AAPL`, `BRK.B`, `BTC-USD`). |
| Authentication | Browser: session cookie (`HttpOnly`, `SameSite=Lax`), `__Host-sq_session` with `Secure` when served over TLS, `sq_session` otherwise. Scripts: `Authorization: Bearer sqt_…`. |
| CSRF | Cookie-authenticated requests with an unsafe method must send `X-CSRF-Token` (value from `GET /auth/me`); the server also checks `Origin`. Bearer-authenticated requests are exempt. |
| Authorization | Ownership is enforced by owned loaders; a resource that is not yours answers `404`. Admin routes require `role = admin`. |
| Token scopes | `read`, `trade` (orders, accounts, worlds, competitions, watchlists), `quant` (strategies, backtests, bots), `ai` (analyses, chat, agents, trials). Whatever makes the platform place orders needs `trade` as well (table below). Credentials, sessions, tokens, LLM keys and admin routes are **never** reachable with an API token. |
| Pagination | `?limit=` (default 50, max 200) and `?cursor=`; responses are `{"items": [...], "next_cursor": "…" \| null}`, newest first where the route does not say otherwise (bots: active ones first). Accounts (oldest first), worlds and watchlists have the same form but always come whole. |
| Idempotency | `client_order_id` on orders. Other creations are not idempotent. |
| Rate limits | Token buckets per IP (authentication routes; right passwords do not use up what is left for wrong ones, [09](09-security.md)) and per user (writes, expensive reads, model calls). `429` with `Retry-After`. |
| Long work | Backtests, optimizations, analyses and agent trials are **jobs**: the creating call returns `202` with the resource in status `queued`; progress arrives over the event stream and by polling the resource. When the server ends between storing such a resource and queueing its job, the next start marks it `failed`. An agent run answers `202` with the run in status `running`; it has `agent_run` events and is not listed under `/jobs`. |

### Operations that need `trade` as well

A token without `trade` must not cause orders on a detour. These operations answer `403 insufficient_scope`
(`details.required = ["trade"]`) to a token that lacks it. Browser sessions are not affected.

| Resource | Scope | Needs `trade` as well | Does not need it |
|---|---|---|---|
| Agents | `ai` | creating one with autonomy `execute`, setting the autonomy to `execute`; for an agent whose autonomy is `execute`: `start`, `run`, and changing anything but its name | the same for an agent that only proposes, changing the autonomy to `propose`, `pause`, `stop`, deleting |
| Agent trials | `ai` | starting one: it places orders on hidden simulated accounts | cancelling, deleting |
| Bots | `quant` | creating one (also paused), activating, `run`; changing version, symbols or parameters of an active bot | renaming, changing a paused bot, pausing, stopping, deleting |
| Proposals | `ai` | approving needs `trade` only | rejecting |

### Errors

```json
{"error": {"code": "insufficient_buying_power",
           "message": "Order needs 12,480.00 USD but only 9,912.33 USD of buying power is available.",
           "details": {"required": "12480.00", "available": "9912.33"}}}
```

| Status | Used for |
|---|---|
| 400 | malformed request that is not a field error |
| 401 | not authenticated (`not_authenticated`, `invalid_credentials`, `session_expired`) |
| 403 | authenticated or known, but not allowed (`forbidden`, `insufficient_scope`, `token_not_allowed`, `csrf_failed`, `registration_closed`, `account_locked`, `account_disabled`, `temporary_password_expired`, `password_change_required`, `shared_models_blocked`) |
| 404 | not found or not yours |
| 409 | state conflict or a per-user quota (`world_running`, `automation_active`, `account_limit_reached`, `no_llm_provider`, `already_exists`) |
| 422 | validation: field errors in `details.fields`, order rejections with the simulator’s `reject_reason` as `code` |
| 429 | rate limit or quota (`rate_limited`, `llm_quota_exceeded`) |
| 502 / 503 | upstream failure (`llm_upstream_error`, `market_data_unavailable`) — the message says which upstream; `database_unavailable` with `Retry-After` while the database is away: the change may or may not have been made |

Error codes are stable API; messages are for people. `details` is left out where there are none.

## 2. Resources

Paths are relative to `/api/v1`. 🔓 = no authentication. 🛡 = admin.

### Meta

| Method & path | Purpose |
|---|---|
| 🔓 `GET /health` | liveness and database check; names the data mode and whether the price sources answer; neither decides whether the server is healthy |
| 🔓 `GET /meta` | product name and version, registration mode, feature flags, data mode (`connecting` for the first seconds after a start in `auto` mode), whether the sources of prices answer (`sources_answering`), the starting cash of a new account (`default_starting_cash`), disclaimers |

### Authentication and profile

| Method & path | Purpose |
|---|---|
| 🔓 `POST /auth/register` | create a user (subject to registration mode / invite code); signs in. A common password or a variant of the names is a field error that says why |
| 🔓 `POST /auth/login` · `POST /auth/logout` | session start / end. The answer to a sign-in has `failed_sign_ins`, the attempts since the previous one. A session that the request's cookie belonged to ends |
| `GET /auth/me` · `PATCH /auth/me` · `DELETE /auth/me` | profile, preferences, CSRF token; a new `email` needs `current_password`; account deletion needs `password` |
| `POST /auth/password` | change password; revokes all other sessions and, unless `revoke_tokens` is `false`, all API tokens: `{revoked_sessions, revoked_tokens}`; ends the state after a password reset (below) |
| `GET /auth/sessions` · `DELETE /auth/sessions/{id}` | list / revoke sessions |
| `GET /auth/tokens` · `POST /auth/tokens` · `DELETE /auth/tokens/{id}` | personal API tokens (the secret is shown once). Creating one needs `current_password`. `expires_in_days` omitted means 90, an explicit `null` never |
| `GET /notifications` · `POST /notifications/read` | in-app notifications |

A sign-in that fails answers `401 invalid_credentials`, also for a locked account and with the right password during the lock. Only a
browser that signed in to the account before gets `403 account_locked` with `Retry-After`, for its own failures. A wrong
`current_password` answers `401 invalid_credentials` (the session goes on) and counts like a failed sign-in of that browser.

After a password reset by an administrator `user.must_change_password` is `true` in the answers of `/auth/login` and
`/auth/me`. Until the user has chosen a new password, the session can only use `GET /auth/me`, `POST /auth/password`,
`POST /auth/logout` and the public routes; every other operation, the event stream included, answers
`403 password_change_required`. The new password must differ from the temporary one. A temporary password that has
expired answers `403 temporary_password_expired`, and only to a caller who presented the right one.

### Market data

All market reads accept `world_id` (default: the live world) and are answered **as of that world’s clock**.

| Method & path | Purpose |
|---|---|
| `GET /market/search?q=` | instrument search (local catalogue, then providers) |
| `GET /market/instruments/{symbol}` | instrument details and data coverage (`null` while no history is stored; it does not wait for a download) |
| `GET /market/quotes?symbols=` | latest quotes (max 50 symbols) |
| `GET /market/bars?symbol=&timeframe=&start=&end=&limit=&basis=` | OHLCV bars; `basis` = `split` (default) or `total` (dividend-adjusted). `preliminary=true` (charts only): at the first use of a symbol the newest bars at once, with `preliminary` (splits not checked) and `loading` (ask again) in the answer; without it the answer waits for the checked history ([02](02-market-data.md) section 3) |
| `POST /market/indicators` | evaluate strategy-language expressions for chart overlays |
| `GET /market/news?symbol=` · `GET /market/fundamentals/{symbol}` | headlines; key figures with their source, and `missing`: what no answering source offers |
| `GET /market/overview` · `GET /market/clock` | the main indices, broad index funds and the symbols of the caller’s watchlists with their change, and `loading`: how many prices are still on their way, first ones and replacements of old ones; session state and next open/close |
| `POST /market/screen` | filter and rank up to 200 symbols with expressions, with up to six extra columns |
| `GET /watchlists` · `POST /watchlists` · `PATCH/DELETE /watchlists/{id}` · `POST /watchlists/{id}/items` · `PUT/DELETE /watchlists/{id}/items/{symbol}` | watchlists; `POST …/items` appends up to 200 symbols to whatever the list holds by then |

### Worlds

| Method & path | Purpose |
|---|---|
| `GET /worlds` · `POST /worlds` · `GET/PATCH/DELETE /worlds/{id}` | the live world plus the caller’s replay worlds |
| `GET /worlds/scenarios` | preset historical windows |
| `POST /worlds/{id}/step` · `/play` · `/pause` · `/run-to` | replay clock control: the owner; in the world of a competition its organizer and administrators (`can_control`), while members only read it (403 `not_world_owner`) |

### Accounts and trading

| Method & path | Purpose |
|---|---|
| `GET /accounts` · `POST /accounts` · `GET/PATCH/DELETE /accounts/{id}` | paper accounts; the detail includes cash, equity, buying power, margin state and P&L |
| `POST /accounts/{id}/reset` · `POST /accounts/{id}/cash` | start over; deposit or withdraw virtual cash (409 `public_account` while the account is on the leaderboard, `03-simulator.md` §8) |
| `GET /accounts/{id}/positions` · `POST /accounts/{id}/positions/{symbol}/close` | positions, with `dividend_ahead` while the mark is without a dividend that quotes still contain (`03-simulator.md` §6); flatten one |
| `POST /accounts/{id}/orders/preview` | validate and estimate cost, fees and buying-power effect without submitting. `position_limit`: what the largest position of a competition leaves. `remarks`: facts about the account that bear on the order (`03-simulator.md` §9), none when the preference `order_remarks` in `settings` of `PATCH /auth/me` is `false` |
| `POST /accounts/{id}/orders` | submit an order (optionally with bracket legs) |
| `GET /accounts/{id}/orders` · `GET /accounts/{id}/orders/{order_id}` | list (`status=open\|closed\|all`, `symbol=`); detail with events and fills |
| `PATCH /accounts/{id}/orders/{order_id}` · `DELETE /accounts/{id}/orders/{order_id}` · `DELETE /accounts/{id}/orders` | replace; cancel; cancel all |
| `GET /accounts/{id}/fills` · `/ledger` · `/trades` | executions; cash ledger; round trips |
| `GET /accounts/{id}/equity?range=` · `GET /accounts/{id}/performance` | equity curve; metrics with benchmark |
| `GET /accounts/{id}/habits` | how the account trades: largest position, turnover and costs, holding times of winners and losers. Figures from fewer than `minimum` observations are `null` |
| `GET /leaderboard?period=` | opt-in ranking of live accounts; `attempts` counts the records a trader has begun there |

### Competitions

Rules: `03-simulator.md` §8. Reading needs the scope `read`, everything else `trade`.

| Method & path | Purpose |
|---|---|
| `GET /competitions?mine=` | public ones and the caller's own, newest first |
| `POST /competitions` | create one: `market` (`live`, `history`, `generated`), window (`start_at`, `end_at` or `start`, `end`), `visibility` and the rules, among them `max_position_pct`, `min_price`, `min_trades` and `rank_by` (`return`, or `excess_return` together with `late_join`). The answer to a private one holds `join_code`, this once. 409 `competition_limit_reached` |
| `GET/PATCH/DELETE /competitions/{id}` | one competition; name and description, and the window of a live one before its start (409 `window_fixed`); delete (409 `competition_has_members` once others have played) |
| `POST /competitions/{id}/join` | join a public one, or one's own. 409 `already_member`, `competition_started`, `competition_ended`, `competition_full`, `competition_withdrawn` |
| `POST /competitions/find` · `/competitions/join` | `{code}`: read the rules of a private one without joining; join it. Any code that fits none: 404 `invalid_join_code`. 10 attempts for both together, then one a minute |
| `POST /competitions/{id}/leave` | before the start the account is deleted, later it is closed |
| `POST /competitions/{id}/join-code` | a new code, shown once; the old one stops working |
| `GET /competitions/{id}/standings` | ranking (`ranked_by`; `unranked` says why somebody has no rank), difference to the `benchmark` and equity lines for members, the organizer and administrators; at most 60 a minute per user |

Orders of a competition account can additionally be refused with `competition_not_started`, `competition_ended`,
`competition_symbol_not_allowed`, `competition_automation_not_allowed`, `competition_price_too_low` and `competition_position_too_large`, whose
`details` hold the largest quantity that is possible (`max_qty`). Changing the settings, cash or state of such an account
answers 403 `competition_account`; renaming, extending or deleting the world of a competition 409 `competition_world`.

### Quant

| Method & path | Purpose |
|---|---|
| `GET /quant/reference` · `GET /quant/templates` | function catalogue and spec schema; strategy templates |
| `POST /quant/validate` | validate a spec, returning issues with JSON paths and the spec as it would be stored (`normalized`) |
| `GET /strategies` · `POST /strategies` · `GET/PATCH/DELETE /strategies/{id}` | library; changing the spec creates a version |
| `GET /strategies/{id}/versions` · `POST /strategies/{id}/fork` · `GET /strategies/public` | history; copy; gallery |
| `POST /backtests` · `GET /backtests` · `GET/DELETE /backtests/{id}` · `POST /backtests/{id}/cancel` | run and manage backtests. The detail route adds `tries`: how often the strategy has been tried up to this report and the Sharpe ratio that the best of so many would reach by luck |
| `GET /backtests/{id}/artifacts?parts=` | equity, trades, orders, series, logs |
| `POST /optimizations` · `GET /optimizations` · `GET/DELETE /optimizations/{id}` · `POST /optimizations/{id}/cancel` | parameter search with an out-of-sample check, or a walk-forward analysis (`config.walk_forward`: `train_bars`, `test_bars`, `anchored`). The detail route adds `tries` as for backtests, and the windows, parameter paths and joined curve as `walk_forward`; lists carry the key figures only. 422 `walk_forward_too_short`, `walk_forward_too_large` (`details`: `windows`, `runs`, `max_runs`) |
| `POST /optimizations/plan` | windows and backtests of a walk-forward request, counted without starting it (scope `read`); a request that would be refused answers 200 with `problem` and `message` |
| `POST /optimizations/{id}/apply` | save a parameter set as a new strategy version |
| `GET /deployments` · `POST /deployments` · `GET/PATCH/DELETE /deployments/{id}` · `GET /deployments/{id}/runs` · `POST /deployments/{id}/run` | bots |

### LLM providers

| Method & path | Purpose |
|---|---|
| `GET /llm/presets` | known endpoints (protocol, base URL, key hint) to prefill the form |
| `GET /llm/providers` · `POST /llm/providers` · `PATCH/DELETE /llm/providers/{id}` | provider profiles. The API key is write-only; responses carry only `api_key_hint` |
| `POST /llm/providers/probe` | test a protocol / base URL / key **before** saving (egress-guarded) |
| `POST /llm/providers/{id}/test` · `GET /llm/providers/{id}/models` | connection test; model discovery |
| `POST /llm/providers/{id}/capabilities` | probe what the endpoint supports and store the flags |
| `GET /llm/usage?range=` | the caller’s token usage by day, feature and model |

### AI features

| Method & path | Purpose |
|---|---|
| `POST /ai/strategy` | natural language → strategy draft. **Streams** status and the final draft |
| `POST /ai/analyses` · `GET /ai/analyses` · `GET/DELETE /ai/analyses/{id}` | AI analyst reports (jobs). The detail route adds `outcomes`: what the price did after 5, 21 and 63 sessions |
| `GET /ai/analyses/scorecard?sessions=&model=&world=&world_id=` | how the ratings of the caller's analyses turned out; `sessions` is 5, 21 or 63 (422 `invalid_sessions`), `world` is `all`, `live` or `replay` |
| `GET /chat/threads` · `POST /chat/threads` · `GET/PATCH/DELETE /chat/threads/{id}` | copilot threads with their messages |
| `POST /chat/threads/{id}/messages` | send a message. **Streams** the assistant turn. `409 provider_changed` when another provider than `expected_provider_id` would answer (also for the run and the trial of an agent) |
| `GET /proposals` · `POST /proposals/{id}/approve` · `POST /proposals/{id}/reject` | trade proposals awaiting the user; `source_id` lists those of one conversation (`thread:<id>`) or one run (`agent:<id>:run:<id>`) |
| `GET /agents` · `POST /agents` · `GET/PATCH/DELETE /agents/{id}` | trading agents |
| `POST /agents/{id}/start` · `/pause` · `/stop` · `/run` | lifecycle; run once now |
| `GET /agents/{id}/runs` · `GET /agents/{id}/runs/{run_id}` · `GET /agents/{id}/memories` · `DELETE /agents/{id}/memories/{memory_id}` | history, transcripts, journal |
| `POST /agents/{id}/trials/plan` | what a trial would take: runs, estimated tokens and what the estimate rests on, allowance, training date. Stores nothing (scope `read`) |
| `POST /agents/{id}/trials` | repeat the agent over one market (a job, `202`). `409 trial_active` while another one is not finished, `422 too_many_runs` |
| `GET /agent-trials?agent_id=&comparable_to_id=` · `GET /agent-trials/{id}` · `GET /agent-trials/{id}/repetitions/{number}` | trials; curves, median and alternatives; orders and reports of one finished repetition. The seed of a generated market is in none of them |
| `POST /agent-trials/{id}/cancel` · `DELETE /agent-trials/{id}` | stop (finished repetitions stay); delete |

### Jobs and events

| Method & path | Purpose |
|---|---|
| `GET /jobs` · `GET /jobs/{id}` · `POST /jobs/{id}/cancel` | the caller’s background jobs |
| `GET /stream` | Server-Sent Events (see §3) |

### Administration 🛡

| Method & path | Purpose |
|---|---|
| `GET /admin/stats` | users, accounts, orders, jobs, model usage |
| `GET /admin/users` · `PATCH /admin/users/{id}` · `POST /admin/users/{id}/revoke-sessions` | roles, status, `llm_daily_token_limit` (the user's own allowance on shared providers: `null` the server's default, 0 no use of them at all); giving the role `admin` needs `current_password`, the administrator's own; disabling a user also cancels what is in progress for them (jobs, agent runs, model requests, event streams) |
| `POST /admin/users/{id}/reset-password` | replaces a forgotten password by a temporary one (body: `current_password`, the administrator's own): `{temporary_password, expires_at, revoked_sessions, revoked_tokens, closed_streams}`. The password is part of this answer only. The administrator's own account answers `409 cannot_modify_self` |
| `GET/POST /admin/invites` · `DELETE /admin/invites/{id}` | invitations; `max_uses` (1 to 500, default 1) says for how many accounts one is good, `uses` how many were made with it. A code that is used up, expired, revoked or wrong answers `403 invalid_invite` |
| `GET /admin/invites/{id}/uses` | the accounts made with it, newest first; those deleted since are missing |
| `GET/PATCH /admin/settings` | registration mode, defaults, limits. A changed value wins over the server configuration, also after a restart; `null`, or the value of the configuration, ends that. `configured` has the values of the configuration, `overridden` the names of the settings that differ from it |
| `GET/POST /admin/llm/providers` · `PATCH/DELETE /admin/llm/providers/{id}` · `POST /admin/llm/providers/{id}/test` | system-wide providers |
| `GET /admin/llm/usage?days=` | who used the system-wide providers in the last 1 to 90 days (UTC): totals, and per user requests, failed requests, input and output tokens, today's tokens and the daily allowance; paged, most tokens first. Never use of the users' own providers, never content |
| `GET /admin/market/providers` · `POST /admin/market/providers/{name}/reset` | data-provider health, cooldown reset |
| `GET /admin/market/prices` | mode in effect and why, setting, number of accounts per kind of prices and of those that stand still |
| `POST /admin/market/real-prices` | change from generated to real prices in `auto` mode, for good (`409 market_mode_configured`, `409 real_prices_unavailable`) |
| `GET /admin/jobs` · `GET /admin/audit` | operations. Failed sign-ins are the actions `user.login_failed` and `user.password_refused` with `meta.attempts`; `?action=` and `?kind=` take a part of a name. `username`, and `target_name` for an entry about a user, stand beside the numbers, also for deleted users |

Deferred, so not part of the API: `POST /ai/explain`.

## 3. Event stream

`GET /api/v1/stream` is a single long-lived `text/event-stream` per browser tab. It carries small
notifications; the client reacts by refreshing the affected queries, so reconnection needs no replay: the client then
refreshes everything it shows. A reader that is too slow for its events loses the oldest ones and gets `missed` instead.

| Event | Data | Sent to |
|---|---|---|
| `quote` | `{symbol, price, change_pct, ts, world_id}` | users who recently requested the symbol or hold it |
| `order` | `{account_id, order_id, status, symbol}` | the account owner |
| `fill` | `{account_id, order_id, fill_id, symbol, side, qty, price}` | the account owner |
| `account` | `{account_id, listed}` (cash, margin state or positions changed; `listed`: also what a list says about the account, such as name, status or automation, and that it was deleted, alone or with its world or competition) | the account owner |
| `world` | `{world_id, name, cursor_ts, now_ts, last_session, end, speed, status, phase}`: everything about a world that can change, as `GET /worlds/{id}` gives it. After a session it follows the events of the orders and accounts, and all of them come once the clock has moved | the owner of the world; for a competition its members and its organizer |
| `lists` | `{}`; a world or a competition was created, renamed or deleted, or somebody joined or left one | the user who did it, so that their other windows follow; the organizer of the competition; its members when it is changed or deleted, and when somebody joins or leaves while it runs, which changes the ranking |
| `job` | `{job_id, kind, status, progress, ref_type, ref_id}` | the job owner |
| `agent_run` | `{agent_id, run_id, status, step}` | the agent owner |
| `proposal` | `{proposal_id, status}` | the proposal owner |
| `notification` | `{id, kind, title, ref_type, ref_id}` | the addressed user |
| `missed` | `{}` | a reader that lost events; whatever it shows may be outdated |
| `market_mode` | `{data_mode}` | everybody; the kind of the prices has changed, so every price and valuation is outdated |

A comment line is sent every 15 seconds as a heartbeat. Each user may hold at most 5 concurrent streams.

### Streaming responses

`POST /chat/threads/{id}/messages` and `POST /ai/strategy` answer with `text/event-stream` on the same request:

| Event | Data |
|---|---|
| `message.start` | `{message_id, provider, model}` |
| `status` | `{stage}` — for example `calling_model`, `validating`, `repairing`, `compacting` |
| `text.delta` | `{text}` |
| `tool.start` / `tool.end` | `{call_id, name, arguments}` / `{call_id, ok, summary}` |
| `proposal.created` | the trade proposal |
| `draft` | strategy builder result: `{spec, explanation, assumptions, issues}` |
| `usage` | `{input_tokens, output_tokens, cache_read_tokens}` |
| `message.end` | `{stop_reason}` — `end_turn`, `max_tokens`, `refusal`, `tool_budget`, `timeout`, `canceled` |
| `error` | the standard error object; the stream then ends |

Closing the connection cancels the model request.

## 4. Order submission example

```http
POST /api/v1/accounts/12/orders
X-CSRF-Token: …

{"symbol": "SYN-ALFA", "side": "buy", "type": "limit", "qty": "10", "limit_price": "110.00",
 "tif": "gtc", "client_order_id": "my-bot-000123",
 "bracket": {"stop_loss": {"pct": "0.05"}, "take_profit": {"price": "130.00"}}}
```

```jsonc
// response 201 (every field: /api/v1/openapi.json)
{"id": 5, "account_id": 1, "symbol": "SYN-ALFA", "side": "buy", "type": "limit", "qty": "10",
 "limit_price": "110.00", "tif": "gtc", "status": "new", "filled_qty": "0", "avg_fill_price": null,
 "ref_price": "115.5100", "source": "user", "submitted_ts": "2024-01-04T21:00:00Z",
 "expires_ts": "2024-04-03T21:00:00Z",
 "legs": [{"id": 6, "type": "stop", "status": "held"},
          {"id": 7, "type": "limit", "status": "held"}]}
```

A rejected order returns `422` with the simulator’s reason (`insufficient_buying_power`,
`insufficient_position`, `not_shortable`, `fractional_not_allowed`, `liquidity_guard`, …) and is also stored with status `rejected`, so
the order history shows what was attempted. There is no `market_closed` rejection: an order accepted while the
market is closed waits for the next open.
