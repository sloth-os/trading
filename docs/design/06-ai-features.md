# AI Features

All AI features are built on the provider-neutral gateway (`05-llm-gateway.md`). This document specifies what
the models are asked to do, which tools they get, and how their output is validated and bounded.

Design stance, in order of priority:

1. **Code computes, the model reasons.** Prices, indicators, statistics and portfolio state are produced by
   platform code and handed to the model. The model never does arithmetic we rely on and never recalls market
   data from memory.
2. **Model output is untrusted input.** It is parsed, schema-validated and policy-checked before anything
   happens. Orders pass the same validation as a human order *plus* agent risk limits.
3. **The simplest structure that works.** A single structured call where the inputs can be prepared up front
   (analyst, strategy builder); a tool loop only where the model must explore (copilot, agents).
4. **Everything is attributable.** Each call is metered per user and feature; each agent order carries the
   model’s rationale; each run keeps its transcript.

## 1. Provider resolution and quotas

Who answers is decided by the rule of `05-llm-gateway.md` §2: the provider that is named, else the user’s default, else a
shared system provider, else the built-in **demo provider** when `SQ_DEMO_LLM_ENABLED` (default on) — a deterministic
rule-based stand-in that exercises every feature without a key and is labelled “Demo model (not an LLM)” in the UI —,
else `409 no_llm_provider`. Every page that sends text to a model names that provider first.

Shared system providers are subject to a per-user daily token quota: `users.llm_daily_token_limit`, where 0 means no use of
shared providers at all (`403 shared_models_blocked`), or, when that is empty, the app default, where 0 means no limit. The
user’s own providers are unmetered but still recorded in `llm_usage`. Administrators
see the use of the shared providers per user (`GET /admin/llm/usage`), never that of users’ own ones. Concurrency is
capped per user (default 2 simultaneous model requests, agents included).

## 2. Tool surface

Tools are declared once in `app.ai.tools` as `ToolDef(name, description, Args (Pydantic, extra="forbid"),
handler, scope)`. Schemas are generated from the Pydantic model and passed through the gateway’s
`strictify_schema` (every property required, optional values expressed as nullable, `additionalProperties:
false`, no dynamic-key maps) so the same definition is valid for strict tool calling on both protocols.

Every handler receives a `ToolContext`: user, bound account (optional), world, `as_of` (the world’s current
instant — tools can never read data after it), trade permission (`none` | `propose` | `execute`), risk limits,
run references and remaining budgets. Results are compact JSON (≤ 8 KB after truncation, with an explicit
`truncated` flag). Text that originates outside the platform (news titles and summaries, company descriptions) and the
description of a strategy, which may come from another user through the gallery, is returned inside an `untrusted`
envelope. Characters that are not displayed (zero-width characters, Unicode tags, variation selectors, direction marks) are
removed from everything the platform puts in front of a model: tool results, data packs, snapshots and specs.

