# Market Data

`app.marketdata` gives the rest of the platform one interface to prices, corporate actions, reference data and
trading calendars (`app/marketdata/api.py`: `MarketData`, `TradingCalendar`). Everything behind it is replaceable:
public sources come and go, so each one is a small adapter and nothing outside the package knows which source
answered. Evidence for every choice below is in `docs/research/01-market-data.md` (live-verified on 2026-12-10);
the Tencent endpoints for as-traded bars were verified on 2026-12-18 and 2026-12-22.

## 1. Principles

1. **Public, keyless sources by default.** The default chain needs no account and no key; the product never
   depends on a keyed vendor (none is implemented in version 1).
2. **Users never fan out to upstream sources.** Browsers and features read the platform's cache. Upstream load
   depends on the number of distinct symbols in use, not on the number of users: one shared, paced poller and
   single-flight fetches per key.
3. **Blocked means blocked.** A 403/451 or challenge page opens a circuit for hours and shows up in the admin
   status page. There is no header rotation, fingerprinting or proxy pool.
4. **Provenance everywhere.** Bars, quotes and actions carry their `source`; quotes carry the market time and the
   instant the platform observed them; delayed sources are labelled as delayed in the UI.
5. **A deterministic synthetic market is a first-class source**: the only source in `synthetic` mode, the labelled
   last resort in `hybrid` mode, the universe of synthetic replay worlds, and the test double in CI.
6. **No look-ahead helpers.** The facade never reads the wall clock on a caller's behalf: callers pass the end
   date (`bars(end=…)`) or the cut-off instant (`news(before=…)`) of *their* world's clock.

## 2. Canonical model

| Topic | Rule |
|---|---|
| Symbols | Upper case, class shares in dot style (`BRK.B`), indices with a caret (`^SPX`, `^IXIC`, `^NDX`, `^DJI`), crypto pairs as `BASE-QUOTE` (`BTC-USD`), synthetic instruments as `SYN-XXXX`. `normalize_symbol` accepts common spellings (`brk-b`, `BRK/B`, `^GSPC`, `btcusd`). Each adapter maps the canonical symbol to its own dialect with a pure function. |
| Asset classes | `equity`, `etf`, `index` (not tradable), `crypto` (24×7 calendar, fractional to 1e-8), `synthetic` |
| Daily bars | **Split-adjusted, not dividend-adjusted** — the basis of live quotes, so charts, indicators, orders and replay all share one price basis. Keyed by session date at 00:00 UTC. The still-forming session is never returned as a bar. |
| Dividends | Separate cash events (`ActionData(kind="dividend")`), credited by the simulator and the backtester on the ex-date. Sources and the store hold the amount **as paid**; `MarketData.actions()` divides it by the ratios of all later splits that are effective today, so that amount × split-adjusted position is the cash really paid. Where a source has no dividend history for a symbol the UI says so instead of silently assuming zero. |
| Splits | Recorded as `ActionData(kind="split")`, new shares per old share. A spin-off is recorded the same way with the factor by which it changed the price basis (GE 2023-01-04: 1.28). A new split rewrites the whole adjusted history upstream; the service detects it (§5), re-downloads the series and tells the simulator to adjust positions and open orders. |
| Quotes | Last price with optional bid/ask, session open/high/low, previous close, volume, `market_state` (`pre`, `regular`, `post`, `closed`) and `delayed`. |
| Calendars | `XNYS` (regular 09:30–16:00 New York, early closes, holidays from a generated data file with a rule-based fallback) and `24x7` (UTC day boundaries). |
| Numbers | Market data is floating point (it feeds NumPy); it becomes `Decimal` at the fill boundary inside the engine, rounded to the price tick against the trader. |

Total-return series (dividend-adjusted) are derived on request from split-adjusted bars and the dividend table
(benchmark comparison, `basis=total` charts); they are never stored and never used for order matching.

## 3. Sources and default chains

