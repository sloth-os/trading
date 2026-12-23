# SlothQuant — Design Overview

> Status: **v1 as built**, reconciled with the code on 2026-12-23. What was designed but is not part of
> version 1 is listed in §7 and marked *deferred* where the companion documents mention it. Companion documents
> in this folder specify each subsystem; `docs/research/` holds the evidence the decisions are based on.

SlothQuant is a self-hosted, multi-user web platform for **AI-assisted quantitative trading on simulated money**:

* a **Stock Market Simulator** — paper accounts with virtual cash that trade against real public market data
  (live world), against a replay of history at any speed (replay worlds), or against deterministic synthetic
  markets (offline / teaching / testing);
* a **quant workbench** — a safe declarative strategy language, backtesting, parameter optimization
  with an out-of-sample check or as a walk-forward analysis, and one-click deployment of a strategy as a rule-based bot on a paper account;
* **AI features on the user's own LLM endpoint** — any OpenAI-compatible (Chat Completions) or
  Claude-compatible (Anthropic Messages) API: natural language → strategy, an AI analyst, a tool-using copilot
  chat, and autonomous LLM trading agents that operate a paper account under hard server-side risk limits;
* **multi-user** — accounts, roles, tenant isolation, a leaderboard, competitions on equal terms, a public strategy gallery.

No real money moves anywhere in the system. There is deliberately no brokerage connectivity in v1.

## 1. Goals and non-goals

| | |
|---|---|
| **G1** | A trustworthy simulator: explicit, documented and tested fill, accounting and margin rules; exact decimal ledgers; identical execution semantics in backtests, replay worlds and bots. |
| **G2** | Useful with **zero configuration**: keyless public data sources, SQLite, a built-in demo LLM provider; one container. |
| **G3** | Provider neutrality for LLMs: both wire protocols are first-class; nothing depends on one vendor. |
| **G4** | AI that is grounded and bounded: numbers come from tools and code, not from the model's memory; every agent action passes server-side validation and risk limits; everything is journaled. |
| **G5** | Multi-tenant safety by construction: every resource is owned, every query is scoped, secrets are encrypted at rest, user-supplied URLs cannot reach internal networks. |
| **G6** | Honest research tooling: look-ahead-free backtests, realistic costs, out-of-sample evaluation, overfitting warnings. |
| **N1** | No live trading with real money, no broker integrations (the order model leaves a seam for one). |
| **N2** | No options, futures, FX or multi-currency accounts; an account trades instruments quoted in its own currency. |
| **N3** | No execution of user- or LLM-authored code. Strategies are data (a declarative spec), never Python. |
| **N4** | Not a market-data vendor: data is fetched on demand from public sources for the operator's own use; providers are pluggable and the operator is responsible for their terms. |
| **N5** | Not investment advice: AI output is labelled as machine-generated, simulated, and educational. |

## 2. System context

```mermaid
flowchart LR
  subgraph Browser
    SPA[React SPA]
  end
  subgraph Server["SlothQuant server (one process + worker pool)"]
    API[REST + SSE API]
    ID[Identity]
    MD[Market data service]
    SIM[Simulator]
    Q[Quant engine]
    LLM[LLM gateway]
    AI[AI features]
    JOBS[Scheduler + job runner]
    DB[(SQLite / Postgres)]
  end
  PUB[(Public market data\nNasdaq · Tencent · US Treasury · Coinbase)]
  OAI[(OpenAI-compatible endpoint)]
  ANT[(Claude-compatible endpoint)]
  SPA <-->|cookie session, CSRF header| API
  API --> ID & MD & SIM & Q & AI
  AI --> LLM --> OAI & ANT
  AI --> MD & SIM & Q
  SIM --> MD
  JOBS --> SIM & AI & Q & MD
  MD --> PUB
  ID & MD & SIM & Q & AI & JOBS --> DB
```

## 3. Architecture in one page

**Modular monolith.** One Python 3.13 FastAPI application, one database, one container. The API serves the
compiled React SPA. CPU-bound work (backtests, optimizations) runs in spawned worker processes; everything else is
asyncio. There is no mandatory broker, cache or queue service. The schema is written to run on Postgres too, but
only SQLite is shipped and tested as a whole (`10-operations.md` §1).