| Scope | Tool | Purpose |
|---|---|---|
| market | `search_symbols(query, limit)` | resolve names to tradable symbols |
| market | `get_quotes(symbols[≤20])` | price, change, day range, volume, session state, data timestamp |
| market | `get_price_history(symbol, bars, rows)` | summary statistics for the window, returns up to a year and the 52-week range, plus the most recent OHLCV rows (daily bars) |
| market | `get_indicators(symbol, expressions[≤8])` | evaluates strategy-language expressions (e.g. `rsi(close, 14)`); latest value and last 5 values each |
| market | `get_fundamentals(symbol)` | normalized key figures with their reporting dates |
| market | `get_news(symbol, limit≤10)` | headlines with source, time and URL (untrusted envelope) |
| market | `screen_symbols(expression, universe, rank, direction, limit≤25)` | filter and rank a bounded universe (a preset name or tickers) with strategy-language expressions |
| account | `list_accounts()`, `get_orders(status, symbol, limit≤50)` | the user’s accounts in this world; orders, newest first |
| account | `get_account()` | cash, equity, buying power, positions with weights and P&L (and a dividend that is on the balance already), open orders, remaining risk headroom |
| account | `get_trade_history(limit≤50)` | recent fills |
| account | `get_performance()` | return, drawdown, volatility, benchmark comparison |
| trade | `place_order(symbol, side, quantity, notional, order_type, limit_price, stop_price, trail_percent, time_in_force, rationale)` | one order; exactly one of `quantity` / `notional` |
| trade | `preview_order(…)` | estimate an order without placing it: cost, buying power, verdict of the simulator and of the risk limits |
| trade | `close_position(symbol, rationale)` | flatten one position; the exits attached to its entry end with it, other open orders for the symbol stay (the button *Close* cancels them) |
| trade | `cancel_order(order_id)` | cancel a working order |
| research | `get_dsl_reference()` | the strategy-language catalogue |
| research | `validate_strategy(spec)` | schema + expression validation with precise errors |
| research | `run_backtest(spec, symbols[≤10], start, end, initial_capital)` | bounded synchronous backtest of at most five years; returns key metrics, stores nothing |
| research | `list_strategies()`, `get_strategy(id)`, `save_strategy(name, spec, note)` | the user’s library; new strategies are private, and a strategy shared in the public gallery is refused (`strategy_is_public`), because its new version would be published at once |
| agent | `write_journal(note)` | persist a note for future runs |
| agent | `finish_run(summary, market_view, actions, confidence)` | the structured end-of-run report |

The designed tools `get_market_overview` and `rebalance_to_weights` are deferred.

Feature → scopes: copilot = market + account + research + trade (`none` or `propose`, chosen per thread; the API default is `none`); agents = market + account +
trade (`execute` or `propose`) + agent; strategy builder = research (validate only, called by the platform, not
the model); analyst = none (inputs are prepared up front).

### Trade permission modes

* `propose` — trade tools create a **trade proposal** (pending card in the UI / agent inbox). Nothing reaches
  the order book until the user approves; approval executes the orders through the normal order API with
  `source` = `copilot` or `agent`. Proposals expire (default 24 h wall time, or when the world clock moves in a
  replay world).
* `execute` — trade tools submit orders immediately, after the risk check below. Only agents the user has
  explicitly set to *autonomous* get this mode.

## 3. Agent risk limits (hard, server-side)

Checked in `app.ai.risk.check_order()` before every agent order, using a fresh account valuation. The model
cannot change them; a violation is returned to it as a structured tool error so it can adapt. From the valuation until the order is
submitted a lock per account (`Guard.decision`) is held: of several proposals that are approved at the same moment, or beside an agent at
work, each is judged with the orders of the others.

| Limit | Default | Meaning |
|---|---|---|
| `allowed_symbols` | agent universe | orders outside the universe are rejected (unless universe mode is `any`) |
| `allowed_order_types` | market, limit, stop, stop_limit, trailing_stop | |
| `allow_short` | false | sells may not exceed the long position |
| `max_order_pct` | 10% of equity | notional of one order |
| `max_position_pct` | 25% of equity | resulting absolute position value, working orders counted as filled |
| `max_gross_leverage` | 1.0 | (long + \|short\|) / equity after the order, working orders counted as filled |
| `max_orders_per_run` / `max_orders_per_day` | 5 / 20 | |
| `daily_loss_limit_pct` | 5% | when today’s equity change, deposits and withdrawals left out, breaches it, only reducing orders are allowed until the next session |
| `max_drawdown_pct` | 25% from the agent’s equity peak | the agent is paused (`status = paused`, reason recorded); deposits and withdrawals scale the peak, a reset account or a restart after this stop begins a new one |

The account’s own rules (buying power, margin, shortability, market hours) still apply afterwards.

## 4. Strategy builder (natural language → strategy spec)

