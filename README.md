# SlothQuant

SlothQuant is a self-hosted platform for learning and researching systematic trading, for one person or a group.
It simulates a brokerage on public market data, or on a generated market that works offline.
You can trade by hand, replay the past day by day, write and backtest strategies, and run them as bots.
A language model of your choice can analyse symbols, draft strategies, answer questions and act as a trading agent.
It is one Python process with a web client and an SQLite database (PostgreSQL on request).

> **This is a simulator for education and research. It is not investment advice.** No order is ever sent to a real market, and there
> is no way to connect a broker. Results of a simulation or of a language model say little about future results.

![Dashboard of a replay world with the simulated clock, account value and equity curve](docs/images/dashboard.png)

- [Features](#features) · [Quick start](#quick-start) · [First steps](#first-steps) · [Connect a model](#connect-a-model)
- [Market data](#market-data) · [Simulator rules](#simulator-rules-in-short) · [AI safety](#how-the-ai-features-are-contained) · [Configuration](#configuration)
- [Development](#development) · [Limitations](#limitations) · [Documentation](#documentation) · [Licence](#licence)

## Features

**Paper trading.** Cash and margin accounts; market, limit, stop, stop-limit and trailing-stop orders; brackets; commissions, slippage,
interest, dividends and splits; a ledger that adds up to the cent; a performance page with your trading habits; short factual remarks in the
order ticket, which can be switched off.

**Replay worlds.** A market with its own clock: start in 2008 or 2020, step a day, press play. Nothing in it can see past
the simulated date.

**Strategies and backtests.** Rules in a small, safe expression language with 64 functions; eight templates; costs and fills from the same engine as
paper trading; benchmark comparison; parameter search with a held-out period or as a walk-forward analysis; a count of all tries of a strategy
beside what luck alone would show; bots for stocks after each close and for crypto every day; a screener.

![Walk-forward analysis: the result on unseen data, and how it compares with luck](docs/images/walk-forward.png)

**AI, with your own endpoint.** A copilot that uses the platform's tools, an analyst, a strategy builder and scheduled agents, over any
OpenAI-compatible or Claude-compatible API. An agent can be repeated over the same market, to see how much of its result was chance, and a
scorecard compares the ratings of the analyst with what prices did afterwards. A scripted demo model is built in, so everything can be tried without a key.

![The copilot proposing an order that waits for approval](docs/images/copilot.png)

**For groups.** Separate users, one invitation for a whole class, password resets by an administrator, a shared model with a daily allowance and
its use per user, an opt-in leaderboard, a strategy gallery, an administration area, and an HTTP API with scoped tokens. In a competition everybody
starts with the same cash under the same rules: live, on real history, or on a generated market in which nobody can look ahead.

![Standings of a competition](docs/images/competition.png)

The screenshots show the generated market and the demo model; the guides have more of them.

## Quick start

### On your machine

You need [uv](https://docs.astral.sh/uv/) (it installs Python), Node.js 22.22 or newer, [pnpm](https://pnpm.io/) 10 and `make`.

```bash
make install
make dev
```

Open <http://localhost:5173> and register; on a development server the first user becomes the administrator. To work without
network, or to get the same prices as in the guides:

```bash
SQ_MARKET_DATA_MODE=synthetic make dev
```

To serve the built client and the API together on port 8000:

```bash
make build
cd backend && SQ_STATIC_DIR=../frontend/dist uv run uvicorn app.main:app
```

### With Docker

```bash
cp .env.example .env      # then edit it, see below
make docker-up
```

For a trial on your own machine set `SQ_ENV=dev` and `SQ_REGISTRATION_MODE=open` in `.env`, then open <http://localhost:8000>. Unchanged, the
file selects production mode, which refuses to run without a secret key and a public `https://` address, and in which nobody can register
without an invitation; see [Operations](docs/guide/operations.md).

## First steps

1. **Register**, then create a paper account under **Simulator → Accounts**.
2. **Trade**: place a market order. If the market is closed, it waits for the open.
3. **Replay**: under **Simulator → Worlds** create a replay world and an account in it, buy something and press *Step 1 day*.
4. **Backtest**: under **Strategies → Templates** use the template *SMA crossover* and press *Run backtest*.
5. **Ask the copilot** for the price of a symbol, or to buy ten shares, and approve or reject the proposal.

The dashboard shows these steps too, ticks what you have done, and drops the list once you finish or dismiss it.
[Getting started](docs/guide/getting-started.md) has the same tour with explanations.

## Connect a model

**Settings → Model providers → Add provider.** Choose a preset or enter the details, and press *Test connection*.

| | OpenAI-compatible | Claude-compatible |
|---|---|---|
| Base URL, official | `https://api.openai.com/v1` | `https://api.anthropic.com` |
| Base URL, a hosted gateway | `https://openrouter.ai/api/v1` | `https://openrouter.ai/api` |
| Base URL, a self-hosted server | `http://localhost:11434/v1` (Ollama) | `http://localhost:11434` (Ollama) |
| Key | the key of the endpoint; may be empty for a local server | the same |
| Model | the id used by the endpoint | the same |

What is different with a Claude-compatible endpoint: no sampling parameters such as temperature are sent to current Claude models; a refusal is a
normal answer and is shown as such; and on the official host the service is asked to let another Claude model answer when the chosen
one declines. That *server-side refusal fallback* is on by default there only (not for Haiku models), and can be switched off per provider.

Agents run on the platform's own tool loop with both protocols, not on a vendor's agent service. Servers in a private network, `localhost` included, must be allowed by the operator, for example
`SQ_LLM_ALLOWED_PRIVATE_HOSTS=localhost:11434`. Details, and what is sent to the endpoint: [AI features](docs/guide/ai.md).

## Market data

| Data | Source |
|---|---|
| US stocks and funds: quotes and daily bars | Nasdaq, then Tencent (history since March 2007), then the generated market in `hybrid` mode |
| Intraday chart of the latest session | Nasdaq, then Tencent, then the generated market in `hybrid` mode |
| Indices `^SPX`, `^DJI`, `^IXIC`, `^NDX` (not tradable) | Nasdaq, then Tencent |
| Company profile and key figures | Nasdaq, then Tencent (market value, P/E, 52-week range, volume) |
| Sector, description, annual statements, headlines | Nasdaq only; the page says when they are not available |
| Crypto | Coinbase |
| Risk-free rate | US Treasury |
| `SYN-…` instruments | generated by the server |

`SQ_MARKET_DATA_MODE` chooses how they are used: `auto` (real prices if sources answer at the first start, and from then on for good as soon as an account trades at them), `live`, `hybrid`
(generated data where the sources have none; for demonstrations) or `synthetic` (no network).

An account keeps the kind of prices it was opened with, real or generated, and stands still while the server has the other kind. Without
an answer from the sources prices keep their last value and orders wait. See [Running a server](docs/guide/operations.md#real-and-generated-prices).

- The sources are public web endpoints without a contract. They can be **delayed**, change or refuse to answer. Check their terms for your use.
- Requests are paced per host. The first use of a symbol downloads its history: a chart shows the newest bars after a few seconds, everything that calculates waits up to 20 seconds for the checked history; after that it is stored.
  A first backtest over several new symbols can take a minute or two. The
  instruments of the market overview are loaded in the background after start-up.
- Prices are adjusted for splits and not for dividends; dividends are paid as cash.
- **Generated data is labelled** wherever it appears: a *Synthetic data* badge, the source shown with a quote, and a warning in backtests. Known symbols such
  as `AAPL` get invented prices in synthetic mode.

## Simulator rules in short

- An order fills only on a price that arrived after you submitted it. In a replay, a decision at one close fills at the next open.
- Buys pay the ask plus slippage, sells receive the bid minus slippage, where the source has both.
- When a stop and a target lie inside the same daily bar, the stop is assumed to come first.
- Accounts are valued for the day, and a competition that ends at the bell is settled, at the official closing prices: for real prices about 20 minutes after the close.
- Buying power is checked at submission and again at the fill. Cash accounts can never go negative.
- Margin accounts pay interest and are liquidated below the maintenance requirement.

All rules and defaults: [Simulator](docs/guide/simulator.md).

## How the AI features are contained

- **Permissions**: each feature has a fixed set of tools that act as the signed-in user. No tool runs code or opens a web address.
- **Approval**: the copilot can only propose trades. An agent proposes too, unless its owner sets it to *execute*.
- **Hard limits**: order and position size, leverage, orders per day, daily loss and drawdown are checked by the server before every order of a model.
- **Untrusted text**: headlines and similar text are marked as data for the model, and model output is displayed without images or HTML. This reduces the risk of prompt
  injection and does not remove it, which is why the hard limits do not depend on the model.
- **Keys** are encrypted, never returned, and deleted when the host of a provider changes.

## Configuration

Settings are environment variables, or lines in a file `.env`: in the repository root for Docker, in `backend/` for a server started with
`make dev` or uvicorn. [`.env.example`](.env.example) documents all of them.

| Variable | Default | Meaning |
|---|---|---|
| `SQ_ENV` | `dev` | `production` refuses unsafe settings at start-up |
| `SQ_DATA_DIR` | `data` (in `backend/`) | database and generated key |
| `SQ_SECRET_KEY` | generated in `dev` | encrypts stored model keys; `make secret-key` prints a new one |
| `SQ_PUBLIC_URL` | empty | public `https://` address |
| `SQ_REGISTRATION_MODE` | `open` | `open`, `invite` or `closed` |
| `SQ_ADMIN_USERNAME`, `SQ_ADMIN_PASSWORD` | empty | first administrator; necessary in production |
| `SQ_MARKET_DATA_MODE` | `auto` | see [Market data](#market-data) |
| `SQ_LLM_ALLOWED_PRIVATE_HOSTS` | empty | private model servers that users may connect to |
| `SQ_SYSTEM_LLM_PROTOCOL`, `_BASE_URL`, `_API_KEY`, `_MODEL` | empty | a shared model for all users |
| `SQ_DEMO_LLM_ENABLED` | `true` | the built-in demo model |
| `SQ_OUTBOUND_PROXY`, `SQ_CA_BUNDLE` | empty | proxy and extra certificate authorities |

## Development

```bash
make test     # backend and web client, offline
make lint     # formatting, types, generated files
make e2e      # real-browser journeys on the built client; needs Playwright, see e2e/README.md
```

| Directory | Content |
|---|---|
| [`backend/`](backend/README.md) | API, simulator, quant engine, market data, AI features (Python, FastAPI) |
| [`frontend/`](frontend/README.md) | web client (React, TypeScript, Vite) |
| [`e2e/`](e2e/README.md) | browser journeys and mock model servers |
| `docs/` | guides, design documents, research |
| `ci/` | a GitHub Actions workflow; copy it to `.github/workflows/` to use it. It has not run yet |

## Limitations

**By design:** daily bars for strategies; US stocks, funds and crypto only, in US dollars; no options or futures, no extended hours; one server process. The
simulation does not model market impact, settlement or taxes. Mergers, symbol changes and delistings are not followed.

**Not in this version:** languages other than English, e-mail (so a forgotten password is reset by an administrator, not by the user), a second factor,
a check against breached passwords, stored intraday history, and further data sources (Sina, Kraken, FRED, SEC EDGAR, Nasdaq Trader, vendors with a
key). The full list is in the [design overview](docs/design/00-overview.md#7-deferred-designed-not-part-of-version-1).

**Depends on others:** prices come from public endpoints that can stop answering. Without Nasdaq there are no sectors, statements and headlines, and no
prices before March 2007.

**Not verified:** no feature has been used with a real language model: the adapters were tested against mock servers that follow the documented
protocols, and how far repeated runs of a real agent lie apart is unknown. The CI workflow has not run on GitHub; its commands have been run by hand. At real
prices the simulator has been followed over two trading days so far (23 December 2026 and the short session of the 24th: orders, margin, bots, agents, two competitions).
Nasdaq did not answer on these days; its adapter is tested with recorded answers.

What a single feature cannot do is said in its guide.

## Documentation

| For users | For developers and operators |
|---|---|
| [Getting started](docs/guide/getting-started.md) | [HTTP API](docs/guide/api.md) |
| [Simulator](docs/guide/simulator.md) | [Operations](docs/guide/operations.md) |
| [Strategies, backtests and bots](docs/guide/strategies.md) | [Design documents](docs/design/00-overview.md) |
| [AI features](docs/guide/ai.md) | [Research](docs/research/README.md) |

## Licence

The owner of this repository has not chosen a licence yet. Until there is one, no permission to use, copy or distribute the code is granted
beyond what the law allows. Charts are drawn with TradingView Lightweight Charts™, which has its own licence. The list of common
passwords comes from nobspw and Django; their licences are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