| Data | Chain (first healthy source that supports the instrument answers) |
|---|---|
| Daily bars, US stocks and ETFs | Nasdaq chart API (split basis, back to 1990; `historical` endpoint for class shares) → Tencent k-line (raw basis, back to March 2007, adjusted with the split history) → synthetic (hybrid mode only) |
| Quotes | Nasdaq watchlist batch → Tencent batch → synthetic (hybrid) |
| Indices `^SPX`, `^DJI`, `^IXIC`, `^NDX`: quotes and daily bars | Nasdaq (what it has) → Tencent (since March 2007, `^DJI` since 29 May 2009) → synthetic (hybrid) |
| Intraday chart of today | Nasdaq minute line → Tencent minute line → synthetic (hybrid) |
| Search / first-use lookup | local instrument table → Nasdaq autocomplete → Tencent symbol search / quote |
| Dividends | Nasdaq dividend history (Nasdaq listings only) → Tencent k-line annotations (all US listings, back to 2007) |
| Splits | history: Tencent (annotations, and the ratio of its raw and adjusted series); in addition the Nasdaq calendar of recent and announced splits |
| Profile and key figures | Nasdaq company endpoints → Tencent quote line (English name, exchange, market value, P/E, 52-week range, volume) |
| Financials, news | Nasdaq company endpoints |
| Crypto | Coinbase Exchange public REST |
| Risk-free rate | US Treasury daily bill rates (3-month) |
| Synthetic instruments (`SYN-…`) | the synthetic generator only |

The first chain rule has one exception: a source whose last request went unanswered (timeout, connection failure,
HTTP 5xx) is asked after the others for five minutes, so that not every request waits for its timeout.

**Without Nasdaq** (it has not answered since 2026-12-18) quotes, daily and minute charts, indices and key figures come
from Tencent. No source then offers sector, description, annual statements and headlines:
`GET /market/fundamentals/{symbol}` lists them in `missing`, and the symbol page says so in one sentence. Key figures
carry their `source` and `as_of`; figures of two sources are not mixed. Replay worlds withhold them as before.

**Indices** cannot be traded, have no corporate actions and need no split history, so their as-traded bars are stored
as they are.

**Names.** Tencent's search answers with Chinese names for many listings. A search result shows the stored name, else
the English name from the quote line, for which one batch request covers all results that need it. The instruments of
the market overview and the main crypto pairs are listed in `marketdata/reference.py`; using them needs no lookup.

**Generated symbols.** The generator has prices for any text. The search offers the instruments of its catalogue, and a
stand-in for another ticker only when that ticker is typed completely. A stored row of another generated symbol is not
offered: it may be the beginning of a symbol that somebody was typing.

**Why Tencent and not Sina.** Tencent alone gives batch quotes with class shares, as-traded bars, dividends of
NYSE listings and a split history. Sina's raw bars reach further back, but cannot be adjusted without a split table
for that time, and its quote host answers only requests that carry a forged `Referer`; it would add load and no
independence. Its adapter is therefore not part of this version.

Yahoo Finance is deliberately absent: it throttles datacenter addresses for long periods and has no documented
terms for this use. Kraken, FRED, SEC EDGAR and Nasdaq Trader adapters and the optional keyed vendors are
**deferred**: the adapter contract allows for them, version 1 does not ship them and has no
settings for them.

**Modes** (`SQ_MARKET_DATA_MODE`): `auto` (decides between the next two as below), `live` (real prices only),
`synthetic` (generated prices only) and `hybrid` (real prices, and generated ones for symbols without a source; for
demonstrations). Operators can switch off individual sources (`SQ_MARKET_PROVIDERS_DISABLED=tencent`).

**Who decides in `auto`.** An account is only valued and traded at the kind of prices it was opened with
(`03-simulator.md` §1, *The kind of prices*), so the accounts decide first and the network only when they leave it open.
One function, `marketdata/mode.py:decide`, holds the rule; the first line that applies counts:

| Situation | Mode |
|---|---|
| an account in use trades at real prices | `live`, at once and without asking a source |
| an administrator has chosen real prices | `live`, at once |
| an account in use trades at generated prices of real symbols | `synthetic` |
| none of these | the self-test: `live` when a source of quotes and a source of histories answer, otherwise `synthetic` |

In use is an active account in a world that has not ended, except for those of agent trials. Accounts that only hold `SYN-…`
instruments, or never had an order, decide nothing: generated instruments have the same prices in every mode.

**Self-test.** Every source is asked at the same time for the quotes of three well-known symbols and, once some source
has quotes, for a few daily bars; the first quotes and the first bars decide. It fails after eight seconds.

**Sources that answer later.** A server that generates prices in `auto` mode asks the sources again in the background, first after
30 seconds and then with growing pauses of up to 30 minutes. When they pass the self-test:

* Without an account in use on generated prices of real symbols, the mode changes to `live` without a restart. The
  decision is made and applied under the lock on the live world's row that binding an account also takes, so no account can be bound to the
  old kind meanwhile. Cached quotes, instruments and bars of the other kind are dropped, and answers still under way are not
  stored. Clients get the event `market_mode`.
* With such an account, administrators get one notification. *Admin → Market data* (`POST /admin/market/real-prices`)
  makes the change; it holds for all later starts (`worlds.settings.real_prices_chosen` of world 1).

**Silent sources in `live` mode.** The mode never falls back to generated prices. A start that asked nobody asks the
sources for quotes in the background, and again with growing pauses while they are silent. Meanwhile a price keeps its last
value and its time, `sources_answering` in `GET /meta` is `false`, and the simulator waits (`03-simulator.md` §1). Work goes on with
the first answer.

**Start.** The start waits for no source. Rules until the decision, when the self-test makes it:

* A decision that cannot be stored (the database is busy, say) is repeated every two seconds until it can.
* The mode reads `connecting` (`GET /meta`, `GET /health`, the badge in the client). Sign-in and everything without
  market data work; a request that needs a price waits for the decision, so no price is generated or refused on a guess.
* Live matching, bots, playing worlds, competitions, the job queue and the scheduler begin after the decision, loading
  ahead waits for it (`Registry.add_service(begin=...)`). When the setting or the accounts decide there is nothing
  to wait for, and all of it begins with the start.
* The result of the previous self-test is not used meanwhile: the wait is short, and an account that is opened on a wrong
  guess would keep its kind.
* A source that has not answered when the decision falls counts as silent and is asked after the others for five
  minutes, like one that stops answering later. An answer that still arrives takes that back.

## 4. Architecture

```text
MarketDataService (facade: chains, single flight, caches, poller, mode)
 ├─ providers/*      thin adapters: map symbol → build request → parse + validate → value types / typed errors
 ├─ HttpFetcher      the only network path: proxy + CA settings, classification of failures
 ├─ Pacer            token bucket + concurrency limit + circuit breaker per host group, three priorities
 ├─ Store            instruments, bars, coverage, actions, quote snapshots, news, fundamentals (SQL)
 ├─ calendar         XNYS / 24x7 sessions
 └─ synthetic        deterministic generator (integer arithmetic, BLAKE2b counters, versioned)
```

Adapters never pace, retry, cache or fall back. They raise `SymbolNotSupported` (negative-cached, no penalty),
`NoData`, `SchemaChanged`, and the fetcher raises `RateLimited`, `Blocked`, `Unavailable`; the service decides
what happens next. The Tencent adapter keeps the last downloaded daily rows of a few instruments for five minutes,
because one response carries bars, splits and dividends that the service asks for separately.

**Pacing.** Conservative defaults per host group (for example one request per two seconds for Nasdaq, three for
each Tencent host), priorities `interactive > polling > backfill` (backfill only takes a token from a
bucket that is at least half full), a global concurrency cap, jitter on periodic work, and `Retry-After` always
wins. A request takes its token only when it can go out, so requests that queue behind a slow answer do not leave as
a burst, and after three requests that overtook one of a lower priority the oldest of those goes first. First-use
lookups and searches go to the real sources one at a time, and users take turns: one user may have 200 of them
waiting, further ones are answered with 503 `lookup_busy`, and nobody else waits longer for it.
History loaded ahead (below) ranks after backfill: every other waiting request goes first, and it takes the rank of
backfill as soon as somebody asks for the same data.
Circuits: open on rate limiting with exponential cool-down, six hours on a block, half-open probes after
ordinary failures.

**Caching and refresh.**

| Data | Where | Refresh |
|---|---|---|
| Quotes of *hot* symbols (open orders or positions, visible charts) | memory, snapshot in SQL | every live tick (default 15 s) while the market is open; of more than `SQ_MARKET_MAX_HOT_SYMBOLS` (100) those whose turn it is |
| Quotes of *warm* symbols (watchlists) | memory | about once a minute |
| Intraday bars | memory only, 60 s for today and an hour for past days; there is no recorder that builds up an intraday history (deferred) | on request |
| Daily bars | SQL; only the last one is renewed, together with the next or while a price does not follow from it (§5) | first use: backfill of `SQ_MARKET_BACKFILL_YEARS` (20), up to the last session whose prices are settled; afterwards one incremental fetch from twenty minutes after each session close, repeated every 15 minutes until the new bar is published |
| Corporate actions, profile, financials, news | SQL with `fetched_at` | TTLs from minutes (news) to weeks (profile); 20 hours for corporate actions, so that every session close asks again; 15 minutes for key figures from a quote line |
| Risk-free rate | SQL | daily, forward-filled |