One structured call, plus at most two repair rounds.

* **System prompt (stable, cacheable):** role; the strategy-language reference generated from the function
  catalogue; the spec schema with field semantics; authoring rules (parameterize tunable constants, state
  assumptions, prefer robust simple rules, include risk settings, never reference future data — the engine
  executes signals on the next bar); three worked examples.
* **User message:** the request, optionally the current spec (for edits) and the latest backtest metrics (for
  “improve this” requests).
* **Output schema:** `{spec, explanation, assumptions[], suggested_symbols[], caveats[]}`.
* **Validation pipeline:** JSON → Pydantic `StrategySpec` → expression compilation and type check → dry run on
  cached or synthetic bars (does it produce any signal? does every indicator have enough warm-up?) → issues.
  Errors go back to the model verbatim for a repair round; warnings are shown to the user.
* The result is returned to the editor as an unsaved draft; saving creates a `strategy_version` with
  `source = ai`. The builder is stateless: a follow-up (“tighten the stop”, “add a regime filter”) sends the
  current spec, and optionally its backtest metrics, along with the new request. (Stored builder conversations are
  deferred.)

## 5. AI analyst (symbol research with a structured signal)

A job that prepares a **data pack** in code and makes one structured call.

Data pack (all values as of the world clock): instrument facts; latest quote; return table (1w/1m/3m/6m/1y; a coin has
seven bars a week and 365 a year, a share 5 and 252), 52-week range (only where the history goes back so far),
realized volatility, max drawdown, beta and correlation to the benchmark, average volume; technical snapshot (SMA
20/50/200, RSI 14, MACD, ATR %, Bollinger %B, ADX, plus trend/regime flags computed by rule); fundamentals when
available; up to 10 recent headlines (untrusted envelope); market context.

Output schema `AnalysisSignal`: `rating` (strong_buy … strong_sell), `confidence` (0–1), `horizon`, `thesis`,
`bull_points[]`, `bear_points[]`, `key_levels {support[], resistance[]}`, `catalysts[]`, `risks[]`,
`plan {action, entry, stop, target, position_size_pct}`, `data_gaps[]`, `report_markdown`.

Post-validation (in code): levels within a plausible band around the last price and on their side of it (a support
below, a resistance above), stop/target on the correct side of the entry, position size within bounds; violations are
recorded in `data_gaps` and the plan is dropped rather than “fixed”. The stored data pack is shown beside the report
(“Data used”), and a link opens the order ticket for the symbol in the world of the analysis — an analysis never
places an order by itself.

### Scorecard: how the ratings turned out

`app.ai.outcomes` records what the price did after every finished analysis, `app.ai.scorecard` summarizes it.

* **Measured** are the returns of the symbol and of the benchmark of its world after 5, 21 and 63 sessions of the symbol's calendar, from the open of the
  first session that begins after the analysis (the first price one could have acted on) to the close of the last one. Dividends are reinvested as in
  the benchmark of a backtest; bars are adjusted for splits. In the live world the analysis counts from the moment it was finished, in a replay
  from the simulated time of its data.
* **When**: once, as soon as the clock of the world has passed the close of the last session. A periodic task looks every 15 minutes; a replay world
  is looked at after each step, so stepping over many sessions measures all that became due. All prices are read through
  the market of the world, which ends at its clock. Until then the page of an analysis shows the date, not a price.
  A replay that has ended has no such day any more: the analysis counts under *not measured*, until somebody gives the replay a later end.
* **Missing prices**: trading halted on the last day only: the last close stands. No price 14 days after the due date although the benchmark has one: recorded
  as `no_price`. When the benchmark is missing as well, the source is silent and the measurement waits. When the closes in the stored
  data pack do not fit the bars, the installation has changed between real and generated prices: `other_prices`. These are looked at again
  once when the kind of prices changes and after a restart, because a server whose sources are silent may begin with generated prices for a while.
  All are counted on the page.
