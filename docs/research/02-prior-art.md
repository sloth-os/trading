# Prior art: comparable products, projects and studies

Date of all look-ups: 2026-12-22. The question: what do comparable products do, where is this platform ahead, where behind, and what is
worth building next?

Marks: **[V]** read on the linked page, **[D]** known from a secondary source only, **[I]** a conclusion of this report. In a table a
link in the first column covers the whole row, unless a cell has its own. A few representatives were chosen for each group; this is
not a catalogue. Nothing was installed or tried out: the comparison rests on documentation, source files, release lists and papers.

## 1. Findings

1. **No product was found that combines the parts this platform combines** [I]: one server for a group, a simulated broker, a market that
   replays history without showing the future, strategies as rules instead of code, and language models under limits that the server enforces.
   Each part exists elsewhere, often in a better form.
2. **The nearest neighbour is QuantDinger**, an open-source, self-hosted, multi-user platform with AI research and backtests. It has
   more markets, more statistics and real brokers. It runs user-written Python and needs a database server, a message broker and
   two caches. This platform has no user code to contain, needs one process, and has the replay of history that learners profit from (section 2).
3. **Behind the education simulators in classroom rules.** They limit the size of a position, forbid very cheap shares, demand a minimum of
   activity, compare the result with an index and give the teacher a view of the class. Here competitions exist, but not these rules (section 3).
4. **No study we read shows that a language model beats the market reliably.** The careful ones find that the advantage disappears with
   longer periods, more symbols, or dates after the model was trained. The public contests were too short and too small to
   prove anything, in either direction (section 4).
5. **One run of a model proves nothing.** The same model with the same prompt trades differently each time. This platform shows one run and one
   curve. Repeating a run and showing the spread is the most valuable thing to build next (section 7, rank 1).
6. **The way model keys are handled here is sound.** A widely used chat application had to publish a security notice in June 2026 because it let
   users enter internal network addresses as a model endpoint. This platform refused them from its first version (section 5).

## 2. Open-source research, backtest and trading platforms