A symbol becomes hot or warm through `watch(symbols, tier, ttl)`; interest expires unless renewed, so abandoned
symbols stop costing upstream requests. A live tick asks for at most `SQ_MARKET_MAX_HOT_SYMBOLS` of the hot symbols itself, in turns when there are more
(`03-simulator.md`, *Live cycle*).

**Showing and settling.** A quote serves for `SQ_QUOTE_TTL_SECONDS` (15; 60 before and after the session). After that the
next request has to wait its turn at the source, seconds at times. A page, an order ticket and the acceptance of an order
do not wait for it (`quotes(..., at_once=True)`): up to four times that age they get the quote in memory, and the next one
is fetched behind their back. A fill, the close of a session, the settlement of a competition, the value of
whoever withdraws from one, and a bot do wait.

**Closing prices.** The latest quote at the bell is not the closing price. The closing auction comes after it, seconds or
minutes later, and what delayed sources correct because of it arrives another quarter of an hour later. Real prices of a
session therefore count as *settled* twenty minutes after its close (`SETTLED_AFTER`), by the exchange calendar, so also on
half days. From then on two ways lead to the closing price:

* the daily bar, which no real source is asked for earlier;
* the quotes of a source that rests at the closing price until the market trades again (`closes_after`; Tencent does, Nasdaq
  goes on with the trades after hours). `closing_quotes` returns them in one request for many symbols, and asks such a source also
  when another one delivers the ordinary quotes.

Generated prices are settled at once. Right after the bell every quote from before it is out of date, so the pages show the
last trade of the session within about a minute and a half.

Tencent files the bar of a session only hours later. Until then it is part of a window without an end date and missing from one that
ends on that day, so the adapter leaves the end open whenever it asks for days up to the present one.

**Loading ahead.** After start-up the quotes and the daily history of the overview's instruments, the default benchmark
and the main crypto pairs (`BTC-USD`, `ETH-USD`, `SOL-USD`) are loaded in the background. Start-up does not wait for
it; a user's request waits for at most the one request that is already out. `synthetic` mode and a server without the
poller load nothing ahead. While prices are on their way (the first ones, or new ones for symbols nobody has looked at for
five minutes, so that yesterday's close does not stand beside today's prices), `GET /market/overview` counts them in
`loading`, and the page says so and asks again every three seconds, after a minute without all of them every fifteen. The first use of any other symbol takes as long as its paced downloads:
about 17 seconds for a stock listed since 2007 that comes from Tencent (six requests, three seconds apart).

**The first chart.** A chart needs the last few hundred bars only, so it does not wait for all of that. A source whose
history comes in pages delivers the newest page first (`newest_bars`), then the splits since the first bar of that page,
then the older history; it is the same number of requests in another order, and pages, monthly series and adjusted
days are not asked for twice. `chart_bars` (`GET /market/bars?preliminary=true`) serves the best that is there:

1. the newest page as it came, marked `preliminary` when its prices are as traded: before an unknown split they may be
   on the old price level;
2. the newest page with its splits applied: these values do not change any more;
3. the whole series, which is stored and removes the page from memory.

Until step 3 the answer says `loading`, and the client asks again. The page lives in memory only: it is never stored, and
valuations, fills, indicators, strategies, backtests, the screener, bots, the AI tools
and replay worlds use `bars`, which waits for the whole checked series. Besides charts only the average volume of the liquidity
guard is taken from it, so that the first order in a share does not wait for twenty years of history: from the checked page, or from the
one of step 1 when neither its last twenty closes nor the present price are more than 10% apart from their predecessor, which a split would cause. The
requests of steps 1 and 2 are `interactive` while somebody looks at the chart or waits for that volume, otherwise `backfill`. When the splits cannot be checked, the page stays visible and
marked as preliminary, and the download is tried again after 15 minutes. All readers of a symbol share one download,
and all users who look up the same new symbol share one lookup. Measured on 2026-12-22 with a stock from Tencent
(Nasdaq silent): first bars after 3.5 seconds, checked after 9, complete after 18.5.