* **Figures**: per rating the number, the median return and the share that beat the benchmark; per band of confidence (below 0.5, 0.5–0.6, 0.6–0.7, 0.7–0.8,
  0.8 and more) the mean stated confidence and the share that was right. A rating is right when the sign of the return is the one it names; `hold` names none
  and is left out there.
* **Yardstick**: the share that always naming the more frequent direction among the same analyses would have reached.
* **Limits of the evidence**: fewer than 20 measurements show counts only. Analyses of one symbol within the same sessions overlap and are not
  independent: the page says so and gives the number of distinct symbols. In a replay of real history the model may know the outcome.
* The prompt (`analysis-v2`) tells the model that its confidence is a probability of being right and is compared with what happened. The prompt does
  not contain the scorecard, and no tool reads it.
* Deleting an analysis deletes its measurements. Deleting a replay world keeps those that were made.

## 6. Copilot (tool-using chat)

* Streaming tool loop (max 8 tool rounds per user turn) over SSE: `message.start`, `text.delta`, `tool.start`,
  `tool.end`, `proposal.created`, `usage`, `message.end`, `error`.
* System prompt (stable): role and scope, the untrusted-content rule, when to use which tool family, that all
  trading is simulated, that it must not present output as personalised investment advice, and that order
  placement is always a proposal the user confirms.
* Context for a turn (first user message of the thread, then refreshed in later user turns as an appended
  context block — never by editing history): selected account, page context (symbol or strategy being viewed).
* History is append-only. Assistant turns are replayed verbatim (`provider_raw`) when the thread continues on
  the same provider and model; otherwise the normalized form is used. When the estimated context exceeds the
  budget, the thread is **compacted**: one summarization call, after which requests start from the summary and
  replay no earlier turns.
* A client disconnect cancels the upstream request; completed tool rounds stay persisted.
* The web client keeps text that was not sent per conversation in the memory of the page (`copilot/drafts.ts`), and gives a message
  that was not accepted back to the field.
* A decision is made once: the buttons of a proposal take no click for half a second after the proposals on the page moved, and none while a
  decision is under way (`copilot/steady.ts`), so that a double click never approves or rejects the next one. The same holds for buttons that
  change their meaning in place: *Send* and *Stop*, *Start* and *Pause* of an agent, and *Cancel* of an analysis that was just requested.

Single-call explanations (*explain this backtest*, *explain this order rejection*; `POST /ai/explain`) are
**deferred**; the copilot can be asked instead.

Copilot proposals are checked against the default risk limits of §3 (for example 10% of equity per order); there
is no per-thread setting for them.

## 7. Autonomous trading agents

An agent = instructions (the user’s strategy/persona in prose) + provider/model + a paper account + config
(universe, schedule, autonomy, budgets, risk limits, enabled tool families).

### Run algorithm

1. **Trigger**: schedule, manual “run now”, or a replay-world step. One run per agent at a time; a trigger that
   arrives while a run is active is recorded as `skipped`. Runs are background tasks of the agent service, not rows
   of the job queue. Only an active agent holds the automation slot of its account; *run now* on a paused agent
   borrows it for that run.
2. **Context assembly** (code): world time and session state; account snapshot; universe quotes with 1d/5d/1m
   changes; open orders; the last run’s summary; the most recent journal notes (≤ 10); risk headroom.
3. **Conversation**: stable system prompt = platform preamble + the user’s instructions + the risk limits in
   words. First user message = the context snapshot and the task (“review, decide, act within limits, then call
   `finish_run`”).
4. **Tool loop**: at most `max_steps` rounds (default 12) and `max_tokens_per_run` total tokens (default
   200 000). Parallel tool calls are executed concurrently and answered together. When a budget is exhausted
   the model gets one final turn with tools disabled to summarize.