| Package | Responsibility | May depend on |
|---|---|---|
| `app.core` | settings, errors, clock, decimal helpers, crypto, event bus, rate limiting, job primitives | — |
| `app.db` | engine/session management, column types, ORM models (single schema), migrations | core |
| `app.identity` | users, sessions, API tokens, invites, audit log, authorization helpers | core, db |
| `app.marketdata` | provider adapters, pacing, caching, instruments, bars, quotes, news, fundamentals, calendars, synthetic data | core, db |
| `app.engine` | the simulation engine: order validation, bar and quote matching, fills, exact accounting, margin, corporate actions — **pure**, no I/O, no clock | core |
| `app.quant` | expression language, indicators, strategy spec, strategy runner, backtester, metrics, optimizer — **pure**, no I/O | core, engine, marketdata value types |
| `app.sim` | simulator services on top of the engine: accounts, orders, worlds and clocks, the live tick, corporate actions, snapshots, automation slots, the leaderboard, competitions | core, db, engine, marketdata (through the `MarketData` facade) |
| `app.workbench` | quant services with persistence: the strategy library and gallery, backtest and optimization jobs, bots, the screener and the market overview | core, db, quant, sim, marketdata, jobs |
| `app.llm` | provider-neutral LLM wire layer: OpenAI-compatible and Claude-compatible adapters, demo provider, tool loop, structured output, egress guard — **no DB access** | core |
| `app.ai` | provider rows and key storage, usage metering, tools exposed to models, prompts, strategy builder, analyst, copilot, trade proposals, trading agents, trials of agents, outcomes of analyses | llm, marketdata, sim, quant, workbench, identity, db |
| `app.api` | HTTP routers, request/response schemas, SSE | everything above |
| `app.jobs` | primitives for background work: the periodic scheduler with its database lease, the DB-backed job queue, the worker-process helper | core, db |

`engine`, `quant` and `llm` never import `db`. `app.main` assembles the application: each package exposes a
`register(registry)` function that adds its services, job handlers and periodic tasks to the application context
(`PLUGIN_MODULES`), and routers are listed in `app.api.routers`.

### Runtime model

* **Single API process** (uvicorn, one worker) is the supported topology. It owns the in-process event bus
  (feeds SSE), the scheduler loops and the per-account locks. A DB lease (`scheduler_leases`) makes the
  scheduler safe if someone does start several workers, but cross-worker event fan-out is out of scope.
* **Worker processes** (one spawned process per CPU job, bounded) for backtests and optimizations; results
  return to the API process, which persists them.
* **Write discipline**: database transactions never span network or LLM calls. Account mutations happen under
  a per-account lock and a short write transaction (see `01-data-model.md`).

### The three execution contexts share one engine

```mermaid
flowchart TB
  E["app.engine (pure):\nmatch_on_bar · match_on_quote · apply_fill · validate_order · margin"]
  BT["Backtester (quant)\nin-memory, bar-driven"] --> E
  RW["Replay worlds (sim.service)\npersisted, bar-driven, virtual clock"] --> E
  LW["Live world (sim.service)\npersisted, quote-driven, wall clock"] --> E
  SR["StrategyRunner (quant)\nspec → order intents"] --> BT
  SR --> BOT["Strategy bots (deployments)"] --> RW & LW
  AG["LLM agents (ai)"] --> RW & LW
```

A strategy that is backtested, replayed and deployed therefore goes through the same order validation, fill
and accounting code; only the market-data clock differs.

## 4. Key decisions

| # | Decision | Why (short) |
|---|---|---|
| D1 | Python/FastAPI backend, React/TypeScript/Vite SPA, SQLite | Python is the lingua franca of quant work; a single container with an embedded DB satisfies G2. |
| D2 | Strategies are a **declarative JSON spec with a small expression language**, parsed by our own parser and evaluated by a whitelisted vectorized interpreter | N3/G5: no `eval`, no sandbox to escape; LLMs generate constrained JSON far more reliably than free-form code; the same spec drives backtest, replay and bots. |
| D3 | **Exact decimals** (`Decimal`, stored as canonical text) for cash, quantities, fills and cost basis; floats only for market data and analytics | Ledgers must reconcile exactly; portable across SQLite and Postgres. |
| D4 | One pure simulation engine for backtest, replay and live | Backtest/live parity (G1). |
| D5 | **Worlds**: every account lives in a world that owns the clock and the price source: the singleton live world, or a replay world (historical or synthetic) with a virtual clock | Lets users and agents “time travel” without waiting for the market; makes the whole stack testable offline. |
| D6 | All market-data reads accept an `as_of` instant; replay contexts can never see past their clock | Point-in-time correctness for replay and agent evaluation (no peeking). |
| D7 | LLM access through a provider-neutral gateway with two adapters (official `openai` and `anthropic` SDKs), normalized messages plus verbatim provider-native replay, and a deterministic demo provider | G3; correct handling of provider-specific rules (for example Claude’s append-only conversation history and refusal stop reason) without leaking them into features. |
| D8 | Agents own their loop inside the platform (manual tool loop), not a vendor-hosted agent runtime | The loop must work on any compatible endpoint, execute tools against the tenant’s simulator state, and enforce risk limits and budgets between steps. |
| D9 | Hard **server-side risk limits** and optional human approval for every agent order; LLM output is never trusted | G4; prompt-injection resilience. |
| D10 | Cookie sessions (opaque, server-side, `HttpOnly`, `SameSite=Lax`) + CSRF header; Argon2id passwords; per-user encrypted provider keys | Same-origin SPA; revocable sessions; G5. |
| D11 | User-supplied LLM base URLs pass an egress guard (scheme, host, resolved-IP checks, no redirects), with an operator allowlist for local model servers | SSRF defence. |
| D12 | Public data via a **provider chain** with per-host pacing, caching, cooldown on throttling, and a synthetic fallback mode | Public endpoints are rate-limited and unreliable from datacenter IPs. |
| D13 | Server-Sent Events for all push (quotes, orders, agent activity, job progress, chat tokens) | One-directional, proxy-friendly, trivially authenticated by the session cookie. |
| D14 | Integer primary keys internally; authorization by ownership on every query; opaque random tokens only where secrecy matters | Simple, debuggable, LLM-tool friendly; isolation is tested, not obscured. |