**Quote batches.** When a source rejects a batch because of a symbol, the batch is halved until the culprit is found,
and the culprit is not asked for again for a day. When every part is rejected although its symbols are accepted alone,
the source refuses batches: for an hour it is asked for three single symbols per round, those with the oldest quotes
first, and the next source for the rest.

"No data" is remembered per question (source, capability, symbol and query, day or range), so an empty answer to one
caller never hides data from another. Daily history is not asked for before 1980, and a series that has already been
extended once is extended to all there is, so ever earlier start dates cost one more download at most.

## 5. Data hygiene

* Validation before anything is stored: positive prices, `high ≥ max(open, close)`, `low ≤ min(open, close)`, no
  timestamps in the future, tolerant number parsing of vendor strings.
* **Split detection.** Every incremental refresh re-fetches the last ten sessions. If stored closes differ from
  fresh ones by a common ratio, the series is re-downloaded, a `split` action is recorded and `market.split` is
  published so that the simulator multiplies position quantities, divides cost bases, order quantities and
  trigger prices accordingly.
  The ex-date comes from the split history when it explains the ratio; otherwise it is found in what is known of the days
  since the stored series: the day of the first price whose previous close did not follow from the last one, or else the
  session after the last price per old share, and after the last session at whose end the history was still as before
  (the share need not be traded every day). Such a split, and one that is derived from prices (below), has the source
  `inferred`; no calendar can take it back, and the same split reported later under its true date is not recorded a
  second time.
  The last stored close may be off when all before it differ by the ratio: it need not have been the final one yet.
  History that a source rewrites for a split of the running session, or up to seven days ahead of an announced one,
  is recorded under the reported ex-date. When nobody tells of a split that is still to come, the rewritten history is
  put back on the present basis, and the first price per new share tells the day.
  Only a split after the last rewritten session can explain the ratio: two splits of the same ratio within a few days are
  told apart by that.
* **A split that nobody announced** shows at the opening of its ex-date: the sources restate the previous close that
  comes with their quotes. Every quote, a closing price included, is therefore compared with the stored close of the
  session before its own (without one, with the last price seen then), after the known splits and dividends of its
  day. When its previous close does not follow from that and the price has moved along with it, the quote is held
  back: pages, orders and accounts stay at the close of the day before while the split history is asked, every five
  and a half minutes. Tencent notes the actions of the running session on its row, so this takes seconds. When no
  source tells of a split within 15 minutes of the opening, or of the first such price after it, not even when it is
  asked once more at the end, a simple ratio is recorded as one, and any other change (a spin-off) is taken for what
  it is. Simple are the ratios of most splits, whole numbers (above 20 the multiples of five) and 3 to 2, when they
  fit within 1 %: the two closes need not come from one source, and one of them may have been corrected. Halves,
  thirds and quarters of a share have to fit within 0.1 % or the rounding of the prices, because one of them is always
  near. A dividend of the same day counts either way, per old share or per new one. Without this check a stop order
  would fire, a purchase limit would fill and a margin account would be liquidated at a price on another basis than
  the books. When the share was not traded in the session before, its last bar is the close to compare with, provided
  that the sources of daily bars have been asked since. An instrument never splits twice on one day: on the ex-date of
  a known split no other one is derived. When the first price of a day comes without a previous close, the price
  itself is compared: more than 15 % away from the last close it waits in the same way, and after 15 minutes without
  word of a split it has moved. A quote that follows from the last close ends the doubt, so a source that errs in the
  morning and again in the afternoon has the whole wait before it each time.
* **A source may restate only the price** and leave the previous close as it was. Then nothing but the size of the move
  tells of a split. When the price is more than 15 % away from a previous close that follows from the last one, the split
  history is asked, and the price waits for the end of that question, once before the opening and once after it. That
  takes seconds, also when no source answers, and is all that a real crash or leap costs. As long as the price stays
  there, the question is repeated every quarter of an hour until the close. When the split is known, the previous close
  is restated here.
* **The stored close may be the wrong one.** Some hours after the close a source may correct its bar, and in the evening
  it may still show the close of the day before. While a quote does not follow from the last stored close, the last
  bars are therefore compared with their source once more. A share that has halved in a day is not taken for one that
  was split either when only its bar is late: the last price that was given out for that day followed from the close
  before it, and the previous close of the new day follows from that price. When a history is loaded for the first time
  beside such a bar, it is not restated for a split.
* **The row of the day before.** While a share has not traded yet on its ex-date, a source may go on showing the last
  price per old share as if it were of now. When the split is known and the price goes with the old shares, it is
  restated for them.