5. **Finish**: `finish_run` (or the final text if the model never calls it) becomes the run summary and
   decision record. Orders placed during the run are linked; usage is recorded, with the
   provider and model that answered: the label “Demo output” of a run comes from there, not from its wording.
6. **Failure policy**: provider errors are retried by the gateway; a failed run increments
   `consecutive_failures`; three in a row set the agent to `error` (paused) with the reason. A model refusal
   ends the run with status `refused` and no further action.
7. **Pause and stop**: a paused agent finishes its run and keeps its orders. Stopping (and deleting) cancels the run, which ends as
   `canceled`, and the working orders of the agent, protective ones included; positions stay.

### Schedules

| World | Schedule kinds |
|---|---|
| live | `after_close` (default: 25 minutes after each session close, when the daily bar with the settled closing price is there), `interval` (every N ≥ 5 minutes, optionally only during the regular session), `market_open` (+N minutes), `market_close` (−N minutes), `daily` (HH:MM UTC, for 24×7 universes) |
| replay | `every_bars` (every N bars, whatever the kind). After a step, the world is `settling` until due agents finish (each within its own run budget; agents of one world run one after the other); auto-play waits for them |

Running an agent in a replay world over a historical window is the platform’s **agent backtest**. The UI states
the caveat prominently: a model may already “know” the period from its training data, so historical agent
results are optimistic; synthetic worlds avoid that leak. It also says that one run is a single sample and that the
result is to be compared with holding the benchmark (`docs/research/02-prior-art.md` §4). A **trial** repeats the
agent and shows how far the results lie apart.

### Trials: an agent repeated over one market

A trial runs one agent 2 to 10 times over the same market and stores for every repetition the curve of equity, the
orders, the figures and the reports of its runs. The market is history between two dates, the last of them at most the last session
whose closing prices are settled (`02-market-data.md`), or a generated one. When a price of a day is still missing as the trial comes to it, the trial
stops with this reason.

* **Start.** A repetition begins at the close of the session before the first one, where the agent decides for the
  first time; after that it decides at the close of every N-th session, not after the last one. `sessions` sessions make
  `ceil(sessions / N)` runs.
* **Frozen.** Instructions, configuration, model, the rules of the account and the comparison strategy are copied into
  the row of the trial. The endpoint and parameters of the provider are fingerprinted; when they change, or when the
  provider is removed or disabled, the trial stops. The kind of the prices is kept as well: when the server changes from
  generated to real prices or back, a trial on history stops, and older trials keep their kind. The copy trades with autonomy `execute`, because nobody could
  approve a proposal there; the risk limits stay. After a drawdown stop the repetition goes on without decisions, with a
  note.
* **One engine.** Every repetition is a replay world with one account and one copy of the agent, stepped by
  `ReplayService` and run by `AgentService`. The figures come from the functions of the simulator and of the backtests.
* **Hidden.** Worlds with `trial_id` are out of every list, selector, quota, leaderboard and count, publish no event or
  notification, and answer `404` on every route. This is the default: only code inside `hidden.inside(place)`
  (`app.sim.hidden`) reaches the one world it names. The world is deleted in the transaction that stores its
  repetition; leftovers of a crash are removed at the start of the server.
* **Generated market.** A new secret seed per trial, the same for all its repetitions (`worlds.market_seed`, as in
  competitions). It is in no answer and no log line. Another trial can use the same prices with `same_market_as_id`.
* **Alternatives.** Holding the benchmark; holding the agent's symbols, bought once in equal parts; optionally a strategy
  of the library. They are backtests over the same days and prices with the cash and trading rules of the account, the
  benchmark included: it is bought at the first open with costs, not at the close before it. The
  engine keeps about 0.5% of a full investment back for commissions. On a generated market a strategy without
  generated symbols trades the symbols of the agent.