## 5. Feature map

| Area | Capabilities |
|---|---|
| Accounts & identity | registration modes (open / invite / closed), invitations for one or many accounts, admin bootstrap, locks after failed sign-ins, password reset by an administrator or from the command line, sessions, API tokens with scopes, profile & preferences, audit log |
| Market | symbol search, instrument pages (candles, volume, indicator overlays), quotes, news, fundamentals, market overview, watchlists, an expression-based screener |
| Simulator | cash and margin paper accounts; market/limit/stop/stop-limit/trailing-stop orders; DAY/GTC/IOC/FOK; fractional and notional orders; long and short; commissions, slippage, margin interest, borrow fees; dividends and splits; positions, P&L, cash ledger, equity curve, performance analytics with trading habits; optional remarks in the order ticket; account reset; accounts keep the kind of prices (real or generated) they were opened with |
| Worlds | live world; replay worlds over history or synthetic data with step / play / pause / speed; point-in-time data |
| Social | global opt-in leaderboard; competitions (generated, historic or live market; public or with a join code; rules on instruments, automation, position size, share price and rank); public strategy gallery with forking |
| Quant | strategy editor (form + spec), templates, validation, backtests with benchmark comparison, optimization (grid/random) with out-of-sample check, walk-forward analysis and overfitting diagnostics, a count of all tries of a strategy, bots (deployments) on the exchange calendar or round the clock |
| AI | LLM provider profiles (both protocols, model discovery, connection test); strategy builder; AI analyst (structured signal + report) with a scorecard of how its ratings turned out; copilot chat with tools and trade proposals; autonomous agents with schedules, budgets, risk limits, journals and run transcripts; trials that repeat an agent over one market; usage metering |
| Admin | users and password resets, invites, registration mode, system-wide LLM providers, quotas and use per user, data-provider health and the kind of prices, jobs, audit log |

## 6. Document map

| Doc | Content |
|---|---|
| `01-data-model.md` | schema, column types, ownership, concurrency rules |
| `02-market-data.md` | providers, pacing, caching, canonical price basis, calendars, synthetic generator |
| `03-simulator.md` | order lifecycle, fill models, accounting, margin, corporate actions, worlds |
| `04-quant.md` | expression language, strategy spec, backtester, metrics, optimizer, bots |
| `05-llm-gateway.md` | normalized model, both adapters, structured output, tool loop, errors, metering, egress guard |
| `06-ai-features.md` | tools, strategy builder, analyst, copilot, agents, safety model |
| `07-api.md` | REST and SSE surface, conventions, errors |
| `08-frontend.md` | information architecture, design system, charts, state management |
| `09-security.md` | threat model, controls, tenant isolation tests |
| `10-operations.md` | configuration, deployment, scheduler, jobs, observability, testing strategy |

## 7. Deferred: designed, not part of version 1

| Item | State |
|---|---|
| Market-data adapters for Sina, Kraken, FRED, SEC EDGAR and Nasdaq Trader; optional keyed vendors (Alpha Vantage, Finnhub, Tiingo, Twelve Data) | not built, and there are no settings for them. Shipped are Nasdaq, Tencent, Coinbase, US Treasury and the synthetic market |
| Intraday bar recorder | not built: intraday bars come from the source's chart of the day and are held in memory only |
| `POST /ai/explain`, stored conversations of the strategy builder, the agent tools `get_market_overview` and `rebalance_to_weights` | not built |
| Internationalization | the interface is English only |
| Administrator action to retire an instrument; staleness mark; mergers, symbol changes and delistings | not built: a position without new data keeps its last price |
| PostgreSQL | portable models and migrations, but no driver in the lockfile; a few tests of concurrent requests have run on it, the full suite has not |
| E-mail: verification of addresses, password reset by the users themselves; a second factor; a check against collections of breached passwords | not built |
| Backtests on the generated market of a competition | not built: backtests use the data of the installation |
