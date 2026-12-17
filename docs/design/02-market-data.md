# Market Data

`app.marketdata` gives the rest of the platform one interface to prices, corporate actions, reference data and
trading calendars (`app/marketdata/api.py`: `MarketData`, `TradingCalendar`). Everything behind it is replaceable:
public sources come and go, so each one is a small adapter and nothing outside the package knows which source
answered. Evidence for every choice below is in `docs/research/01-market-data.md` (live-verified on 2026-12-10).

## 1. Principles

1. **Public, keyless sources by default.** The default chain needs no account and no key. Optional keyed vendors
   are an operator decision; the product never depends on one.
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
| Dividends | Separate cash events (`ActionData(kind="dividend")`), credited by the simulator and the backtester on the ex-date. Where a source has no dividend history for a symbol the UI says so instead of silently assuming zero. |
| Splits | Recorded as `ActionData(kind="split")`. A new split rewrites the whole adjusted history upstream; the service detects it (§5), re-downloads the series and tells the simulator to adjust positions and open orders. |
| Quotes | Last price with optional bid/ask, session open/high/low, previous close, volume, `market_state` (`pre`, `regular`, `post`, `closed`) and `delayed`. |
| Calendars | `XNYS` (regular 09:30–16:00 New York, early closes, holidays from a generated data file with a rule-based fallback) and `24x7` (UTC day boundaries). |
| Numbers | Market data is floating point (it feeds NumPy); it becomes `Decimal` at the fill boundary inside the engine, rounded to the price tick against the trader. |

Total-return series (dividend-adjusted) are derived on request from split-adjusted bars and the dividend table
(benchmark comparison, `basis=total` charts); they are never stored and never used for order matching.

## 3. Sources and default chains

| Data | Chain (first healthy source that supports the instrument answers) |
|---|---|
| Daily bars, US stocks and ETFs | Nasdaq chart API (split basis, back to 1990; `historical` endpoint for class shares) → Sina daily K (raw basis, adjusted with known splits) → synthetic (hybrid mode only) |
| Quotes | Nasdaq watchlist batch ↔ Tencent batch ↔ Sina batch, polled alternately while healthy → synthetic (hybrid) |
| Intraday chart of today | Nasdaq minute line → Sina 5-minute bars |
| Search / first-use lookup | local instrument table (seeded from the Nasdaq Trader symbol directory) → Nasdaq autocomplete |
| Dividends, splits | Nasdaq dividend history and split calendar → Tencent kline annotations |
| Profile, financials, news | Nasdaq company endpoints |
| Crypto | Coinbase Exchange public REST |
| Risk-free rate | US Treasury daily bill rates (3-month) |
| Synthetic instruments (`SYN-…`) | the synthetic generator only |

Yahoo Finance is deliberately absent: it throttles datacenter addresses for long periods and has no documented
terms for this use. Kraken, FRED and SEC EDGAR adapters are designed (same adapter contract) but not shipped
in v1; SEC additionally requires the operator's declared contact string (`SQ_HTTP_CONTACT`).

**Modes** (`SQ_MARKET_DATA_MODE`): `auto` (start-up self-test; `live` when a quote source and a history source
answer, otherwise `synthetic` with a banner), `live`, `hybrid`, `synthetic`. Operators can switch off individual
sources (`SQ_MARKET_PROVIDERS_DISABLED=sina,tencent`).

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
what happens next.

**Pacing.** Conservative defaults per host group (for example one request per two seconds for Nasdaq, three for
Sina and Tencent hosts), priorities `interactive > polling > backfill` (backfill only takes a token from a
bucket that is at least half full), a global concurrency cap, jitter on periodic work, and `Retry-After` always
wins. Circuits: open on rate limiting with exponential cool-down, six hours on a block, half-open probes after
ordinary failures.

**Caching and refresh.**

| Data | Where | Refresh |
|---|---|---|
| Quotes of *hot* symbols (open orders or positions, visible charts) | memory, snapshot in SQL | every live tick (default 15 s) while the market is open |
| Quotes of *warm* symbols (watchlists) | memory | about once a minute |
| Daily bars | SQL, immutable once stored | first use: backfill of `SQ_MARKET_BACKFILL_YEARS` (20); afterwards one incremental fetch after each session close, retried until the new bar is published |
| Corporate actions, profile, financials, news | SQL with `fetched_at` | TTLs from hours (news) to weeks (profile) |
| Risk-free rate | SQL | daily, forward-filled |

A symbol becomes hot or warm through `watch(symbols, tier, ttl)`; interest expires unless renewed, so abandoned
symbols stop costing upstream requests. The number of hot symbols is capped (`SQ_MARKET_MAX_HOT_SYMBOLS`).

## 5. Data hygiene

* Validation before anything is stored: positive prices, `high ≥ max(open, close)`, `low ≤ min(open, close)`, no
  timestamps in the future, tolerant number parsing of vendor strings.
* **Split detection.** Every incremental refresh re-fetches the last ten sessions. If stored closes differ from
  fresh ones by a common ratio, the series is re-downloaded, a `split` action is recorded and `market.split` is
  published so that the simulator multiplies position quantities, divides cost bases, order quantities and
  trigger prices accordingly.
* Raw-basis sources are adjusted with the known split table before storing; dividend-adjusted sources are never
  used for bars.
* A quote replaces the cached one only when it is newer; `prev_close` comes from our own bars when a source's
  value is unreliable outside regular hours.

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