* **After days without a price** (the server was off, or nobody asked for the symbol) the ex-date may lie in between. The previous
  close of the first quote is then compared with the last bar or price there is. When it is more than 15 % away from it, the quote waits, for 15
  minutes at most, until the split history and the missing daily bars have been asked for. They tell the way from the one price to the other: a
  split, or a market that has moved.
* **The price of a day that is over** may come per new share as well: some sources restate their row of Friday on the
  weekend, or at four in the morning, for a split of Monday. The price that is known of Friday stays then. Without one
  the quote waits for the daily bar of that day, without a limit, because it cannot be told from the first price after
  an unnoticed split. A quote whose previous close is its own price belongs to a source that has moved on to a day on
  which the share has not traded yet, and is taken. When an announced split explains it, a restated price is recognized
  also where the previous close beside it is not restated.
* **After the bell the change may count from the close of the day itself.** What the sources do then could not be
  observed for all of them (`docs/research/01-market-data.md`, open point 4), so both ways are right: a previous close
  that is the close of the day itself is no word of a split. The quote is taken with the previous close that was given
  out during the session, so that the change of the day does not jump. A daily bar alone does not settle that when a
  simple ratio explains the difference, because the server may have been off on an ex-date. The ratio has to fit within
  0.1 % then: what the previous close shows is the move of a day, and that comes within 1 % of a simple ratio more often.
* **A day without a session** has prices, too. The night before a session, that of a Sunday for example, belongs to the
  next trading day, and its trades may come per new share before the ex-date. They are checked like the prices of a day
  that is over.
* **While a price is held back**, `awaits_split(symbol)` names its day. Pages value the symbol at the close before
  that day; no session from that day on is closed at an uncertain price, and no competition is settled with one,
  however long it takes.
* **The books come before the price.** A split is told to the listeners (`add_split_listener`; the simulator is one)
  as soon as it is found on its ex-date or behind a rewritten history, and no price of that day is given out until all
  of them have returned. When one of them fails, the price waits and all are told again with every new price, for 15
  minutes at most. This holds after a restart, and after a failure between storing a split and telling it: with the
  first quote of a day the stored splits of the last ten days, and all since the last stored bar, are looked up once
  more, and those that nobody has told are told then. `splits_told` counts the splits told, so that whoever has read
  holdings first and prices afterwards notices that they do not belong together. `splits_between(start, end)` returns
  the stored splits of all symbols, for those who have to know before the first price arrives, and
  `seen_since(symbol, moment)` says whether a price made since then has been given out, before a restart too.
* **An announced split may still change.** Companies sometimes put an announced reverse split off or change its ratio. A split
  that only the calendar of announced ones has told of counts as long as this calendar lists it: one that was still ahead when
  the calendar was last asked and is missing in its new answer is forgotten. Before the books follow an announced split, on the
  morning of its ex-date, `confirm_split()` asks the calendar once more; a calendar that does not answer changes nothing. What has
  taken effect stays, also when the calendar drops it or corrects its date by a few days later on. A second split of the same ratio
  months after the first is a split of its own.
* **The basis changes at midnight of the ex-date**, New York time, whenever the bars were downloaded: `bars()` serves prices that carry
  exactly the splits with an ex-date up to today, like the dividends of `actions()`. A stored series is on the basis of the day of its last
  refresh; splits that became effective since then are applied when it is read, until the next refresh rewrites it. A history that
  a source rewrites days ahead is put back on the present basis before it is stored, and one that it rewrites late is adjusted here.
* **Which splits a downloaded history carries** cannot be told from the date of the download, because sources rewrite
  it days before an ex-date or hours after it has begun. Its last bar tells: the price of that day is known per share
  of that day, from the quote of the day or from the previous close that a quote of the next session names. A history
  that does not carry an effective split yet is stored with a date from before the ex-date, so that the split is
  applied on reading; when it carries one that is still ahead, it is put back. The stored series is checked in the
  same way when a split becomes known later, before anybody is told of it. When the last bar goes with none of the
  known splits, the split history is asked at once. Older history that is added to a stored series is aligned with it
  by the first ten stored sessions, which are downloaded once more for that.