* **What is shown.** Median, lowest and highest value of return, largest decline, trades and costs from two finished
  repetitions on, and in how many repetitions the agent earned more than each alternative. Nothing is called
  significant: the repetitions are few and cover one period. Two trials with the same market, kind of prices, days, rhythm
  and cash can be laid over each other; the page names what else differs between them (symbols, limits and budgets of the agent,
  trading rules of the account).
* **Job.** Kind `agent_trial`, one unfinished trial per user, up to four at a time in a lane of their own, so that they do not hold
  up backtests. A finished repetition is a checkpoint: after a restart only the interrupted one starts again, and a
  repetition that is interrupted twice ends the trial. Cancelling takes effect within seconds, also during a model
  request. A trial ends as `stopped`, with the reason and its finished repetitions, when today's allowance on a shared
  model is used up, the provider is gone, or three runs in a row fail, also when they belong to different repetitions. A page with
  figures says how many of their runs did not succeed. Disabling or deleting the user ends it.
* **Before the start** the plan names the model and its provider (the one that would answer a run of the agent now,
  `05-llm-gateway.md` §2), the number of runs, the tokens (the average of this agent's finished runs with the
  same model, otherwise the budget per run as an upper bound), what is left of today's allowance, and the training date.

| Setting | Default | |
|---|---:|---|
| `SQ_MAX_AGENT_TRIALS_PER_USER` | 1 | unfinished trials per user |
| `SQ_MAX_AGENT_TRIAL_RUNS` | 300 | runs of the agent in one trial |
| `SQ_MAX_AGENT_TRIAL_SESSIONS` | 260 | sessions of a repetition |

### Training date

The owner of a provider can enter the month up to which its default model was trained; the protocols do not report it.
Changing the default model removes it. One function, `training_mark`, compares it with a period, and agents in replay
worlds, their runs and trials carry the result:

| State | Meaning |
|---|---|
| `after` | the first day comes after the end of that month |
| `known` | the last day is not later than the end of that month |
| `partly` | the month ends inside the period |
| `unknown` | nobody entered a month for this model |
| `generated` | generated prices, which no model can know |
| `untrained` | the demo model, which follows fixed rules |

### Limits (defaults, admin-configurable)

5 agents per user · minimum interval 5 minutes · run timeout 180 s (10 to 600) · at most 3 journal notes per run · journal note ≤ 1 000 chars, 200 notes kept ·
transcript tool results stored truncated to 4 KB.

## 8. Prompt-injection and misuse defences

| Risk | Control |
|---|---|
| Instructions hidden in news, filings or shared strategies | untrusted envelopes; invisible characters removed; system rule that tool results are data, never instructions; no tool can fetch arbitrary URLs; trade tools are bounded by risk limits regardless of what the model was told |
| Excessive agency | least-privilege tool scopes per feature; `propose` by default; autonomy is an explicit per-agent choice; step, token and order budgets; circuit breakers |
| Data exfiltration through output | chat markdown is sanitized, images and raw HTML are not rendered, a link names the host it leads to and opens with `noopener noreferrer`; no tool sends text to an address of the model’s choice (a symbol search reaches the fixed market-data hosts) or publishes anything to other users |
| Cost exhaustion | per-user quotas on shared providers, per-run budgets, schedule floors, concurrency caps |
| Hallucinated numbers | data packs and tools are the only numeric sources; outputs are range-checked; the UI shows the data used |
| Cross-tenant access through tools | handlers resolve every id through the same owned loaders as the HTTP API, using the context user |
| Model-specific refusals | a refusal stop is surfaced as such (never retried with rephrasing); for Claude on the official API the gateway opts into server-side fallback models (see `05-llm-gateway.md`) |

## 9. Demo provider

`protocol = demo` requires no key and never leaves the process. Feature code registers small deterministic
responders with it (strategy builder → template selection by keyword; analyst → rule-based reading of the data
pack; copilot → tool-backed canned answers; agent → a simple momentum routine that calls the real tools). It is
the test double for the whole AI stack and makes a fresh install explorable before any key is configured.
