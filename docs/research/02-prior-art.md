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
   activity, compare the result with an index and give the teacher a view of the class. When this was written, competitions here had none of these rules.
   All but the teacher's view have been built since (sections 3 and 8).
4. **No study we read shows that a language model beats the market reliably.** The careful ones find that the advantage disappears with
   longer periods, more symbols, or dates after the model was trained. The public contests were too short and too small to
   prove anything, in either direction (section 4).
5. **One run of a model proves nothing.** The same model with the same prompt trades differently each time. Since this
   report an agent can be repeated over the same market, with the spread shown (sections 7 and 8).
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
  right, and it closed a hole here: an optimization did not count the tries made in earlier ones (section 7, rank 4).
- **More tests against luck.** QuantDinger computes [the probability of backtest overfitting, a block bootstrap and cost stress tests](https://raw.githubusercontent.com/OpenByteInc/QuantDinger/main/README.md)
  beside walk-forward analysis and the Deflated Sharpe ratio [V]. The last two exist here as well.
- **Look for look-ahead by experiment.** freqtrade has a [command](https://www.freqtrade.io/en/stable/lookahead-analysis/) that runs a strategy on cut data and compares the signals [V]. Here the
  language cannot refer to the future, and a test proves it, so users need no such command [I].
- **User-written code is expensive to contain.** QuantDinger runs it in child processes without credentials, under two Linux confinement
  mechanisms, and [refuses to run it](https://raw.githubusercontent.com/OpenByteInc/QuantDinger/main/README.md) when these are not available [V]. That is the price of Python strategies on a shared server. It
  confirms the decision to treat strategies as data (N3 in the [design overview](../design/00-overview.md)) [I].
- **Audit your own claims.** QuantDinger's makers [examined 224 of its own forecasts](https://doi.org/10.5281/zenodo.25245206). The direction was right in 65 % of them, but always
  naming each market's more frequent direction would have been right in 71 %. The direction did not even come from the language model but from a
  threshold on a technical score [V]. The analyst here now has a scorecard with the same yardstick (section 7, rank 3).

## 3. Simulators for learners and groups

| | StockTrak and HowTheMarketWorks | The Stock Market Game (SIFMA Foundation) | TradingView | Alpaca paper account | Interactive Brokers paper account |
|---|---|---|---|---|---|
| For whom | universities (paid) and [schools or anybody (free, with advertising)](https://www.howthemarketworks.com/teachers-guide/stocktrak/) [V] | school teams with a teacher [V] | users of the charting site [V] | developers; [open to anybody by e-mail](https://docs.alpaca.markets/us/docs/paper-trading.md) [V] | [clients with a funded live account](https://www.interactivebrokers.com/support/faq/content/paper-account-60341604) [V] |
| Licence | closed service | closed service | closed service | closed service | closed service |
| Page used | [settings, dated Dec 2020](https://www.stocktrak.com/stock-market-simulations/virtual-trading-product-specs/) [V] | [rules of a 2026 contest](https://www.stockmarketgame.org/document/CHC_2026_Rules.pdf) [V] | [help](https://www.tradingview.com/support/solutions/43000516466-paper-trading-main-functionality/), [contest rules, Feb 2026](https://cn.tradingview.com/the-leap/february-2026-eurex/rules/) [V] | [documentation, July 2026](https://docs.alpaca.markets/us/docs/paper-trading.md) [V] | [limitations](https://www.interactivebrokers.com/support/faq/content/limitations-paper-trading-account-35807733) [V] |
| Prices and fills | real-time bid and ask for US shares; delayed or end-of-day elsewhere | closing price of the day, whole orders only | live chart data | real-time quotes, order size not checked against the market | live data; fills from the best price only |
| Costs | commission by the organizer, 10 dollars by default; interest on cash and loans | 5 dollars a trade, a fee on sales, interest | 1 dollar a futures contract in the contest | none for market impact, delay, regulatory fees, dividends or borrowing | not stated on the pages read |
| Strategy language | none | none | Pine Script for backtests | any program, through the API | any program, through the API |
| Language models | none found | none found | none found for paper trading | none found | none found |

None of these runs on your own server. For a group that wants its own simulator, the choice is between a paid service and a project like
this one [I]. We did not find out what the service costs. Investopedia's simulator, often named first, could not be read: the site refuses automated access.

### Rules that organizers use

| Rule | StockTrak | Stock Market Game contest | TradingView contest | Here |
|---|---|---|---|---|
| Largest position | 25 % by default | 20 % | contracts per product | optional, 5 to 100 % of the equity (built after this report) |
| No very cheap or illiquid shares | from 3 dollars; order up to 200 % of the day's volume | above 5 dollars and 100 million market value | fixed list | from 1 dollar and 10 % of the average volume, on public accounts; optional lowest price for a competition (built after this report) |
| Fixed list of symbols | yes | by type | yes | yes |
| Minimum activity | not found | 10,000 dollars in each of three asset classes | 3 trading days | optional number of filled orders, up to 100 (built after this report) |
| Score | return, optionally the Sharpe ratio | return compared with the S&P 500 | realized profit | return, or the difference to the benchmark since the member joined; both are shown, with drawdown and number of trades (the difference was built after this report) |
| No second try | ? | one team per pupil | no reset, one account | one account per member |
| Reason for each trade | "trading note" required by default | no | no | a note field exists on orders; it cannot be demanded |
| Bots and models | not found | not found | not found | the organizer allows or forbids each |
| Teacher sees all trades | yes | ? | – | **missing** |

Scoring by realized profit, as TradingView does, rewards one big bet. The return against an index, as the Stock Market Game does, rewards
what a beginner should learn [I].

### Does a simulator teach anything?

A [randomized experiment with 704 students](https://download.uni-mainz.de/RePEc/pdf/Discussion_Paper_2603.pdf), of whom 488 finished (working paper, May 2026, not peer-reviewed), says yes [V]. A game of 20 rounds with short lessons raised
financial knowledge two weeks later by 0.25 to 0.30 standard deviations. The same game with short messages during play, about diversification,
overtrading, holding on to losers and following the crowd, raised it by about 0.5. The authors also cite work in which badges and other game elements led to
more, and more random, trading [D]. So the cheap, effective step is a remark at the right moment, not a badge. The order ticket has such remarks now (section 8).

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
| [StockBench](https://arxiv.org/html/2510.02209v2) (2026) [V] | 20 large US shares, 82 trading days after the training date | the summary says most models struggle to beat buy-and-hold; the results section says most do, by a small margin | no trading costs; the paper disagrees with itself |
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
| Users' own keys | [moved out of the server](https://raw.githubusercontent.com/open-webui/open-webui/main/CHANGELOG.md) in 0.13.4 (17 Nov 2026) into an application on the user's computer [V] | per provider: the operator allows [keys entered by users](https://www.librechat.ai/llms.mdx/docs/configuration/dotenv) [V] | the operator holds the vendor keys and hands out replacement keys [I] |
| Storage of keys | on the user's computer [V] | [encrypted in the database](https://www.librechat.ai/llms.mdx/docs/configuration/dotenv) with a key of the operator [V] | in the gateway |
| Shared budget | none found in the pages read | [credits per user](https://www.librechat.ai/llms.mdx/docs/configuration/token_usage) with automatic refill; prices per model [V] | dollars per user, team, key, model or agent session, with several periods, alerts and temporary increases [V] |
| Simulation, strategies, market data | not applicable | not applicable | not applicable |

**Entering an address is the dangerous part.** Until version 0.8.4-rc1, LibreChat accepted internal network addresses as a model endpoint.
Any signed-in user could make the server call machines behind it: [CVE-2026-54033](https://osv.dev/vulnerability/CVE-2026-54033), severity 7.7 of 10 [V]. The platform here has refused
private addresses since its first model code (`backend/app/llm/guard.py`); only the operator can allow one.

**Code from users is the other one.** Open WebUI's own documentation calls the right to add tools ["root-equivalent"](https://docs.openwebui.com/features/authentication-access/rbac/permissions), because tools run Python on the
server [V]. Here models and users have a fixed set of tools.

**What this platform can learn.** A daily allowance in tokens treats a cheap and an expensive model alike. The others count money or
credits with a price per model, and set the expected cost of a running request aside, which limits overspending by parallel requests.
An operator who needs more than the daily allowance today can put LiteLLM in front; its preset exists.

## 6. Comparison with this platform

"Yes" and "no" follow the documentation read for this report; "no" also stands where a description of the features does not mention the point. "?" means that the pages allow no judgement. Walk-forward analysis,
competitions, the administrator's password reset and the wider live data are counted as present here. Cells without a link rest on the pages linked
in sections 2 to 4.

| Feature | Here | QuantConnect | freqtrade | QuantDinger | StockTrak | TradingView | ai-hedge-fund |
|---|---|---|---|---|---|---|---|
| Runs on your own server | yes | engine only | yes | yes | no | no | yes |
| Several users, separated | yes | yes | no | yes | yes | yes | no |
| Free of charge | yes, but no licence chosen yet | limited free tier | yes | yes | no; a sister site is free | paper trading yes | yes, the data service has its own terms |
| Trading by hand in a simulator | yes | no | ? | ? | yes | yes | no |
| Replay of history as a market with a clock | yes, with accounts, orders and models | backtest only | backtest only | backtest only | ? | ? | per market day |
| Generated market for offline use | yes | ? | no | ? | ? | ? | no |
| Same fill rules in backtest and simulator | yes | yes, one engine | ? | ? | not applicable | ? | ? |
| Strategies | rules in a small language | Python, C# | Python | Python | none | Pine Script | written instructions |
| Search with check on unseen data | held-out part, walk-forward, Deflated Sharpe | optimization; walk-forward recommended | parameter search | walk-forward, final holdout, more statistics | none | ? | none |
| Counter for tries | yes, beside the result expected by luck | yes | no | ? | none | ? | none |
| Bars finer than a day for strategies | no | yes, down to ticks | yes | yes | not applicable | yes | no |
| Options, futures, currencies | no | yes | crypto futures | depends on the broker | yes | futures, currencies | no |
| Model as assistant | yes, own endpoint | yes, its own models | no | yes, own endpoint | ? | ? | – |
| Model as trader under fixed limits | yes: size, exposure, daily loss, decline, orders, tokens | paper trading by "Mia" | no | yes, with tokens for outside agents | no | no | approval and off switch |
| Works without any key | yes, with the demo model | not for the assistant | yes | not for AI | not applicable | not applicable | no |
| Competitions | yes | ? | no | no | yes | yes | no |
| Classroom tools | rules for competitions, no view for a teacher | no | no | no | yes: assignments, reports, teams | ? | no |
| Real trading | no, on purpose | yes | yes | yes | no | yes, through brokers | no |

**Ahead**: the replay in which people, bots and models all trade without seeing the future; strategies that cannot harm the server; limits on models that do not
depend on the model; everything usable offline and without a key; one process to operate.

**Behind**: tools for a teacher; asset classes; intraday bars; more statistics against overfitting; age and number of users, which find the errors that tests do not [I].

## 7. What to build next

Ordered by benefit for the effort. Effort is relative to this code base: *small* means one package and a form, *medium* several packages, *large* a new
subsystem. All judgements in this table are [I]; the reasons are in the sections named.

| Rank | Gap | Benefit | Effort | Recommendation |
|---:|---|---|---|---|
| 1 | **Repeat an agent and show the spread.** Run the same agent several times over the same replay, each in its own account. Show the median and the range beside the index and a simple rule-based bot | Turns a misleading single curve into evidence; none of the products read here offers it. A second model or prompt can then be compared fairly (section 4) | medium: worlds, accounts and the queue exist; costs tokens, so the number of runs needs a limit and an estimate | **built** (section 8) |
| 2 | **Classroom rules for competitions**: largest position, lowest share price, minimum number of trades, score as return above the index | Every organizer studied uses them; without a position limit one lucky bet wins (section 3) | small: all orders pass one function (`competition_rules.py`) and accounts already have a benchmark | **built** (section 8) |
| 3 | **A scorecard for the analyst**: what the price did after each rating, against the index and against always naming the more frequent direction | Tells users whether the ratings and the "confidence" mean anything (QuantDinger's audit, section 2) | small to medium: a daily task and one page; needs months of reports to say something | **built** (section 8) |
| 4 | **Count the tries** per strategy across backtests and optimizations, and show the number in the report | Closes a stated hole in the overfitting warnings (section 2) | small: backtests are stored with their strategy | **built** (section 8) |
| 5 | **Remarks at the right moment** in the order ticket and the report: one position too large, many trades and their cost, winners sold and losers kept | The best supported idea in this report: about twice the learning effect in a controlled experiment (section 3) | small to medium; must be quiet and possible to switch off | **built** (section 8) |
| 6 | **Training date of a model** as a field of the provider; replays are marked "known to the model" or "after its training" | Makes the warning precise and shows which replays count (section 4) | small; the date has to be entered by hand, since the protocols do not report it | **built** (section 8) |
| 7 | **Groups with a leader** who sees members' trades and notes, and can export them | Necessary for real use in a class; a trade note exists already | medium to large: a new role touches every access rule, and privacy needs care | **maybe later**, when a teacher asks |
| 8 | **Model budgets in money**, per month and per group, with a price per model | Fairer than tokens on a shared provider (section 5) | medium; prices change and must be maintained | **maybe later**; LiteLLM in front does it today |
| 9 | **Options, futures and intraday strategies** | Asked for by experienced users | large; no dependable free source of such data was found for this version, and options need a new engine | **deliberately not** now: poor data would harm the platform's main promise, credible fills |
| 10 | **User-written Python and real brokers** | Unlimited strategies; use with real money | large, and permanent work on security, law and support | **deliberately not**: both would end what makes the platform safe for groups (N1 and N3 of the [design overview](../design/00-overview.md)) |

**Considered and rejected: disguising history** by hiding names and dates from a model. It looks attractive, and one study uses such data. But hiding was
shown to [fail](https://arxiv.org/abs/2504.14765): models rebuild names and dates from little context [V]. A disguise would give false confidence. Rank 6 is the honest alternative.

One decision costs nothing and matters more than any row above: **choose a licence**. All open-source projects in this report have one. Without it nobody else may use or improve this platform.

## 8. What changed in the platform because of this report

| Lesson | Change |
|---|---|
| One run is one sample, and a gain needs a comparison | The notice in the form of an agent for a replay world and on the agent's page now says so; the [AI guide](../guide/ai.md#agents) explains why. *Repeat and compare* runs an agent 2 to 10 times over the same market, on separate hidden accounts, and shows median and range beside the benchmark, the agent's own symbols in equal parts and a strategy ([AI features](../design/06-ai-features.md#trials-an-agent-repeated-over-one-market)). Two trials over the same market can be laid over each other |
| Organizers limit positions, demand activity and compare with an index | A competition can have a largest position, a lowest share price, a minimum number of trades and a ranking by the difference to the benchmark; the standings always show the difference ([simulator](../design/03-simulator.md#competitions)) |
| Short messages during play teach more than the game alone, badges do harm | One factual remark at a time in the order ticket, possible to switch off, and a section *Habits* on the performance page; no game elements ([simulator](../design/03-simulator.md#9-remarks-and-habits)). Whether they help the users of this platform has not been measured |
| Telling a model to forget does not help; a period after its training does | One sentence in the same guide. A provider has a field for the month its model was trained up to, and agents, runs and trials say whether the period was known to the model; a generated market is unknown to all |
| A forecast is worth something only if it beats always naming the more frequent direction | The platform records the return after 5, 21 and 63 sessions of every analysis. A *Scorecard* shows it per rating and per band of confidence, beside the benchmark and that simple forecast ([AI features](../design/06-ai-features.md#scorecard-how-the-ratings-turned-out)). It needs months of live analyses before it says something |
| The number of tries belongs beside the result | Every report counts the backtests and parameter sets of its strategy, deleted reports included, and shows the Sharpe ratio that the best of so many worthless tries would reach. The Deflated Sharpe Ratio uses the same count ([quant](../design/04-quant.md#counting-the-tries)). Instead of QuantConnect's fixed limits of 30 and 70 the yardstick follows from the number of tries and days |

No default of the limits for agents was changed. The present ones agree with the evidence: agents *propose* until their owner decides otherwise, borrowing and short selling are
off for them, and daily loss, decline and number of orders are limited. The minimum interval of five minutes for a live agent is generous.
Frequent trading was one of the ways in which model strategies [lost money](https://arxiv.org/html/2505.07078v5) [V], but the limit of 20 orders a day already contains it [I].

## 9. What could not be verified

- **Investopedia's simulator** and **thinkorswim paperMoney**: both sites refused automated access. They are left out rather than described from memory.
- **nof1's own results page** did not answer. The contest figures come from news sites and a vendor's blog, which disagree in details.
- **Prices** of StockTrak and the paid tiers of QuantConnect were not looked up.
- The StockTrak settings page is six years old. Its current settings may differ.
- **Fill rules of TradingView's paper account** are not stated on the help pages read. Those of ai-hedge-fund were not looked up in its code.
- Most studies are preprints, many by people with an interest in the outcome. The section names the interest where it was visible.
- "None found" means not found in the pages read; it is not proof that a feature does not exist.
