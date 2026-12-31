# HTTP API

Everything the web client does goes through one JSON API under `/api/v1`, and your scripts can use the same API
with a personal token. The complete reference is generated from the code: fetch `/api/v1/openapi.json`, or
open `/api/v1/docs` for an interactive page. A production server serves that page only with `SQ_DOCS_ENABLED=true`, because its
viewer is a script from a public CDN that runs on the address of your server. The conventions behind it are in
[`docs/design/07-api.md`](../design/07-api.md).

The examples use `curl` and [`jq`](https://jqlang.org/). They were run in this order against a server started with
`SQ_MARKET_DATA_MODE=synthetic`; on a server with real data they work the same way with real symbols and
`"data_mode": "market"`.

## Create a token

In the web client: **Settings → API tokens**. The secret starts with `sqt_` and is shown once.

| Scope | Allows |
|---|---|
| `read` | every read of your own resources and of market data, and the event stream |
| `trade` | orders, accounts, worlds, watchlists, organizing and joining competitions, approving a trade proposal |
| `quant` | strategies, backtests, optimizations and walk-forward analyses; bots together with `trade` |
| `ai` | analyses, copilot threads, the strategy builder, agents that propose; agents that execute, and repeating an agent, together with `trade` |

Whatever makes the platform place orders needs `trade` in addition: creating, activating or running a bot, and
creating, starting, running or changing an agent whose autonomy is `execute`. Without it the answer is `403` with the
code `insufficient_scope`, and `details.required` names the missing scope. Pausing, stopping and deleting bots and
agents works without `trade`.
The other way round, a token with `trade` alone can move the clock of a replay world. Agents and bots that you have started
there then do their work as usual, and the agents use tokens of their model.

Whatever its scopes, a token can never change your password, list or end sessions, create other tokens, read or
change model providers, or use an administrator route.

A token ends after 90 days unless you choose another end. In the API, leaving `expires_in_days` out means 90 days, a number means that many, and
an explicit `null` means never. Changing your password ends all tokens unless you clear the box in the form (`"revoke_tokens": false`).

You can also create one from a shell; it needs your password in `current_password`. This is the only place where a script needs the session cookie and the
CSRF token that goes with it:

```bash
BASE=http://localhost:8000/api/v1

curl -sSf -c cookies.txt -H 'Content-Type: application/json' \
  -d '{"username": "ada", "password": "correct-horse-battery"}' "$BASE/auth/register" > /dev/null
CSRF=$(curl -sSf -b cookies.txt "$BASE/auth/me" | jq -r .csrf_token)
TOKEN=$(curl -sSf -b cookies.txt -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
  -d '{"name": "scripts", "scopes": ["read", "trade", "quant", "ai"], "current_password": "correct-horse-battery"}' \
  "$BASE/auth/tokens" | jq -r .token)

api() { curl -sSf -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' "$@"; }
api "$BASE/auth/me" | jq -c '{user: .user.username, auth, scopes}'
```

```json
{"user":"ada","auth":"token","scopes":["ai","quant","read","trade"]}
```

If the user exists already, replace `/auth/register` with `/auth/login`.

## Conventions worth knowing

- **Exact numbers are strings.** Cash, quantities, order and fill prices and cost basis arrive as decimal strings
  (`"1250.00"`). Parse them with a decimal type. Market data and statistics are ordinary JSON numbers.
- **Two clocks.** Fields ending in `_ts` are the time of the simulated world; fields ending in `_at` are wall-clock
  time. All times are UTC.
- **Lists** are `{"items": [...], "next_cursor": ...}`, newest first; pass `cursor=` for the next page and `limit=`
  for its size (at most 200). Your bots come with the active ones first. Accounts (oldest first), worlds and
  watchlists always come whole. A few short lists, such as scenarios and model providers, are plain arrays.
- **Unknown request fields are refused** with `422`, so a typing error does not go unnoticed.
- **Errors** always look like `{"error": {"code", "message", "details"}}`, without `details` when there are none.
  Program against `code`; `message` is for people. A resource that is not yours answers `404`.

| Status | Meaning |
|---|---|
| 401 / 403 | not signed in or token invalid / signed in but not allowed (for example `insufficient_scope`) |
| 404 | does not exist, or is not yours |
| 409 | conflict with the current state, or a per-user quota |
| 422 | invalid input; a refused order carries the reason as its code |
| 429 | too many requests; wait for the seconds given in `Retry-After` |
| 502 / 503 | a model endpoint or a market-data source failed |

**Rate limits** per user and minute: 300 market-data units (an indicator request costs three), 120 writes, 30
expensive requests (backtests, optimizations, screens, performance reports) and 20 requests that call a model. A
competition can be looked up or joined with a code ten times in a row, then once a minute. Sign-in is limited per
address: 30 failed and 300 attempts altogether in five minutes, and 120 registrations per hour.

## Market data

Reads take `world_id` (default 1, the live world) and never return anything later than that world's clock.

```bash
api "$BASE/market/quotes?symbols=SYN-ALFA,SYN-COIN" | jq -c '.quotes[] | {symbol, price, source}'
api "$BASE/market/bars?symbol=SYN-ALFA&start=2024-01-02&end=2024-01-05" | jq -c .
api "$BASE/market/indicators" \
  -d '{"symbol": "SYN-ALFA", "start": "2024-01-02", "end": "2024-01-05",
       "expressions": [{"name": "RSI", "expr": "rsi(close, 14)"}, {"name": "uptrend", "expr": "close > sma(close, 200)"}]}' |
  jq -c '.series[] | {name, type, warmup, values}'
api "$BASE/market/screen" \
  -d '{"universe": {"kind": "preset", "preset": "synthetic"}, "filter": "close > sma(close, 50)", "rank": "roc(close, 60)", "limit": 3}' |
  jq -c '{passed, loading, rows: [.rows[] | {symbol, rank}]}'
```

Bars have the keys `t` (epoch seconds; a daily bar is keyed by its session date at 00:00 UTC), `o`, `h`, `l`, `c` and `v`.
Conditions are returned as 1 and 0. A screen counts symbols whose history is still being fetched under `loading`: ask
again after a few seconds for the complete result.

## Trade in a replay world

A replay world has its own clock. Orders accepted at the close of one session fill in the next one, so stepping the
world makes them happen.

```bash
WORLD=$(api "$BASE/worlds" -d '{"name": "2024 practice", "start": "2024-01-02", "data_mode": "synthetic"}' | jq .id)
ACCOUNT=$(api "$BASE/accounts" -d "{\"name\": \"Practice\", \"world_id\": $WORLD, \"starting_cash\": \"100000\"}" | jq .id)

api "$BASE/accounts/$ACCOUNT/orders/preview" \
  -d '{"symbol": "SYN-ALFA", "side": "buy", "qty": "50"}' |
  jq -c '{accepted, est_price, est_notional, est_commission, buying_power_after, executes}'

api "$BASE/accounts/$ACCOUNT/orders" -d '{
  "symbol": "SYN-ALFA", "side": "buy", "type": "market", "qty": "50", "client_order_id": "example-1",
  "bracket": {"stop_loss": {"pct": "0.05"}, "take_profit": {"pct": "0.10"}}
}' | jq -c '{id, status, submitted_ts, legs: [.legs[] | {id, type, status}]}'

api -X POST "$BASE/worlds/$WORLD/step" -d '{"steps": 1}' | jq -c '{steps, now: .world.now_ts}'
api "$BASE/accounts/$ACCOUNT/positions" | jq -c '.[] | {symbol, qty, avg_cost, mark, unrealized_pnl}'
api "$BASE/accounts/$ACCOUNT/ledger" | jq -c '.items[] | {kind, amount, balance_after}'
```

```json
{"accepted":true,"est_price":"115.0316","est_notional":"5751.58","est_commission":"0.00","buying_power_after":"94133.98","executes":"next_bar"}
{"id":1,"status":"new","submitted_ts":"2024-01-02T21:00:00Z","legs":[{"id":2,"type":"stop","status":"held"},{"id":3,"type":"limit","status":"held"}]}
{"steps":1,"now":"2024-01-03T21:00:00Z"}
{"symbol":"SYN-ALFA","qty":"50","avg_cost":"115.0716","mark":"115.1300","unrealized_pnl":"2.92"}
{"kind":"trade","amount":"-5753.58","balance_after":"94246.42"}
{"kind":"deposit","amount":"100000.00","balance_after":"100000.00"}
```

`client_order_id` makes a submission safe to repeat: the same id returns the original order instead of a second one.
The generated market is the same on every installation with the same `SQ_SYNTHETIC_SEED`, so your numbers should match.

An order the simulator refuses answers `422` and is stored with status `rejected`:

```bash
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' "$BASE/accounts/$ACCOUNT/orders" \
  -d '{"symbol": "SYN-ALFA", "side": "buy", "type": "market", "qty": "100000"}' | jq -c .
```

```json
{"error":{"code":"insufficient_buying_power","message":"The buying power does not cover this order.","details":{"required":"11743260.00","available":"94246.42","reject_reason":"insufficient_buying_power","order_id":4}}}
```

`POST /worlds/{id}/run-to` with a `date`, and `/play` with a `speed` in sessions per second, advance the world in the
background; `/pause` stops it.

## Run a backtest

```bash
STRATEGY=$(api "$BASE/strategies" -d '{"template": "sma_crossover", "name": "Crossover from the API"}' | jq .id)
BACKTEST=$(api "$BASE/backtests" -d "{
  \"strategy_id\": $STRATEGY,
  \"config\": {\"symbols\": [\"SYN-ALFA\", \"SYN-BYTE\"], \"start\": \"2020-01-02\", \"end\": \"2023-12-29\",
              \"data_mode\": \"synthetic\", \"benchmark\": \"SYN-MKTX\"}
}" | jq .id)

until api "$BASE/backtests/$BACKTEST" | jq -e '.status | IN("done", "failed", "canceled")' > /dev/null; do sleep 1; done
api "$BASE/backtests/$BACKTEST" | jq -c '{status, sharpe: .metrics.sharpe, max_drawdown: .metrics.max_drawdown, trades: .metrics.trades}'
api "$BASE/backtests/$BACKTEST/artifacts?parts=trades,warnings" | jq -c '.trades[0], .warnings'
```

`parts` takes any of `equity`, `trades`, `orders`, `fills`, `per_symbol`, `monthly_returns`, `series`, `warnings` and
`logs`. `GET /quant/reference` returns the function catalog and the JSON schemas of a strategy and of a run;
`POST /quant/validate` checks a specification without storing it, and returns it as it would be stored (`normalized`).

## Ask for an analysis

Without a model provider of your own this uses the built-in demo model.

```bash
ANALYSIS=$(api "$BASE/ai/analyses" -d '{"symbol": "SYN-ALFA", "horizon": "swing"}' | jq .id)
until api "$BASE/ai/analyses/$ANALYSIS" | jq -e '.status | IN("done", "failed", "refused")' > /dev/null; do sleep 1; done
api "$BASE/ai/analyses/$ANALYSIS" | jq -c '{status, model, rating: .signal.rating, confidence: .signal.confidence}'
```

Copilot messages (`POST /chat/threads/{id}/messages`) and the strategy builder (`POST /ai/strategy`) answer with
`text/event-stream` on the same request:

```bash
THREAD=$(api "$BASE/chat/threads" -d "{\"context\": {\"world_id\": $WORLD, \"account_id\": $ACCOUNT}}" | jq .id)
api -N "$BASE/chat/threads/$THREAD/messages" -d '{"text": "What is the price of SYN-ALFA?"}'
```

The answer arrives as `message.start`, `status`, any number of `text.delta`, `tool.start` and `tool.end`, then `usage`
and `message.end` with the stop reason; a failure ends the stream with `error`. A trade that the model prepares comes
as `proposal.created`, and the strategy builder sends its strategy as `draft`, with its explanation and what the check
of it found. Closing the connection cancels the model request.

A thread created without `"trade_permission": "propose"` cannot prepare trades. A proposal is approved with
`POST /proposals/{id}/approve`, which needs the scope `trade`.

## The event stream

`GET /stream` is one long-lived connection that carries small notifications. An event says *what* changed; fetch the
resource for the details, and fetch again after a reconnect, because nothing is replayed.

```bash
(timeout 5 curl -sN -H "Authorization: Bearer $TOKEN" "$BASE/stream" || true) &
sleep 1
api -X POST "$BASE/worlds/$WORLD/step" -d '{"steps": 1}' > /dev/null
wait
```

| Event | Data |
|---|---|
| `quote` | `symbol`, `price`, `change_pct`, `ts`, `world_id`; only for symbols you requested recently or hold |
| `order`, `fill`, `account` | ids and state of what changed in one of your accounts; `account` comes also when it was deleted |
| `world` | `world_id`, `cursor_ts`, `status`, `phase` |
| `lists` | nothing; a world or a competition of yours was created, renamed or deleted, or somebody joined or left it: read the lists again |
| `job` | `job_id`, `kind`, `status`, `progress`, and which resource it belongs to |
| `agent_run`, `proposal`, `notification` | ids and status |
| `market_mode` | `data_mode`; the server changed between generated and real prices, so read every price again |
| `missed` | nothing; your program reads too slowly and events were dropped, so read again whatever you follow |

Lines that start with a colon are heartbeats, sent every 15 seconds. A user may hold five streams at a time.