* **Prices as of a moment.** A replay world must not change its past when a share is split today: its accounts hold a
  number of shares, and prices per new share would divide what they own by the ratio. `prices_as_of(moment)` therefore
  gives bars, volumes and dividends per share *of that moment*: the ratios of all splits that the bars did not carry
  then are taken back. A world uses the moment it was created. Every split notes since when the bars that are given
  out carry it (`corporate_actions.carried_from`): nothing for the normal case, midnight of its ex-date in New York;
  the moment the series was rewritten for one that was told or found later; and *always* for a split that was already
  in the first download. So it does not matter when a source rewrites its history or who tells of the split first: the
  same world shows the same prices on every day. Bars, their basis and the splits are read in one transaction, or the
  last two from memory as long as nobody has begun to change them.
* **History before the backfill.** A request that ends in the past, less than two years after the day the usual
  history begins, loads the time before it: from the start it names, or without one from two years before its end, or
  from further back when it counts more bars than that (indicators and bots look back). A second request that starts
  still earlier gets all there is from 1980 on. The dividends of these years are loaded with them; `Instrument.meta`
  notes from when on they are known.
* **Raw basis.** As-traded bars are divided by the ratios of all later effective splits before they are stored. They
  are refused while no source has delivered the split history, or when it was read before the close of their last
  session: the first bar after an unnoticed split would look like a crash. Dividend-adjusted series are never used
  for bars.
* **Deriving splits.** `raw close / fully adjusted close` changes on ex-dates only. The adapter compares the monthly
  series (two requests for the whole history), then the days of each month whose step ordinary dividends do not
  explain. On a day, an annotated dividend explains its share of the step; an annotated split must show in the step
  or in the traded price; a remaining step of at least 4% that the following sessions confirm is an action the
  vendor does not annotate (all splits before about 2020, all spin-offs). Ratios within 0.5% of a simple split
  ratio are snapped to it.
* A source that delivered the whole split or dividend history of an instrument is asked for the last thirty days
  afterwards (`Instrument.meta`: `split_history`, `split_calendar`, `dividend_history`).
* A dividend that is still ahead counts as long as its source lists it. When the source answers without it, it has been put off or
  given up and is forgotten; otherwise the old day would be paid as well as the new one. What has gone ex stays.
* A quote replaces the cached one only when it is newer; `prev_close` comes from our own bar of the previous session
  when a source does not give it. For instruments that trade around the clock it is the close of the previous UTC day,
  downloaded as a single bar when it is not stored; for the others it stays empty then.
* In `hybrid` mode a generated quote is never served for a symbol that has real bars or had a real quote: the two are
  on different price levels, and orders would fill at the wrong one. While an account holds a symbol or has an order for it, the
  symbol also keeps its kind the other way round: a holding at generated prices stays there when a source has the symbol later
  (`worlds.settings.held_kinds` of world 1, written with every accepted order). The same holds for a generated minute line. A generated quote served before real bars
  arrived is dropped with their arrival and is not restored after a restart.
* In `live` mode a ticker that was only ever a generated stand-in (looked up in `synthetic` mode) is unknown once the
  real sources have answered that they do not have it.
* Headlines without a time of day are stamped with midnight in New York; a replay world shows them from the next day
  on. Daily bars of 24×7 instruments end at 00:00 UTC: in an `XNYS` replay world the bar of the session date is
  visible at the close, a few hours early. Orders decided on it fill at the open of the next session date's bar,
  which is never earlier than the end of the bar they were decided on.

## 6. Synthetic market

A bar is a pure function of `(version, seed, symbol, session index)`: integer arithmetic, BLAKE2b counter-based
randomness, no floating point in the path, so output is bit-exact on every platform and independent of request
order. One market factor shared by all symbols plus beta gives realistic correlations; volatility regimes,
fat-tail shocks and overnight gaps give plausible charts and risk numbers. Minute bars are built top-down so
that they aggregate exactly to the daily bar, and a quote at any instant lies inside its minute bar; quarterly
dividends exercise the cash ledger. The built-in universe uses fictional tickers so synthetic prices can never be
mistaken for real ones; in `synthetic` mode real tickers receive deterministic stand-in data that is labelled
`source = "synthetic"` everywhere.

## 7. Licensing and attribution

The keyless website endpoints are undocumented and carry no redistribution licence. The platform therefore
fetches on demand for its own users at low frequency, caches aggressively, offers no bulk export or public
market-data API, labels every price as possibly delayed and for simulation and education only, shows the source
in tooltips, and leaves the choice of sources (and of licensed vendors for commercial use) to the operator.