| | LEAN / QuantConnect | freqtrade | NautilusTrader | QuantDinger |
|---|---|---|---|---|
| What it is | trading engine, and a commercial cloud around it | bot for crypto trading | event-driven engine for backtest and live trading | web platform: AI research, Python strategies, backtest, paper and live trading |
| Licence | [Apache 2.0](https://raw.githubusercontent.com/QuantConnect/Lean/master/LICENSE) [V] | [GPL 3](https://raw.githubusercontent.com/freqtrade/freqtrade/stable/LICENSE) [V] | [LGPL 3](https://raw.githubusercontent.com/nautechsystems/nautilus_trader/master/README.md) [V] | [Apache 2.0](https://raw.githubusercontent.com/OpenByteInc/QuantDinger/main/README.md) [V] |
| Last release | [2.5.18356](https://www.nuget.org/packages/quantconnect.lean), 21 Dec 2026 [V] | [2026.11](https://pypi.org/project/freqtrade/), 30 Nov 2026 [V] | [1.231.0](https://pypi.org/project/nautilus_trader/), 2 Aug 2026; [2.0.0rc11](https://raw.githubusercontent.com/nautechsystems/nautilus_trader/master/RELEASES.md), 14 Dec 2026 [V] | [7.1.7](https://github.com/OpenByteInc/QuantDinger/releases), 21 Dec 2026 [V] |
| Users | [organizations with members](https://www.quantconnect.com/docs/v2/cloud-platform/organizations/tier-features.md) in the cloud [V]; the engine alone has none [I] | one operator with a [login](https://www.freqtrade.io/en/stable/freq-ui/) per bot [I] | none, it is a library [I] | [accounts with four roles](https://raw.githubusercontent.com/OpenByteInc/QuantDinger/main/docs/deployment/MULTI_USER_SETUP.md): viewer, user, manager, admin [V] |
| Data | own [data market](https://www.quantconnect.com/docs/v2/lean-cli/datasets/quantconnect.md); a local engine needs local data [V] | [downloaded from the exchange](https://www.freqtrade.io/en/stable/) [V] | brought by the user; adapters for venues [V] | several providers, configured by the operator [V] |
| Strategy language | Python or C# | Python | Python or Rust | Python |
| Language models | [assistant "Mia"](https://www.quantconnect.com/docs/v2/ai-assistance/predefined-agents/mia.md) in the cloud, with its own models [V] | none; [FreqAI](https://www.freqtrade.io/en/stable/freqai/) trains classic prediction models [V] | none found | own keys: OpenRouter, OpenAI-compatible, Google, DeepSeek, Grok, MiniMax, custom [V] |

Maintenance is not a given in this field: [backtrader](https://pypi.org/project/backtrader/), still recommended in many tutorials [I], had its last release
in April 2023 [V].

### How they fill simulated orders

| Project | Rule | Marks |
|---|---|---|
| QuantConnect paper trading | [Market orders fill at once and completely, at bid or ask; the default has no slippage](https://www.quantconnect.com/docs/v2/cloud-platform/live-trading/brokerages/quantconnect-paper-trading). Commission by default. An order against old data [waits or is marked](https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/trade-fills/key-concepts) | [V] |
| freqtrade | [At the requested price without slippage](https://www.freqtrade.io/en/stable/backtesting/) if the candle contains it; for the stop-loss the low is assumed to come before the high | [V] |
| NautilusTrader | [Eleven models](https://nautilustrader.io/docs/latest/concepts/backtesting/fill-models/), from the best price to partial fills by size; the default fills a touched limit and adds no slippage | [V] |
| QuantDinger | [Decision at the close, fill at the next open](https://raw.githubusercontent.com/OpenByteInc/QuantDinger/main/docs/trading/STRATEGY_DEV_GUIDE.md); commission, slippage, lot size and a liquidity cap are accounted for | [V] |
| This platform | Decision at the close, fill at the next open; 1 basis point of slippage by default; the worse case when a bar is ambiguous; the same code in backtest, replay and live | [simulator guide](../guide/simulator.md) |

The defaults here are at least as careful as theirs. What is missing is price impact: a large order pays the same price as a small one.
The share of a bar's volume can be capped, but the cap is off by default [I].

### What this platform can learn

- **Count the tries.** QuantConnect shows a gauge with the [number of backtests, parameters and hours](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/research-guide.md)
  spent on a project. It calls up to 30 backtests "likely not overfit" and more than 70 "probably overfitting" [V]. The numbers are rules of thumb. The idea is
  right, and it closes a hole that the guide here admits: an optimization cannot count the tries made in earlier ones.
- **More tests against luck.** QuantDinger computes [the probability of backtest overfitting, a block bootstrap and cost stress tests](https://raw.githubusercontent.com/OpenByteInc/QuantDinger/main/README.md)
  beside walk-forward analysis and the Deflated Sharpe ratio [V]. The last two exist here as well.
- **Look for look-ahead by experiment.** freqtrade has a [command](https://www.freqtrade.io/en/stable/lookahead-analysis/) that runs a strategy on cut data and compares the signals [V]. Here the
  language cannot refer to the future, and a test proves it, so users need no such command [I].
- **User-written code is expensive to contain.** QuantDinger runs it in child processes without credentials, under two Linux confinement
  mechanisms, and [refuses to run it](https://raw.githubusercontent.com/OpenByteInc/QuantDinger/main/README.md) when these are not available [V]. That is the price of Python strategies on a shared server. It
  confirms the decision to treat strategies as data (N3 in the [design overview](../design/00-overview.md)) [I].
- **Audit your own claims.** QuantDinger's makers [examined 224 of its own forecasts](https://doi.org/10.5281/zenodo.25245206). The direction was right in 65 % of them, but always
  naming each market's more frequent direction would have been right in 71 %. The direction did not even come from the language model but from a
  threshold on a technical score [V]. The analyst here keeps no record of how its ratings turned out (section 7, rank 3).

## 3. Simulators for learners and groups

| | StockTrak and HowTheMarketWorks | The Stock Market Game (SIFMA Foundation) | TradingView | Alpaca paper account | Interactive Brokers paper account |
|---|---|---|---|---|---|
| For whom | universities (paid) and [schools or anybody (free, with advertising)](https://www.howthemarketworks.com/teachers-guide/stocktrak/) [V] | school teams with a teacher [V] | users of the charting site [V] | developers; [open to anybody by e-mail](https://docs.alpaca.markets/us/docs/paper-trading.md) [V] | [clients with a funded live account](https://www.interactivebrokers.com/support/faq/content/paper-account-60341604) [V] |
| Licence | closed service | closed service | closed service | closed service | closed service |
| Page used | [settings, dated Dec 2020](https://www.stocktrak.com/stock-market-simulations/virtual-trading-product-specs/) [V] | [rules of a 2026 contest](https://www.stockmarketgame.org/document/CHC_2026_Rules.pdf) [V] | [help](https://www.tradingview.com/support/solutions/43000516466-paper-trading-main-functionality/), [contest rules, Feb 2026](https://cn.tradingview.com/the-leap/february-2026-eurex/rules/) [V] | [documentation, July 2026](https://docs.alpaca.markets/us/docs/paper-trading.md) [V] | [limitations](https://www.interactivebrokers.com/support/faq/content/limitations-paper-trading-account-35807733) [V] |
| Prices and fills | real-time bid and ask for US shares; delayed or end-of-day elsewhere | closing price of the day, whole orders only | live chart data | real-time quotes, order size not checked against the market | live data; fills from the best price only |
| Costs | commission by the organizer, 10 dollars by default; interest on cash and loans | 5 dollars a trade, a fee on sales, interest | 1 dollar a futures contract in the contest | none for market impact, delay, regulatory fees, dividends or borrowing | like the account |
| Strategy language | none | none | Pine Script for backtests | any program, through the API | any program, through the API |
| Language models | none found | none found | none found for paper trading | none found | none found |

None of these runs on your own server. For a group that wants its own simulator, the choice is between a paid service and a project like
this one [I]. We did not find out what the service costs. Investopedia's simulator, often named first, could not be read: the site refuses automated access.

### Rules that organizers use

| Rule | StockTrak | Stock Market Game contest | TradingView contest | Here |
|---|---|---|---|---|
| Largest position | 25 % by default | 20 % | contracts per product | **missing** (agents have a limit, people do not) |
| No very cheap or illiquid shares | from 3 dollars; order up to 200 % of the day's volume | above 5 dollars and 100 million market value | fixed list | from 1 dollar and 10 % of the average volume, on public accounts |
| Fixed list of symbols | yes | by type | yes | yes |
| Minimum activity | not found | 10,000 dollars in each of three asset classes | 3 trading days | **missing** |
| Score | return, optionally the Sharpe ratio | return compared with the S&P 500 | realized profit | return; drawdown and number of trades beside it |
| No second try | organizer's choice | one team per pupil | no reset, one account | one account per member |
| Reason for each trade | "trading note" required by default | no | no | a note field exists on orders; it cannot be demanded |
| Bots and models | not found | not found | not found | the organizer allows or forbids each |
| Teacher sees all trades | yes | by team | – | **missing** |

Scoring by realized profit, as TradingView does, rewards one big bet. The return against an index, as the Stock Market Game does, rewards
what a beginner should learn [I].

### Does a simulator teach anything?

A [randomized experiment with 704 students](https://download.uni-mainz.de/RePEc/pdf/Discussion_Paper_2603.pdf) (working paper, May 2026, not peer-reviewed) says yes [V]. A game of 20 rounds with short lessons raised
financial knowledge two weeks later by 0.25 to 0.30 standard deviations. The same game with short messages during play, about diversification,
overtrading, holding on to losers and following the crowd, raised it by about 0.5. The authors also cite work in which badges and other game elements led to
more, and more random, trading [D]. So the cheap, effective step is a remark at the right moment, not a badge.

## 4. Language models that analyse or trade

### Open-source projects

| | TradingAgents | ai-hedge-fund | QuantDinger |
|---|---|---|---|
| What it is | was a team of model roles that debate and decide; since version 1.0 (24 Nov 2026) a [research assistant for the terminal](https://raw.githubusercontent.com/TauricResearch/TradingAgents/main/README.md) that "does not place trades" [V] | [proof of concept](https://raw.githubusercontent.com/virattt/ai-hedge-fund/HEAD/README.md): model "investors" run a fund with fake money [V] | see section 2 |
| Licence, last release | Apache 2.0; [1.0.3](https://raw.githubusercontent.com/TauricResearch/TradingAgents/main/CHANGELOG.md), 13 Dec 2026 [V] | MIT [V]; no release on its [project page](https://github.com/virattt/ai-hedge-fund) [V] | Apache 2.0; 7.1.7, 21 Dec 2026 [V] |
| Users | one person per computer [I] | one person per computer [I] | accounts with roles [V] |
| Data | the maker's service, with a key [V] | a paid data service, with a key [V] | several providers [V] |
| Simulated fills | none any more | paper ledger and backtest; fill rule not documented on the page read | next open |
| Models | own keys, the maker's model, or self-hosted [V] | own keys of seven vendors [V] | own keys [V] |
| Limits on the model | time, tokens and steps per question [V] | a person approves the decision of a run; an off switch [V] | [paper only by default](https://raw.githubusercontent.com/OpenByteInc/QuantDinger/main/README.md) for agents; an optional model filter can stop an entry but never an exit; fixed checks decide [V] |

It is telling that the best-known project of this kind gave up deciding on trades and now does research with a source for every figure [I]. Two of its
habits are worth copying: every number names its source, and an answer that reaches its budget says what is missing.

### Public contests

Alpha Arena, run by the company nof1, gave six models 10,000 dollars each to trade crypto futures from 18 October to 3 November 2025.
[Two ended with a gain and four with a loss](https://forklog.com/en/four-out-of-six-ai-models-suffer-losses-in-trading-tournament/) [D]; together
they lost [28 %](https://thortradecopier.com/blog/can-chatgpt-trade-for-you) [D]. The reports disagree on the size of the four losses. The second round, on US shares, ran for two weeks.
Its winner was [up 12 % on average](https://www.gncrypto.news/news/mystery-model-alpha-arena-season-1-5-winner/) [D], but only [6 of 32 accounts](https://thortradecopier.com/blog/can-chatgpt-trade-for-you) ended with a gain, and the winner of the first round
lost in all four contests of the second [D].

What this shows: models with leverage and without outside limits can lose most of an account within weeks. What it does not show: which model is better. Two weeks, one run per
setting and high leverage measure luck above all. Two or more winners among six is what [six coin flips give 89 % of the time](https://thortradecopier.com/blog/can-chatgpt-trade-for-you) [D].

### Studies

| Study | Set-up | Result | Read it with care because |
|---|---|---|---|
| [TradingAgents](https://arxiv.org/html/2412.20138) (2024) [V] | 3 months, 3 shares reported | at least 23 % return, far ahead of simple rules | very short; the authors themselves call the Sharpe ratio exceptionally high |
| [FINSABER](https://arxiv.org/html/2505.07078v5) (2026) [V] | published model strategies, two decades, more than 100 symbols | the advantage "vanishes"; too careful in rising markets, too bold in falling ones; larger models are not reliably better | tests strategies from papers, not today's agents |
| [Profit Mirage](https://arxiv.org/html/2510.07920v1) (2025) [V] | five published agents before and after the model's release | returns fall by 50 to 72 % afterwards; "almost every" agent then fails to beat a random baseline | the authors offer their own remedy |
| [The Memorization Problem](https://arxiv.org/abs/2504.14765) (2025) [V] | asks models for past prices and economic figures | exact recall before the training date, none after; telling the model to ignore what it knows does not help, and hiding names and dates fails too | – |
| [StockBench](https://arxiv.org/html/2510.02209v2) (2026) [V] | 20 large US shares, 82 trading days after the training date | the summary says most models struggle to beat buy-and-hold; the results section says most do, by about two points | no trading costs; the paper disagrees with itself |
| [LiveTradeBench](https://arxiv.org/html/2511.03628v1) (2025) [V] | 21 models, 50 days live | success in one market does not carry over to another; general ability does not predict it | no trading costs |
| [AI-Trader](https://arxiv.org/html/2512.10971v1) (2025) [V] | 6 models, about five weeks live | in US shares some beat the index (9.6 % against 1.9 %), in Chinese shares none did | five weeks |
| [Agent Market Arena](https://arxiv.org/html/2510.11695v2) (2025) [V] | 4 agent designs with 5 models, two months live | the design of the agent matters more than the model; claims an advantage over buy-and-hold | few symbols, two months |
| [AlphaForgeBench](https://arxiv.org/html/2602.18481v2) (2026) [V] | models decide directly, or write a strategy that then runs by rule | direct decisions differ strongly from run to run, even at temperature 0; written strategies are stable | the stability is in the behaviour, not in the profit |
| [Agents on disguised futures data](https://arxiv.org/html/2611.37177v1) (Nov 2026) [V] | ten prompts, repeated runs, plus 91 agents of contest participants | the choice of model explains less than half of the variation in 7 of 10 prompts; 39 of 162 runs claimed a much better score than they had | by the operator of the contest platform |

A [review of the field](https://arxiv.org/html/2606.08285) (version of October 2026) adds that execution rules "remain weakly standardized", which limits comparison. Its authors hold
back their counts until these are validated [V].

### What follows from this

1. **A replay of a period the model knows is worthless as evidence.** Prompts and disguises do not repair it. What remains is the
   live market, a generated market, or a period that begins after the model was trained.
2. **One run is one draw.** Only repetition shows whether two models, or two prompts, really differ.
3. **A comparison is needed every time.** Without the index and trading costs, a gain in a rising market looks like skill.
4. **The safest use of a model is to write rules, not to trade.** It decides once, and everything after that can be tested and repeated. This
   platform's strategy builder works that way.
5. **Never take a model's word for its result.** Here all performance figures are computed by the server.

## 5. Self-hosted applications with "bring your own" model endpoints

| | Open WebUI | LibreChat | LiteLLM proxy |
|---|---|---|---|
| What it is | chat interface for groups | chat interface for groups | gateway that puts one address in front of many models |
| Licence | [permissive with a branding clause](https://docs.openwebui.com/license.md): above 50 users the name must stay [V] | [MIT](https://raw.githubusercontent.com/danny-avila/LibreChat/main/LICENSE) [V] | [MIT, except the enterprise directory](https://raw.githubusercontent.com/BerriAI/litellm/main/LICENSE) [V] |
| Last release | [0.14.3](https://pypi.org/project/open-webui/), 18 Dec 2026 [V] | [0.8.9](https://github.com/danny-avila/LibreChat/releases), 17 Nov, labelled a pre-release [V] | [1.114.2](https://pypi.org/project/litellm/), 19 Dec 2026 [V] |
| Users | [groups; rights add up](https://docs.openwebui.com/features/authentication-access/rbac/permissions) [V] | accounts [V] | [organizations, teams, members, keys](https://docs.litellm.ai/docs/proxy/budgets.md) [V] |
| Users' own keys | [moved out of the server](https://raw.githubusercontent.com/open-webui/open-webui/main/CHANGELOG.md) in 0.13.4 (17 Nov 2026) into an application on the user's computer [V] | per provider: the operator allows [keys entered by users](https://www.librechat.ai/llms.mdx/docs/configuration/dotenv) [V] | the operator holds the vendor keys and hands out replacement keys [V] |
| Storage of keys | on the user's computer [V] | [encrypted in the database](https://www.librechat.ai/llms.mdx/docs/configuration/dotenv) with a key of the operator [V] | in the gateway |
| Shared budget | none found in the pages read | [credits per user](https://www.librechat.ai/llms.mdx/docs/configuration/token_usage) with automatic refill; prices per model [V] | dollars per user, team, key, model or agent session, with several periods, alerts and temporary increases [V] |
| Simulation, strategies, market data | not applicable | not applicable | not applicable |

**Entering an address is the dangerous part.** Until version 0.8.4-rc1, LibreChat accepted internal network addresses as a model endpoint.
Any signed-in user could make the server call machines behind it: [CVE-2026-54033](https://osv.dev/vulnerability/CVE-2026-54033), severity 7.7 of 10 [V]. The platform here has refused
private addresses since its first model code (`backend/app/llm/guard.py`); only the operator can allow one.

**Code from users is the other one.** Open WebUI's own documentation calls the right to add tools ["root-equivalent"](https://docs.openwebui.com/features/authentication-access/rbac/permissions), because tools run Python on the
server [V]. Here models and users have a fixed set of tools.

**What this platform can learn.** A daily allowance in tokens treats a cheap and an expensive model alike. The others count money or
credits with a price per model, and reserve the expected cost of a running request so that parallel requests cannot overspend together.
An operator who needs more than the daily allowance today can put LiteLLM in front; its preset exists.

