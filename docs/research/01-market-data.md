# 01 — Public market data sources

Research track 1 of 6. Written 2026-12-10 (UTC). Audience: the engineers who implement the market-data layer
(provider adapters, cache, pacing, synthetic generator) of the platform.

**Evidence legend** (used throughout):

| Tag | Meaning |
|---|---|
| **[V]** | Verified live today (2026-12-10) from this container: a US datacenter egress IP behind an HTTPS proxy that re-terminates TLS. Raw captures are in the scratch directory; trimmed fixtures are in `docs/research/samples/`. |
| **[D]** | Documented by the provider or library (URL in "Sources"), not exercised live (usually because a key is required). |
| **[I]** | Inferred: from library source code, community reports, or my own reasoning. Treat as a hypothesis. |

All probing was paced (>= 3.5 s between requests to one host, one request per 5 min to Yahoo while it answered 429).
254 logged probe requests plus two paced demo runs; the only 429s seen were Yahoo (8/8), CoinGecko (2/2) and GDELT (1/1).

---

## 1. Executive summary

1. **A keyless US-equity stack works from a datacenter IP today, without Yahoo.** [V]
   `api.nasdaq.com` (quotes for 20+ symbols in one call, split-adjusted daily OHLCV back to 1990, today's 1-minute
   line, screener/universe, dividends, calendars, financials, news) is the best primary. Two independent keyless
   fallbacks answer from the same IP: **Sina** (unadjusted daily OHLCV since listing, 5-minute bars for the last
   ~13 sessions, batch quotes including pre/post-market) and **Tencent** (batch quotes, dividend+split adjusted daily
   klines for US / HK / China A-shares).
2. **Yahoo Finance must not be a hard dependency.** [V] Every Yahoo host (`query1`, `query2`) answered
   `429 Too Many Requests` on the first request of this session and on every poll for 35+ minutes at one request per
   5 minutes. The block is per egress IP and long-lived; it was triggered earlier by about three rapid requests.
   Treat Yahoo as an *opportunistic, default-off-in-server-mode* provider behind a circuit breaker. Do not import
   `yfinance` at runtime (heavy dependency set, needs `curl_cffi` TLS impersonation, raises on 429, no pacing).
3. **Official / public-domain sources cover fundamentals, universe and rates.** [V] SEC EDGAR (`data.sec.gov` XBRL
   company facts, submissions, ticker→CIK maps), Nasdaq Trader symbol directory, US Treasury daily yield-curve CSV
   (1990→today in one file), FRED `fredgraph.csv` (keyless CSV), NY Fed reference rates (SOFR/EFFR).
4. **Crypto (24/7) is easy and official.** [V] Coinbase Exchange and Kraken public REST need no key and document
   their limits; Bitstamp, OKX, Gemini, Bitfinex, KuCoin and Binance's market-data mirror
   (`data-api.binance.vision`) also answer. `api.binance.com` (451) and `api.bybit.com` (403) are geo-blocked from
   US IPs; keyless CoinGecko is rate-limited on shared IPs (429).
5. **Adjusted prices: store raw + corporate actions, compute factors ourselves.** No keyless source gives a
   trustworthy total-return series with deep history (Nasdaq = split-adjusted only; Sina = raw; Tencent `qfq` =
   split+dividend adjusted but 800 rows/request and additive artefacts on A-shares; Yahoo `adjclose` unreachable).
   Cross-checking Sina raw against Nasdaq split-adjusted closes reproduces every split exactly (AAPL 7:1 2014,
   4:1 2020; AMZN 20:1 2022; GOOGL 20:1 2022; TSLA 5:1 2020, 3:1 2022; AVGO 10:1 2024). [V]
6. **Feasibility from this container (section 9).** [V] (i) 20 years of daily bars for 20 symbols: Nasdaq 19/20
   symbols in 75.8 s, Sina 20/20 in 81.4 s, both at 3.5 s pacing, zero throttling. (ii) Quotes for 20 symbols every
   15 s: 8/8 polls OK on each of four sources pre-market; regular-session run results are in section 9.2.
7. **Licensing reality.** The keyless website endpoints (Nasdaq.com, Sina, Tencent, Yahoo) are undocumented and
   carry no redistribution licence. The product must (a) keep every provider pluggable and operator-switchable,
   (b) cache hard and pace conservatively, (c) show source + delay attribution, (d) let operators add their own keys
   for licensed vendors, and (e) ship a **deterministic synthetic provider** so that development, CI, demos and the
   simulator work with no network at all.
8. **Intraday history is the scarce resource.** Free keyless intraday depth is: today's 1-minute series (Nasdaq,
   Tencent), ~13 sessions of 5-minute bars (Sina), and Yahoo (7 days of 1m / 60 days of 5m — unreachable here).
   For historical replay the simulator should (a) record its own bars from quote polling going forward and
   (b) synthesise deterministic intraday paths *inside real daily bars* (section 8.6).

### 1.1 Recommended default provider chain (details in section 7)

| Data type | Primary (keyless) | Fallback 1 | Fallback 2 | Optional keyed / opportunistic | Last resort |
|---|---|---|---|---|---|
| Daily OHLCV, US stocks/ETFs | Nasdaq `quote/{sym}/chart?fromdate&todate` (split-adj, 1990→) | Sina `US_MinKService.getDailyK` (raw, since listing) | Tencent `usfqkline` (qfq, 800 rows/req) | Tiingo, Alpha Vantage, Twelve Data, EODHD, Massive(Polygon); Yahoo `v8/chart` | synthetic |
| Daily, US indices | Nasdaq chart `assetclass=index` (COMP, NDX only) | Sina `getDailyK symbol=.inx/.dji/.ixic` (2004→) | FRED `SP500`(10y) `DJIA` `NASDAQCOM` `VIXCLS` | Yahoo `^GSPC` | ETF proxies (SPY/QQQ/DIA/IWM) |
| Intraday bars | own recorder (aggregate polled quotes) | Sina `getMinK` 5/15/30/60 min (~13 sessions) | Nasdaq chart (today 1-min price line), Tencent `UsMinute` | Twelve Data, Alpha Vantage, Finnhub, Massive; Yahoo chart | synthetic inside real daily bar |
| Quotes (batch) | Nasdaq `quote/watchlist` (N symbols/req) | Tencent `qt.gtimg.cn/q=` (N symbols/req) | Sina `hq.sinajs.cn/list=` (N symbols/req, needs Referer) | Finnhub, Twelve Data; Yahoo `v7/quote`, `v7/spark` | synthetic |
| Symbol search | local universe table (no network) | Nasdaq `autocomplete/slookup` | Sina `suggest3`, Tencent `smartbox` | Alpha Vantage `SYMBOL_SEARCH`, Yahoo `v1/search` | — |
| Listing universe | Nasdaq Trader `nasdaqlisted.txt` + `otherlisted.txt` | Nasdaq screener download (sector, mcap) | SEC `company_tickers_exchange.json` (CIK) | Alpha Vantage `LISTING_STATUS` (IPO/delist dates) | bundled snapshot |
| Splits | derived: raw(Sina) / split-adj(Nasdaq) ratio steps | Nasdaq `calendar/splits?date=` | Tencent kline annotations | Alpha Vantage `SPLITS`, Yahoo chart events | manual table |
| Dividends | Nasdaq `quote/{sym}/dividends` (Nasdaq-listed only) | Nasdaq `calendar/dividends?date=` (all listings, by ex-date) | Tencent kline annotations (`FHcontent`) | Alpha Vantage `DIVIDENDS`, Tiingo, Yahoo chart events | — |
| Fundamentals | SEC `companyfacts` (XBRL) | Nasdaq `company/{sym}/financials` | — | FMP, Alpha Vantage `OVERVIEW`, Finnhub; Yahoo quoteSummary | — |
| News | Nasdaq `news/topic/articlebysymbol` + RSS | Seeking Alpha RSS, Google/Bing News RSS | SEC filings feed | Alpha Vantage `NEWS_SENTIMENT`, Finnhub | — |
| Rates / macro | Treasury daily CSV (par curve, bills) | FRED `fredgraph.csv` | NY Fed SOFR/EFFR JSON | FRED API (free key) | constant fallback |
| Crypto spot | Coinbase Exchange | Kraken | Bitstamp / Binance data mirror / OKX | CoinGecko demo key | synthetic 24/7 |
| FX | Frankfurter (ECB daily reference) | ECB `eurofxref-daily.xml` | — | Twelve Data, Alpha Vantage | 1.0 |
| HK / A-shares | Tencent quotes + `fqkline` | Sina `CN_MarketData.getKLineData`, `hq` | — | akshare (optional extra), Yahoo suffix symbols | synthetic |
| Calendars | `exchange_calendars` 4.13.4 | `pandas_market_calendars` 5.7.1 (pre/post times) | Nasdaq `market-info` (live status cross-check) | — | weekday rule |

---

## 2. Source status matrix (from this container, 2026-12-10)

| Source | Host | Key | Result | Notes |
|---|---|---|---|---|
| Nasdaq.com API | `api.nasdaq.com` | no | **200** (61/61 data calls) [V] | Needs browser-like `User-Agent`; default `python-httpx` UA hangs (read timeout). Median 2.3 s. |
| Nasdaq news | `www.nasdaq.com/api/news/...`, `/feed/rssoutbound` | no | 200 [V] | `api.nasdaq.com/api/news/...` 301-redirects to `www`. |
| Nasdaq charting | `charting.nasdaq.com` | no | 403 [V] | Not usable. |
| Nasdaq Trader symdir | `www.nasdaqtrader.com/dynamic/SymDir/*.txt` | no | 200 [V] | Updated through the day (`File Creation Time` footer). |
| SEC EDGAR | `www.sec.gov`, `data.sec.gov` | no | 200 with declared UA; 403 otherwise [V] | See 3.3 for exact UA behaviour. |
| Yahoo Finance | `query1/query2.finance.yahoo.com` | no | **429** (8/8 via curl, 35+ min) [V] | IP-level throttle. Endpoint inventory from `yfinance` 1.8.0 source. |
| Sina Finance | `stock.finance.sina.com.cn`, `hq.sinajs.cn`, `money.finance.sina.com.cn`, `quotes.sina.cn` | no | 200 [V] | `hq.sinajs.cn` needs `Referer: https://finance.sina.com.cn/` (403 without). |
| Tencent | `qt.gtimg.cn`, `web.ifzq.gtimg.cn`, `ifzq.gtimg.cn`, `proxy.finance.qq.com` | no | 200 (one transient 501 WAF page) [V] | GBK text; kline 800 rows max per call. |
| Eastmoney | `push2.eastmoney.com`, `push2his.eastmoney.com` | no | 302 / 502 / empty reply [V] | Unusable from this IP; `datacenter-web.eastmoney.com` 200. This is what most of `akshare` relies on. |
| Stooq | `stooq.com`, `stooq.pl` | no | TLS connection reset [V] | Unusable from this IP. |
| Cboe delayed quotes | `cdn.cboe.com` → `cdn-api.cboe.com` | no | 403 Cloudflare block [V] | Only the BZX listed-symbols CSV answered 200. |
| Alpha Vantage | `www.alphavantage.co` | free key (25 req/day [D]) | demo key 200 for documented examples only [V] | `LISTING_STATUS` works with `apikey=demo` (14,576 rows). |
| Twelve Data | `api.twelvedata.com` | free key (8/min, 800/day [D]) | demo key: `time_series` AAPL 200, `quote` 401 [V] | Free plan "not licensed for commercial use" [D]. |
| EODHD | `eodhd.com` | free key (20 calls/day, 1 y EOD [D]) | demo token 200 for AAPL.US [V] | |
| Tiingo | `api.tiingo.com` | free key (50/h, 1000/day, 500 symbols/month [D]) | 403 without key [V] | "Internal use only" [D]. |
| Finnhub | `finnhub.io` | free key | 401 without key [V] | Limits not verifiable today (docs page rendered empty). |
| Massive (ex-Polygon.io) | `api.massive.com`, `api.polygon.io` | free key | 401 without key [V] | Free tier reported as 5 calls/min, 2 y, EOD [I]. |
| FMP | `financialmodelingprep.com` | free key | 401 with `apikey=demo` [V] | Pricing page 403 to fetcher; limits unverified. |
| marketstack | `api.marketstack.com` | free key (100 req/month, EOD, 1 y [D]) | 401 [V] | Too small to matter. |
| Alpaca data | `data.alpaca.markets` | free key | 401 [V] | Not evaluated further. |
| FRED graph CSV | `fred.stlouisfed.org/graph/fredgraph.csv` | no | 200 with tool UA; fails with fake-browser UA [V] | See 3.11.1 (UA and multi-series quirks). |
| FRED API | `api.stlouisfed.org` | free key | 400 "api_key is not set" [V] | ToS requires attribution notice [D]. |
| US Treasury | `home.treasury.gov` | no | 200 [V] | Full 1990→today par curve CSV = 632 KB. |
| Fiscal Data | `api.fiscaldata.treasury.gov` | no | 200 [V] | Average rates, auctions; not the daily curve. |
| NY Fed | `markets.newyorkfed.org/api/rates/...` | no | 200 [V] | SOFR, EFFR, OBFR, TGCR, BGCR. |
| ECB / Frankfurter | `www.ecb.europa.eu`, `api.frankfurter.dev` | no | 200 [V] | Daily reference FX. |
| Coinbase Exchange | `api.exchange.coinbase.com` | no | 200 [V] | 10 req/s per IP, burst 15 [D]. |
| Kraken | `api.kraken.com/0/public/*` | no | 200 [V] | OHLC capped at 720 rows. |
| Bitstamp | `www.bitstamp.net/api/v2/*` | no | 200 [V] | Daily candles back to 2011-12/2012-01 verified. |
| Binance | `api.binance.com` | no | **451** [V] | `data-api.binance.vision` 200, `api.binance.us` 200. |
| OKX / Gemini / Bitfinex / KuCoin | — | no | 200 [V] | |
| Bybit | `api.bybit.com` | no | 403 CloudFront geo-block [V] | |
| CoinGecko | `api.coingecko.com` | optional demo key | **429** keyless (shared-IP limit) [V] | |
| Coinpaprika | `api.coinpaprika.com` | no | 200 [V] | |
| CryptoCompare | `min-api.cryptocompare.com` | key | 401 "API key required" [V] | |
| Google News RSS | `news.google.com/rss/search` | no | 200 today (503 in an earlier probe) [V] | Flaky from datacenter IPs. |
| Bing News RSS | `www.bing.com/news/search?format=rss` | no | 200 [V] | |
| Seeking Alpha RSS | `seekingalpha.com/api/sa/combined/{SYM}.xml` | no | 200 [V] | |
| MarketWatch RSS | `feeds.content.dowjones.io/public/rss/mw_topstories` | no | 200 [V] | Not per symbol. |
| CNBC RSS | `search.cnbc.com` | no | 403 [V] | |
| GDELT DOC API | `api.gdeltproject.org` | no | 429 "limit requests to one every 5 seconds" [V] | Shared-IP limit. |
| OpenFIGI | `api.openfigi.com/v3/search` | optional | 200; `ratelimit-policy: 5;w=60` keyless [V] | |

---

## 3. Per-source specifications

Parsing conventions used below: "money string" = optional `$`, thousands separators `,`, optional sign, e.g.
`"$1,234.50"`, `"+37.27"`, `"-1.04%"`; missing values appear as `""`, `"N/A"`, `"--"`, `null` or `"0"`.
Every adapter must normalise through one tolerant `parse_decimal()` that returns `None` for all of those.

### 3.1 Nasdaq.com API — `https://api.nasdaq.com/api` [V]

**Request recipe**

```
GET https://api.nasdaq.com/api/quote/AAPL/info?assetclass=stocks
User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36
Accept: application/json, text/plain, */*
Accept-Language: en-US,en;q=0.9
```

* No key, no cookie, no Referer needed. The server sets an `akaalb_ALB_Default` load-balancer cookie; it is optional.
* A browser-like `User-Agent` is mandatory: with the default `python-httpx/0.29.0` UA the request **hangs until the
  read timeout** (15 s in the test) instead of returning an error. Use a 10 s timeout and make the UA operator-configurable.
* Works over HTTP/1.1 and HTTP/2 from `httpx` 0.29.0 and from curl. Median latency 2.3 s (range 1.0–4.7 s) — the API
  is slow; always batch and cache.
* `cache-control: max-age=0, no-cache, no-store` on quote endpoints; `public,max-age=300` on autocomplete.
* No `429` / `Retry-After` in 61 data calls at 3.5 s spacing, 20 chart downloads at 3.5 s, or 15 s polling. No
  documented limit exists. Budget: <= 0.5 req/s average, concurrency 1.

**Envelope and error model** — HTTP status is `200` even for failures:

```json
{"data": {...} | null, "message": null | "text", "status": {"rCode": 200, "bCodeMessage": null, "developerMessage": null}}
```

| Condition | HTTP | `status.rCode` | `data` | `status.bCodeMessage` |
|---|---|---|---|---|
| OK | 200 | 200 | object/array | `null` |
| Unknown symbol (`ZZZZQ`, `BRK-B`, index `SPX`/`INDU`/`RUT`/`VIX`) | 200 | 400 | `null` | `[{"code":1001,"errorMessage":"Symbol not exists."}]` |
| Vendor failure (e.g. long-range chart for `BRK.B`, `BF.B`) | 200 | 200 | `null` | `[{"code":1000,"errorMessage":"Something went wrong.Please try again later."},{"code":2001,"errorMessage":"Error while calling vendor"}]` |
| Unsupported path (`/quote/AAPL/splits`, `/market-info/holiday-schedule`, `BRK%2FB`) | 404 | — | empty body | — |
| Soft "no data" (dividends of an NYSE symbol) | 200 | 200 | object with `rows: null` | top-level `message`: "Dividend History for Non-Nasdaq symbols is not available" |

Adapter rule: success = HTTP 200 **and** `status.rCode == 200` **and** `data is not None`. Fixtures:
`nasdaq_error_symbol_not_exists.json`, `nasdaq_error_vendor_chart_BRK.B.json`, `nasdaq_dividends_KO_not_available.json`.

**`assetclass`** values exercised: `stocks`, `etf`, `index`, `crypto`. It must match the instrument (use the ETF flag
from the Nasdaq Trader directory). Class shares use the dot form: `BRK.B`, `BF.B` (the `historical` endpoint echoes `BRK/B`).

**Endpoint catalogue**

| Path (under `/api`) | Purpose | Response essentials |
|---|---|---|
| `/quote/{SYM}/info?assetclass=` | one quote incl. bid/ask | `data.primaryData{lastSalePrice,netChange,percentageChange,deltaIndicator,lastTradeTimestamp,isRealTime,bidPrice,askPrice,bidSize,askSize,volume}`, `data.secondaryData` (the other session, or `null`), `marketStatus`, `assetClass`, `exchange` (`NASDAQ-GS`, `NYSE`, `PSE`, `Index`), `stockType`, `isNasdaqListed`, `isNasdaq100`, `keyStats.fiftyTwoWeekHighLow.value` `"243.42 - 360.83"`, `keyStats.dayrange.value` |
| `/quote/watchlist?symbol={sym}%7c{class}&symbol=...` | **batch quotes** (20 symbols verified in one call) | `data[]{symbol,companyName,lastSalePrice,netChange,percentageChange,deltaIndicator,lastTradeTimestamp,lastTradeTimestampDateTime,volume,assetClass,previousClosePrice,openingPrice,marketStatus}` |
| `/quote/basic?symbol={sym}%7c{class}&...` | lighter batch | `data.date`, `data.records[]{key:"AAPL\|STOCKS",ticker:[sym,name],lastSale,change,pctChange,deltaIndicator,volume,url,assetclass}` |
| `/quote/indices?symbol=comp&symbol=ndx` | index batch (unknown symbols silently dropped) | `data[]{symbol,companyName,lastSalePrice,previousClose,netChange,percentageChange,volume,deltaIndicator,timeStamp,datetime,high,low,chartOpenTime,chartCloseTime}` |
| `/quote/{SYM}/chart?assetclass=` | today's 1-minute price line | `data.chart[]{x,y,z{dateTime,value}}`, plus header fields `timeAsOf,lastSalePrice,netChange,percentageChange,previousClose,volume,exchange` |
| `/quote/{SYM}/chart?assetclass=&fromdate=YYYY-MM-DD&todate=YYYY-MM-DD` | **daily OHLCV, split-adjusted, back to 1990** | stocks/ETFs: `data.chart[]{x,y,z{high,low,open,close,volume,dateTime,value}}`; indices: `z{lastSalePrice,percentageChange,netChange,dateTime}` (close only) |
| `/quote/{SYM}/historical?assetclass=&fromdate=&todate=&limit=&offset=` | daily OHLCV table, **last 10 years only** | `data.totalRecords`, `data.tradesTable.rows[]{date:"12/09/2026",close:"$352.27",volume:"31,715,300",open,high,low}`, newest first; index rows: no `$`, `volume:"--"` |
| `/quote/{SYM}/dividends?assetclass=stocks` | dividend history (Nasdaq-listed only; AAPL: 84 rows back to 1988) | `data.dividends.rows[]{exOrEffDate,type:"Cash",amount:"$0.27",declarationDate,recordDate,paymentDate,currency}`, `data.exDividendDate,dividendPaymentDate,yield,annualizedDividend,payoutRatio` |
| `/quote/{SYM}/summary?assetclass=` | key stats | `data.summaryData.{Exchange,Sector,Industry,OneYrTarget,TodayHighLow,ShareVolume,PreviousClose,FiftTwoWeekHighLow,MarketCap,AnnualizedDividend,ExDividendDate,DividendPaymentDate,Yield}.value`, `data.bidAsk` |
| `/quote/{SYM}/eps` | EPS actual vs consensus, 4 past + 4 upcoming quarters | `data.earningsPerShare[]{type,period:"Dec 2025",consensus,earnings}` |
| `/quote/{SYM}/extended-trading?markettype=pre\|post&assetclass=stocks` | pre/post-market trades | `data.infoTable.rows[0]{consolidated,volume,highPrice,lowPrice}`, `data.tradeDetailTable.rows[]{time,price,shareVolume}` |
| `/quote/{SYM}/realtime-trades?&limit=N` | time & sales (regular hours; empty pre-market with `message:"Real-Time trades not available"`) | `data.rows[]`, `data.topTable` |
| `/company/{SYM}/financials?frequency=1\|2` | statements, 1 = annual (4 fiscal years), 2 = quarterly | `data.{incomeStatementTable,balanceSheetTable,cashFlowTable,financialRatiosTable}{headers{value1:"Period Ending:",value2:"9/26/2026",...},rows[]{value1:label,value2..value5}}`; amounts are strings in **thousands of USD** (`"$478,834,000"` = 478.8 bn), `"--"` = n/a |
| `/company/{SYM}/company-profile` | description, sector, industry, region | `data.{CompanyName,Symbol,Industry,Sector,Region,CompanyDescription}.value` |
| `/company/{SYM}/sec-filings?limit=N` | filing links (QuoteMedia) | `data.latest[]{label,value}` |
| `/analyst/{SYM}/earnings-date` | next earnings date text (Zacks; may be absent) | `data.reportText,announcement` |
| `/calendar/earnings?date=YYYY-MM-DD` | earnings calendar for a day | `data.rows[]{time:"time-after-hours"\|"time-pre-market"\|"time-not-supplied",symbol,name,marketCap,fiscalQuarterEnding,epsForecast,noOfEsts,lastYearRptDt,lastYearEPS}` |
| `/calendar/dividends?date=YYYY-MM-DD` | ex-dividend calendar (all US listings) | `data.calendar.rows[]{symbol,companyName,dividend_Ex_Date,payment_Date,record_Date,dividend_Rate,indicated_Annual_Dividend,announcement_Date}` (numbers are JSON numbers here) |
| `/calendar/splits?date=YYYY-MM-DD` | splits calendar | `data.rows[]{symbol,name,ratio:"10 : 1"\|"1:40",executionDate:"12/21/2026"}`. `date=today` → 22 upcoming rows; `date=2024-06-10` → 508 rows covering only 2026-06…2026-12, i.e. the endpoint serves a **rolling ~6-month window**, not arbitrary history |
| `/screener/stocks?tableonly=true&limit=25&offset=0&download=true` | **full stock universe, 7,331 rows** | `data.rows[]{symbol,name,lastsale,netchange,pctchange,volume,marketCap,country,ipoyear,industry,sector,url}` |
| `/screener/etf?tableonly=true&limit=25&offset=0&download=true` | ETF universe, 5,515 rows | `data.data.rows[]{symbol,companyName,lastSalePrice,netChange,percentageChange,deltaIndicator,oneYearPercentage}` |
| `/quote/list-type/nasdaq100` | Nasdaq-100 constituents (101 rows) | `data.data.rows[]{symbol,companyName,marketCap,lastSalePrice,netChange,percentageChange}` |
| `/marketmovers` | most active / gainers / losers | `data.STOCKS.MostActiveByShareVolume.table.rows[]` etc. |
| `/market-info` | live market phase and today's session times | see below |
| `/autocomplete/slookup/10?search=appl` | symbol search (10 = max results) | `data[]{symbol,name,mrktCategory,exchange,subCategory,nasdaq100,region,asset:"STOCKS"\|"ETF"\|"MUTUALFUNDS"\|"INDEX",industry}` |
| `https://www.nasdaq.com/api/news/topic/articlebysymbol?q=aapl%7cstocks&offset=0&limit=5&fallback=true` | news per symbol | `data.rows[]{title,created:"Dec 10, 2026",ago:"2 hours ago",publisher,related_symbols:["aapl\|stocks"],url:"/articles/...",id,description,primarysymbol,primarytopic}` (relative `url`: prefix `https://www.nasdaq.com`) |
| `https://www.nasdaq.com/feed/rssoutbound?symbol=AAPL` | RSS 2.0, 15 items | `<item><title><link><description><pubDate>` RFC 822 UTC, `<dc:creator>`, `<nasdaq:tickers>` |

**Timestamp semantics (important)**

* Daily chart `x` = Unix **milliseconds of 00:00:00 UTC on the session date** (`1796774400000` → 2026-12-09). Take the
  UTC date; do not shift to New York time. `z.dateTime` is `M/D/YYYY` without zero padding.
* Intraday chart `x` = **New York wall-clock time encoded as if it were UTC**. Example from the capture:
  label `"9:00 PM ET"` ↔ `x = 1796850000000` = `2026-12-09T21:00:00Z`; label `"8:39 AM ET"` ↔ `2026-12-10T08:39:00Z`.
  Correct conversion: `naive = utcfromtimestamp(x/1000)` → localise to `America/New_York` → convert to UTC.
* The pre-market capture (08:40 ET) contained 652 one-minute points starting at 9:00 PM ET of the previous evening
  (Nasdaq's overnight "Global Trading Session"), so the intraday line is not limited to regular hours. Points carry
  **price only** (no OHLC, no per-minute volume; `volumeChart` mirrors the price series).
* `watchlist.lastTradeTimestampDateTime` (`"2026-12-10T08:40:26.7360412-05:00"`) is ISO-8601 with the ET offset but
  it is the **server "as-of" instant**, not the exchange trade time: it changed for 20/20 symbols on every poll and
  differs between symbols by microseconds.
* `info.primaryData.lastTradeTimestamp` is display text: `"Dec 10, 2026 8:39 AM ET"`, `"Closed at Dec 9, 2026 4:00 PM ET"`
  or just `"Dec 9, 2026"` (indices). Parse with a tolerant regex; never rely on it for ordering.

**Quote semantics observed pre-market (08:40–08:58 ET)** — regular-session behaviour is in section 9.2

* `primaryData.isRealTime: true` with live bid/ask during the pre-market; `secondaryData` then holds the prior regular
  session (`"Closed at Dec 9, 2026 4:00 PM ET"`, last regular trade `$352.50`, which is *not* the official closing
  price `$352.27`).
* `watchlist.lastSalePrice` follows extended-hours trades: 13–16 of 20 symbols changed price between consecutive
  15 s polls.
* `watchlist.previousClosePrice` was **stale by one session** before the open (AAPL `354.05` = Dec 8 close, while the
  Dec 9 close was `352.27`), yet `netChange` (`-3.59`) was computed against the right close. `openingPrice` was
  garbage pre-market (AAPL `341.99`, MSFT `544.11`). Rule: take prices from Nasdaq, compute changes from our own
  stored daily bars.
* `volume` can be fractional text (`"391,547.786440"`) in the overnight session: parse as decimal, round to int.
* `marketStatus` strings seen: `"Pre Market"` (watchlist), `"Global Trading Session"` (info), `"Open"` (crypto).

**`/market-info` fields** (fixture `nasdaq_market_info.json`): `marketIndicator` (`"Pre Market"`), `mrktStatus`
(`"PREMARKET"`), `isBusinessDay`, `previousTradeDate`, `nextTradeDate`, `marketOpeningTime` / `marketClosingTime`
(`"Dec 10, 2026 09:30 AM ET"`), `preMarketOpeningTime` (04:00), `afterHoursMarketClosingTime` (20:00),
`openRaw` / `closeRaw` (`"2026-12-10T09:30:00"`, naive ET), `pmOpenRaw` (`"2026-12-09T21:00:00"`), `ahCloseRaw`,
`marketCountDown`. Useful as a live cross-check of the calendar library (early closes, unscheduled closures).

**History depth and adjustment** [V]

| Endpoint | Depth | Adjustment | Evidence |
|---|---|---|---|
| `chart?fromdate&todate` | 1990-01-02 at the earliest (requests from 1970/1980 start there); 20-year request = 5,030 rows, ~0.8–1.0 MB JSON, 2–5 s | **split-adjusted prices and volumes, not dividend-adjusted** | AAPL 2020-08-28: close `124.8075` (raw 499.23 / 4), volume `187,629,920` (raw 46,907,479 × 4). Ratio Sina-raw / Nasdaq is piecewise constant and steps only on split dates. Spin-offs are folded in as a factor (IBM/Kyndryl 2021-11-04: 1.0332). |
| `historical` | exactly the trailing 10 years (`totalRecords` 2,512–2,513 whatever `fromdate` says); `limit=9999` returns all rows in one call; `offset` paginates | split-adjusted (AAPL 2016-12-12 close `$28.325`) | A query for the window 2020-08-24…2020-09-03 returned `totalRecords: 0`: request ranges that end today and filter client-side. |
| `chart` (no dates) | current session(s), 1-minute | n/a | |

Data-quality notes for `chart`: early-1990s rows can carry `open: "0"` (IBM 1990-01-02) or `open/high/low/volume: "0"`
(SPY 1993-01-29) — treat zero as missing and substitute the close; prices have float noise
(`"23.713716599999998"`) — round to 4–6 decimals; class-share tickers (`BRK.B`, `BF.B`) fail on long ranges with the
vendor error but work on short ranges (6 weeks verified) and on `historical`.

**Index coverage**: only Nasdaq-owned indices (`COMP`, `NDX`, …). `SPX`, `INDU`, `RUT`, `VIX` → "Symbol not exists".

**Licensing**: undocumented website API. No terms permit redistribution; treat as "unofficial, best effort".

### 3.2 Nasdaq Trader symbol directory [V][D]

| File | URL | Rows today | Content |
|---|---|---|---|
| `nasdaqlisted.txt` | `https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt` | 5,606 | Nasdaq-listed securities |
| `otherlisted.txt` | `https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt` | 7,716 | NYSE, NYSE Arca, NYSE American, Cboe BZX, IEX, … |
| `nasdaqtraded.txt` | `https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt` | 13,322 | union of both with a `Nasdaq Traded` flag |

Format: `|`-delimited text, one header line, last line is a footer `File Creation Time: 1210202608:31|||||` (`mmddyyyyhh:mm`,
Eastern). `last-modified` and `etag` headers are present → use conditional GET. "Updated periodically throughout each day" [D].
Also on `ftp://ftp.nasdaqtrader.com/symboldirectory` [D].

```
nasdaqlisted.txt : Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares
otherlisted.txt  : ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
nasdaqtraded.txt : Nasdaq Traded|Symbol|Security Name|Listing Exchange|Market Category|ETF|Round Lot Size|Test Issue|Financial Status|CQS Symbol|NASDAQ Symbol|NextShares
```

| Field | Values |
|---|---|
| Market Category (Nasdaq) | `Q` Global Select, `G` Global Market, `S` Capital Market [D] |
| Financial Status | `N` normal, `D` deficient, `E` delinquent, `Q` bankrupt, `G` deficient+bankrupt, `H` deficient+delinquent, `J` delinquent+bankrupt, `K` all three [D] |
| Exchange (`otherlisted`) | `N` NYSE (2,872), `P` NYSE Arca (2,793), `Z` Cboe BZX (1,703), `A` NYSE American (313), `V` IEX (3, test symbols) [D]; also seen: `F` (31 rows, includes "TXSE Test Stk" → Texas Stock Exchange [I]) and `M` (1 row, NYSE Chicago [I]) |
| ETF | `Y` / `N` (4,566 `Y` in `otherlisted`) |
| Test Issue | `Y` / `N` — **drop `Y`** (30 rows) |
| Round Lot Size | 100 (7,512), 40 (186), 10 (17), 1 (1) in `otherlisted` — do not hard-code 100 |

Symbol dialects in one row: ACT `ABR$D`, CQS `ABRpD`, NASDAQ `ABR-D`; units `AAC.U` / `AAC=`; warrants `AAC.W` /
`AAC.WS` / `AAC+`; class shares `BRK.B` in all three. Canonical symbol recommendation: the **NASDAQ Symbol column for
common/class shares** (`BRK.B`), and exclude preferreds, units, warrants and rights from the default tradable universe
(regex on the symbol: `[$.=+-]` suffix other than a single class letter; or on "Security Name": `Warrant`, `Unit`,
`Right`, `Preferred`, `Depositary Shares` handled explicitly).

Recommended universe build (daily job): `nasdaqlisted` ∪ `otherlisted` (ticker, name, exchange, ETF flag, round lot,
status) ⟕ Nasdaq screener download (sector, industry, country, IPO year, market cap, last price) ⟕ SEC
`company_tickers_exchange.json` (CIK). Fixtures: `nasdaqtrader_*.txt`, `nasdaq_screener_*_download.json`.

### 3.3 SEC EDGAR [V][D]

**User-Agent policy — measured today**

| Host | `User-Agent` sent | Result |
|---|---|---|
| `www.sec.gov` | Chrome-like browser string | **403** HTML "Request Rate Threshold Exceeded … Automated access to our sites must comply with SEC.gov's Privacy and Security Policy" |
| `www.sec.gov` | `curl/8.5.0` | 403 |
| `www.sec.gov` | `MarketDataResearch/1.0` (no contact) | 403 |
| `www.sec.gov` | `MarketDataResearch/1.0 (admin@example.com)` | **200** |
| `data.sec.gov` | declared UA as above | 200 |
| `data.sec.gov` | Chrome-like browser string | 200 (more lenient than `www`) |

SEC's documented format is `Sample Company Name AdminContact@<sample company domain>.com` and the limit is
**10 requests/second** per user across all machines; excessive IPs are blocked [D]. Therefore the SEC User-Agent
(application name + operator contact e-mail) **must be an operator setting**; without it the SEC provider stays
disabled. Never ship a fake address. Send `Accept-Encoding: gzip, deflate`.

**Endpoints**

| URL | Content | Size today |
|---|---|---|
| `https://www.sec.gov/files/company_tickers.json` | `{"0":{"cik_str":320193,"ticker":"AAPL","title":"Apple Inc."},...}` (object keyed by rank) | 791 KB, 10,338 entries |
| `https://www.sec.gov/files/company_tickers_exchange.json` | `{"fields":["cik","name","ticker","exchange"],"data":[[320193,"Apple Inc.","AAPL","Nasdaq"],...]}`; exchange ∈ `Nasdaq` 4,336, `NYSE` 3,245, `OTC` 2,550, `CBOE` 44, `TXSE` 14, `null` 149 | 519 KB |
| `https://www.sec.gov/files/company_tickers_mf.json` | mutual funds: `fields: [cik, seriesId, classId, symbol]` | 1.2 MB, 28,685 rows |
| `https://www.sec.gov/include/ticker.txt` | `ticker<TAB>cik`, lower-case, class shares as `brk-b` | 156 KB, 12,084 lines |
| `https://data.sec.gov/submissions/CIK{cik:010d}.json` | entity metadata + filing index | AAPL 164 KB |
| `https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json` | every XBRL fact the company ever tagged | AAPL 3.9 MB (277 KB gzip) |
| `https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/us-gaap/{Tag}.json` | one concept | small |
| `https://data.sec.gov/api/xbrl/frames/us-gaap/{Tag}/{unit}/CY2025Q4I.json` | one fact per filer for a period (cross-section; `pts` 6,246 for Assets) | 834 KB |
| `https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip`, `.../bulkdata/submissions.zip` | nightly bulk (≈03:00 ET) [D] | very large; not needed |

Latency: `data.sec.gov` 0.09–0.30 s. Update delay: submissions < 1 s, XBRL < 1 min after dissemination [D]. No CORS [D] →
always proxy through the backend.

**`submissions` schema**: top-level `cik, entityType, sic, sicDescription, name, tickers[], exchanges[], ein, lei,
category, fiscalYearEnd ("0925" = MMDD), stateOfIncorporation, formerNames[]{name,from,to}, filings`.
`filings.recent` is a struct of **parallel arrays** (1,001 entries): `accessionNumber, filingDate, reportDate,
acceptanceDateTime, form, items, size, isXBRL, isInlineXBRL, primaryDocument, primaryDocDescription, …`; older
filings are listed in `filings.files[]{name,filingCount,filingFrom,filingTo}` (fetch
`https://data.sec.gov/submissions/{name}`). Document URL:
`https://www.sec.gov/Archives/edgar/data/{cik}/{accessionNumber without dashes}/{primaryDocument}`.

**`companyfacts` schema**: `{cik, entityName, facts: {"dei": {...}, "us-gaap": {Tag: {label, description, units:
{"USD" | "shares" | "USD/shares": [fact, ...]}}}}}` with

```json
{"start":"2025-09-28","end":"2026-09-26","val":132175000000,"accn":"0000320193-26-000026",
 "fy":2026,"fp":"FY","form":"10-K","filed":"2026-11-03","frame":"CY2026"}
```

* Duration facts have `start`+`end`; instant facts (balance sheet) have only `end`.
* `fy`/`fp` describe the **filing** the fact came from, not the fact's own period: each 10-K repeats prior-year
  values, so the same `(start, end)` appears several times. De-duplicate on `(tag, unit, start, end)` keeping the
  latest `filed` (restatements) — or, for point-in-time backtests, the earliest `filed` on or before the as-of date.
* `frame` (`CY2026`, `CY2026Q3`, `CY2026Q3I`) is present only on the one fact SEC selected for the Frames API; it is a
  convenient "canonical" marker but is missing for many facts.
* Period classification by length: 80–100 days = quarter, 350–380 days = fiscal year; 10-Qs also contain
  year-to-date durations (≈180, ≈270 days) — ignore those or difference them. **Q4 = FY − (Q1+Q2+Q3)** for flow items.
* Tags change over time: Apple revenue is `Revenues` up to FY2018 (11 facts) and
  `RevenueFromContractWithCustomerExcludingAssessedTax` afterwards (120 facts). Use ordered fallback lists:

| Metric | Tag fallback order (us-gaap) | Unit |
|---|---|---|
| Revenue | `RevenueFromContractWithCustomerExcludingAssessedTax`, `Revenues`, `SalesRevenueNet`, `RevenueFromContractWithCustomerIncludingAssessedTax` | USD |
| Net income | `NetIncomeLoss`, `ProfitLoss` | USD |
| Diluted EPS | `EarningsPerShareDiluted`, `EarningsPerShareBasic` | USD/shares |
| Total assets / liabilities / equity | `Assets`; `Liabilities`; `StockholdersEquity`, `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest` | USD |
| Operating cash flow / capex | `NetCashProvidedByUsedInOperatingActivities`; `PaymentsToAcquirePropertyPlantAndEquipment` | USD |
| Shares outstanding | `dei:EntityCommonStockSharesOutstanding`, `us-gaap:CommonStockSharesOutstanding` | shares |
| Dividends per share | `CommonStockDividendsPerShareDeclared`, `CommonStockDividendsPerShareCashPaid` | USD/shares |

Per-share values are **as reported** (not split-adjusted): Apple's FY2007 diluted EPS is `3.93`. Apply our own split
factors when charting long histories. Fixtures: `sec_companyfacts_AAPL_trimmed.json`, `sec_submissions_AAPL_trimmed.json`,
`sec_companyconcept_AAPL_Revenue.json`, `sec_frames_Assets_CY2025Q4I.json`, `sec_company_tickers*.json`, `sec_ticker.txt`.

Licensing: US government public information; free to store and redisplay. Coverage: SEC registrants only (US-listed
companies incl. many ADRs filing 20-F/40-F under `ifrs-full`), no ETFs' holdings, no prices.

### 3.4 Yahoo Finance (unofficial) — blocked from this container [V for the block, D for the inventory]

**Live result.** Every request to `query1.finance.yahoo.com` / `query2.finance.yahoo.com` returned
`HTTP 429`, body `Too Many Requests` (19 bytes), `server: ATS`, no `Retry-After`: two initial probes (13:39, 13:43 UTC)
and then one single chart request every 5 minutes (`/v8/finance/chart/AAPL?range=5d&interval=1d`, browser UA) from 13:44
UTC onwards — see section 9.3 for the final count. The request rate was far below any plausible per-client limit, so this
is an **edge-level block of the (shared, datacenter) egress IP**, not a reaction to our traffic. The egress proxy of this
sandbox re-terminates TLS, so browser-TLS-fingerprint impersonation (what `yfinance` does through `curl_cffi`) cannot
change the outcome here and was deliberately not attempted. No Yahoo sample could be saved.

**Consequence.** Yahoo cannot be the primary or the only source. It is acceptable only as an *optional, default-off or
"opportunistic"* provider behind a circuit breaker: residential/office IPs usually work, cloud IPs frequently do not,
and the behaviour changes without notice.

**Endpoint inventory** (from the `yfinance` 1.8.0 source code, released 2026-11-03; none of it could be exercised today):

| Purpose | URL | Notes |
|---|---|---|
| Bars (daily + intraday), dividends, splits | `https://query2.finance.yahoo.com/v8/finance/chart/{symbol}` | params `period1`,`period2` (epoch s) or `range`; `interval` ∈ `1m,2m,5m,15m,30m,60m,90m,1h,1d,5d,1wk,1mo,3mo`; `includePrePost`; `events=div,splits,capitalGains`. No crumb needed. |
| Batch quotes | `https://query1.finance.yahoo.com/v7/finance/quote?symbols=A,B` | needs cookie + `crumb` |
| Fundamentals modules | `https://query2.finance.yahoo.com/v10/finance/quoteSummary/{symbol}?modules=...` | needs cookie + `crumb` |
| Statement time series | `https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}` | `type=annualTotalRevenue,...`, `period1`, `period2` |
| Search / news | `https://query2.finance.yahoo.com/v1/finance/search?q=` | |
| Screener / calendars | `/v1/finance/screener` (POST), `/v1/finance/visualization` (POST) | crumb |
| Market summary / hours | `/v6/finance/quote/marketSummary`, `/v6/finance/markettime` | |
| Crumb | `https://query1.finance.yahoo.com/v1/test/getcrumb` | after obtaining a cookie from `https://fc.yahoo.com` ("basic" strategy) or the EU consent flow on `guce.yahoo.com` / `consent.yahoo.com` ("csrf" strategy) |

Chart response shape as parsed by `yfinance` [D]: `chart.result[0].meta{currency,symbol,exchangeName,instrumentType,
firstTradeDate,regularMarketTime,gmtoffset,timezone,exchangeTimezoneName,regularMarketPrice,chartPreviousClose,
currentTradingPeriod{pre,regular,post},dataGranularity,validRanges}`, `timestamp[]` (epoch **seconds**, bar start, UTC),
`indicators.quote[0]{open,high,low,close,volume}` (nullable entries), `indicators.adjclose[0].adjclose` (daily and
above), `events.dividends{<ts>:{amount,date}}`, `events.splits{<ts>:{date,numerator,denominator,splitRatio}}`;
errors as `chart.error{code,description}`. Semantics [D, not re-verified today]: `open/high/low/close` are
split-adjusted, `adjclose` is additionally dividend-adjusted.

Look-back windows hard-coded in `yfinance` 1.8.0 [D]: `1m` → last 8 days (7 per request), other sub-hour intervals →
last 60 days, `1h`/`60m` → last 730 days, daily and above → full history (requests "99 years").

`yfinance` 1.8.0 behaviour relevant to us [D]: depends on `curl_cffi>=0.17` (Chrome impersonation) and falls back to
`requests`; raises `YFRateLimitError` on HTTP 429 **without any retry or back-off**; keeps a cookie/crumb cache in a
`peewee`/SQLite file under the platform cache dir (must be made writable or redirected in a container); Apache-2.0
licence; its README states that it is not affiliated with Yahoo and that the Yahoo Finance API is intended for personal
use only. Yahoo's own terms do not grant redistribution rights.

### 3.5 Sina Finance (新浪财经) [V]

Works keyless from this container, sub-second to ~1 s latency. All endpoints are undocumented website back-ends hosted
in mainland China; no SLA, no licence for redistribution.

**3.5.1 US daily bars — full history, unadjusted**

```
GET https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20x=/US_MinKService.getDailyK?symbol=aapl&___qn=3
```

* The path segment after `jsonp_v2.php/` is the JSONP prefix (any `var%20name=`), so the body is
  `/*<script>location.href='//sina.com';</script>*/` + newline + `var x=([{...},...]);`. Parse by taking the
  substring between the first `(` after `=` and the last `)`, then `json.loads`.
* Row: `{"d":"1984-09-07","o":"26.50","h":"26.87","l":"26.25","c":"26.50","v":"2981600","a":"0"}` — strings; `d` =
  session date; `v` = shares; `a` = turnover in USD (zero in old rows).
* **Unadjusted** (raw prices and volumes as traded): AAPL has 10,092 rows from 1984-09-07 with pre-split prices
  (2020-08-28 close 499.23). Volume is raw too. This is the only keyless source of *raw* long history found.
* History starts at the listing date **of the current ticker**: WMT from 1972, but META from 2022-06-09 (FB rename),
  AVGO from 2016-02-01, and XOM, SPY, QQQ only from 2001-01-02.
* Symbols are lower-case; class shares `brk.b`; indices `.inx` (S&P 500, 5,774 rows from 2004), `.dji`, `.ixic`.
* Old data contains glitches (NVDA 2009–2011 segments, MSFT 2014-07-15/16, JPM and V 2011-12-29 disagree with Nasdaq
  after split normalisation); the last 250 sessions agree with Nasdaq to <= 0.002 % for most symbols (section 5.4).
* Performance: 20 symbols at 3.5 s spacing → 20/20 OK, median 1.04 s, one outlier 17.3 s, 0.1–0.9 MB each.

**3.5.2 US intraday bars**

```
GET https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20x=/US_MinKService.getMinK?symbol=aapl&type=5&___qn=3
```

`type` = bar size in minutes (1, 5, 15, 30, 60). `type=5` returned 1,023 bars covering 2026-11-19 12:25 → 2026-12-09
16:00 (about 13 sessions). Row `{"d":"2026-11-19 12:25:00","o","h","l","c","v","a"}`; `d` is **New York wall-clock
time of the bar end** (the last bar of a day is `16:00:00`, the first `09:35:00`), regular session only. Depth for
`type=1` and `type=60` as measured in the regular-session run: see section 9.2.

**3.5.3 Real-time quote strings (`hq.sinajs.cn`)**

```
GET https://hq.sinajs.cn/list=gb_aapl,gb_msft,gb_brk.b,gb_$inx,sh600519,sz000001,hk00700
Referer: https://finance.sina.com.cn/
```

* Without the `Referer` header: **HTTP 403 "Forbidden"**. With it: 200, `Content-Type: application/javascript;
  charset=GB18030`. Decode as GB18030.
* One line per symbol: `var hq_str_<code>="f0,f1,...";` (unknown-symbol behaviour: section 9.2).
* Prefixes: `gb_` US (lower-case ticker; indices `gb_$inx`, `gb_$dji`, `gb_$ixic` — index behaviour: section 9.2),
  `sh`/`sz` mainland A-shares, `hk` + 5 digits Hong Kong.

US (`gb_`) field map (0-based; 38 fields observed; fixture `sina_hq_gb18030.txt`):

| Idx | Meaning | Idx | Meaning |
|---|---|---|---|
| 0 | Chinese name | 10 | volume (shares) |
| 1 | last price (regular session) | 12 | market cap (USD) |
| 2 | change % | 21 | extended-hours price |
| 3 | timestamp, **Beijing time** `YYYY-MM-DD HH:MM:SS` | 22 / 23 | extended-hours change % / change |
| 4 | change | 24 | extended-hours time, text `Dec 10 08:47AM EST` |
| 5 / 6 / 7 | open / high / low | 25 | regular-session time, text `Dec 09 04:00PM EST` |
| 8 / 9 | 52-week high / low | 26 | previous close |

Further fields seen in the capture: `13` EPS (`9.01`), `14` P/E, `19` shares outstanding (`14532182000`), `27` extended-hours
volume [I], `30` turnover in USD (`11150809381.2200`), `35` regular-session close, `37` an epoch-seconds value of unclear
meaning. Index `1` stays at the regular-session close outside regular hours; extended-hours prices are only in `21`.

Mainland A-share field map (33+ fields): `0` name, `1` open, `2` previous close, `3` last, `4` high, `5` low, `6` bid,
`7` ask, `8` volume (**shares**), `9` turnover (CNY), `10..19` five bid levels as (size, price) pairs, `20..29` five ask
levels, `30` date `YYYY-MM-DD`, `31` time `HH:MM:SS` (Beijing), `32` status. Hong Kong: `0` English name, `1` Chinese
name, `2` open, `3` previous close, `4` high, `5` low, `6` last, `7` change, `8` change %, `9` bid, `10` ask,
`11` turnover (HKD), `12` volume, `17` date `YYYY/MM/DD`, `18` time `HH:MM`.

**3.5.4 Other Sina endpoints**

| URL | Purpose | Notes |
|---|---|---|
| `https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol=sh600519&scale=240&ma=no&datalen=5` | A-share bars; `scale` = minutes (5, 15, 30, 60, 240 = daily) | plain JSON `[{"day","open","high","low","close","volume"}]`, unadjusted, volume in shares |
| `https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20x=/CN_MarketDataService.getKLineData?symbol=sz000001&scale=60&ma=no&datalen=5` | same data, JSONP wrapper | |
| `https://suggest3.sinajs.cn/suggest/type=&key=apple` | symbol search across markets | `var suggestvalue="苹果,41,aapl,aapl,苹果,,苹果,99,1,ESG,,,;Apple Hospitality REIT Inc,41,aple,aple,..."` — records separated by `;`, fields by `,` (name, type code `41` = US stock, symbol, ...) |
| `https://finance.sina.com.cn/stock/hkstock/00700/klc_kl.js` | HK daily bars | encoded blob requiring Sina's JS decoder — not usable directly |

### 3.6 Tencent Finance (腾讯证券, `gtimg.cn`) [V]

Keyless, no special headers, 0.3–1.2 s latency. Undocumented; mainland-China hosting; one transient `HTTP 501` WAF
page was seen in 12 kline requests.

**3.6.1 Batch quotes**

```
GET https://qt.gtimg.cn/q=usAAPL,usMSFT,usBRK.B,us.INX,hk00700,sh600519,sz000001
```

* Response is **GBK** text, one statement per symbol: `v_usAAPL="200~苹果~AAPL.OQ~352.27~...";`; fields are
  `~`-separated. 20 US symbols in one request verified. Unknown-symbol behaviour: section 9.2.
* Symbol forms: `us` + ticker (`usAAPL`, `usBRK.B`), US indices `us.INX`, `us.DJI`, `us.IXIC`, HK `hk00700`,
  `hkHSI`, mainland `sh600519`, `sz000001`, `sh000300`. The reply carries the exchange-qualified code in field 2:
  `AAPL.OQ` (Nasdaq), `BRK.B.N` (NYSE), `SPY.AM` (NYSE Arca) — **that suffixed code is required by the kline and
  minute endpoints**.

| Idx | US stock (`[0]="200"`) | Mainland A-share (`[0]="1"` SH, `"51"` SZ) | Hong Kong (`[0]="100"`) |
|---|---|---|---|
| 1 / 2 | Chinese name / code `AAPL.OQ` | name / 6-digit code | name / 5-digit code |
| 3 / 4 / 5 | last / previous close / open | same | same |
| 6 | volume (shares) | volume (**lots of 100 shares**) | volume (shares) |
| 9, 10 | bid, bid size | bid 1 price, size (levels 1–5 in 9..18) | bid 1 |
| 19, 20 | ask, ask size | ask 1 price, size (levels 1–5 in 19..28) | ask 1 |
| 30 | `2026-12-09 16:00:01` **New York time** | `20261210161451` Beijing time | `2026/12/10 16:08:11` HK time |
| 31 / 32 | change / change % | same | same |
| 33 / 34 | high / low | same | same |
| 35 | currency `USD` | `last/volume/turnover` composite | composite |
| 36 / 37 | volume / turnover (USD) | volume (lots) / turnover (10,000 CNY) | volume / turnover (HKD) |
| 38 / 39 | turnover rate % / P/E | same | same |
| 44 / 45 | float / total market cap (**100 million** units) | same | same |
| 46 | English name | — | English name |
| 47 / 48 | — / 52-week high | **limit-up / limit-down price** | — / 52-week high |
| 49 | 52-week low | — | 52-week low |
| tail | — | `[82]="CNY"` | `[75]="HKD"` |

* Pre-market behaviour: US quotes are **frozen at the previous close** before 09:30 ET (0 of 20 prices changed in 8
  polls at 15 s; timestamp `2026-12-09 16:00:01`). The kline endpoint exposes a separate pre-market last price in
  `data.<code>.qt.pandata`. Regular-session freshness: section 9.2.

**3.6.2 Daily / weekly / monthly bars with forward adjustment**

```
GET https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=usAAPL.OQ,day,,,800,qfq          (US)
GET https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=usAAPL.OQ,day,2010-01-01,2012-12-31,800,qfq
GET https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=hk00700,day,,,640,qfq                (HK, A-shares)
```

* `param` = `code,period,start,end,count,adjust`; `period` ∈ `day|week|month`; `adjust` ∈ `qfq` (forward-adjusted)
  | `hfq` (backward-adjusted); for US an empty adjust flag → `{"code":-1,"msg":"bad params"}`.
* `count` <= **800** per request (`2000` → `{"code":-1,"msg":"limit error"}`). With a date window, the reply is the
  last `count` rows ending at `end` → page backwards by moving `end`. 20 years = 7 requests per symbol.
* Response: `{"code":0,"msg":"","data":{"usAAPL.OQ":{"qfqday":[[date,open,close,high,low,volume,(optional dict)],...],
  "qt":{...},"pandata":{...},"version":"..."}}}` (A-shares: keys `qfqday, qt, mx_price, prec, version`; HK: `day, qt,
  prec, vcm, version`). **Column order is open, close, high, low** (not OHLC); values are strings.
  The key is `qfqday` when adjusted data exists and plain `day` otherwise (HK example) — read
  `d.get("qfqday") or d.get("day")`. A 7th element appears on ex-dividend dates, e.g. US
  `["2026-11-12","357.81","354.88","359.37","354.41","31874978.00",{"FHcontent":"每股分配0.27美元","hgcgContent":"","cqr":"2026-11-12"}]`
  and A-share `{"nd":"2025","fh_sh":"280.242","djr":"2026-06-25","cqr":"2026-06-26","FHcontent":"10派280.242元"}`
  (`cqr` = ex-date, `djr` = record date, `FHcontent` = free-text distribution: "0.27 USD per share" / "280.242 CNY per
  10 shares"). The `newfqkline` variant appends turnover-rate and turnover columns after the dict.
* `qfq` = split **and dividend** forward adjustment (latest prices are real; history is rescaled). For A-shares the
  `newfqkline` variant (`https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param=sh600519,day,2014-01-01,2014-12-31,640,qfq`)
  produced **negative prices** for 2014 — an additive adjustment artefact. Do not use Tencent adjusted series for
  return calculations without sanity checks (`price > 0`); prefer raw bars + our own factors.

**3.6.3 Intraday**

| URL | Result |
|---|---|
| `https://web.ifzq.gtimg.cn/appstock/app/UsMinute/query?code=usAAPL.OQ` | `data.<code>.data.data[]` = `"HHMM price cumulativeVolume"` strings in New York time, 391 rows for a full session (09:30…16:00), plus `date:"20261209"` |
| `https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=sh600519` | same for A-shares: `"0930 1520.00 437 66424000.00"` = `HHMM price cumVolume(lots) cumTurnover(CNY)` |
| `https://ifzq.gtimg.cn/appstock/app/kline/mkline?param=sh600519,m5,,5` | A-share minute K-lines under `data.<code>.m5`: `["202612101440","1524.19","1525.58","1526.00","1524.10","405.00"]` = `[YYYYMMDDHHMM (Beijing), open, close, high, low, volume(lots)]`; only `m5` was probed; **US symbols → "param error"** |
| `https://smartbox.gtimg.cn/s3/?v=2&q=apple&t=all` | symbol search: `v_hint="us~aapl.oq~Apple~apple~GP^us~aple.n~apple hospitality reit, inc~*~GP"` — records separated by `^`, fields by `~` (market, code with exchange suffix, name, pinyin/alias, type) |

Per-minute volume = difference of consecutive cumulative volumes; there is no per-minute OHLC for US symbols.

### 3.7 Eastmoney (东方财富) — unusable from this container [V]

`push2.eastmoney.com/api/qt/...` (quotes) and `push2his.eastmoney.com/api/qt/stock/kline/get` (history; the main
back-end of `akshare`'s Eastmoney functions) returned `302` redirects, `502`, or empty replies on every attempt;
only `datacenter-web.eastmoney.com/api/data/v1/get` (report tables) answered 200. Treat Eastmoney as not available
from US datacenter addresses. This also disqualifies the Eastmoney-backed `akshare` functions (section 3.15).

### 3.8 Alpha Vantage [V with the public `demo` key, D for limits]

* Base: `https://www.alphavantage.co/query?function=<FUNCTION>&...&apikey=<KEY>`. JSON by default, `datatype=csv` optional.
* The public `demo` key answers **only the exact example queries from the documentation** (mostly `IBM`); anything
  else returns HTTP 200 with `{"Information":"The **demo** API key is for demo purposes only. ..."}`
  (fixture `alphavantage_demo_key_rejected.json`). Rate-limit and error messages also arrive as HTTP 200 with a
  single `Information`, `Note` or `Error Message` key — check for these before parsing.
* Free key limit: **25 requests per day** [D]. That is ~1 symbol-history per request → useless for polling, barely
  enough to seed a handful of symbols. Useful free-of-quota exception: `LISTING_STATUS` works with `demo`.

| Function | Verified payload | Notes |
|---|---|---|
| `TIME_SERIES_DAILY&symbol=IBM` | `"Meta Data"{"1. Information","2. Symbol","3. Last Refreshed","4. Output Size":"Compact","5. Time Zone":"US/Eastern"}`, `"Time Series (Daily)"{"2026-12-09":{"1. open","2. high","3. low","4. close","5. volume"}}` | raw (as-traded) prices; `compact` = latest 100 rows; `outputsize=full` not verified with a free key |
| `TIME_SERIES_DAILY_ADJUSTED&symbol=IBM` | adds `"5. adjusted close","6. volume","7. dividend amount","8. split coefficient"` | documented as premium for real keys [D, unverified] |
| `TIME_SERIES_INTRADAY&symbol=IBM&interval=5min` | `"Time Series (5min)"{"2026-12-09 19:55:00":{...}}`, US/Eastern, includes extended hours | |
| `GLOBAL_QUOTE&symbol=IBM` | `"Global Quote"{"01. symbol","02. open","03. high","04. low","05. price","06. volume","07. latest trading day","08. previous close","09. change","10. change percent"}` | end-of-day for free keys [D] |
| `DIVIDENDS&symbol=IBM` | `data[]{ex_dividend_date,declaration_date,record_date,payment_date,amount}` | |
| `SPLITS&symbol=IBM` | `data[]{effective_date,split_factor}` — IBM: `1.0460` on 2021-11-04 (Kyndryl spin-off expressed as a split), `2.0000` on 1999-05-27 | |
| `OVERVIEW&symbol=IBM` | flat object: `Symbol,AssetType,Name,Description,CIK,Exchange,Currency,Country,Sector,Industry,MarketCapitalization,PERatio,EPS,DividendPerShare,52WeekHigh,...` (all strings) | |
| `SYMBOL_SEARCH&keywords=tesco` | `bestMatches[]{"1. symbol","2. name","3. type","4. region","5. marketOpen","6. marketClose","7. timezone","8. currency","9. matchScore"}` | |
| `MARKET_STATUS` | `markets[]{market_type,region,primary_exchanges,local_open,local_close,current_status,notes}` | |
| `NEWS_SENTIMENT&tickers=AAPL` | `feed[]{title,url,time_published,authors,summary,source,overall_sentiment_score,overall_sentiment_label,ticker_sentiment[]}` | |
| `LISTING_STATUS` (CSV) | `symbol,name,exchange,assetType,ipoDate,delistingDate,status` — 14,576 rows; `&state=delisted` and `&date=YYYY-MM-DD` documented | the only free list with **IPO dates** and a delisted set |
| `TREASURY_YIELD&interval=monthly&maturity=10year` | `data[]{date,value}` | Treasury/FRED direct is better |

### 3.9 Stooq — unreachable [V]

`https://stooq.com/q/d/l/?s=aapl.us&i=d` (CSV `Date,Open,High,Low,Close,Volume`, the endpoint used by
`pandas-datareader`'s Stooq reader) failed with a **TLS connection reset** on every attempt from this container, so
depth, adjustment and current access rules could not be verified. Keep it out of the default chain; an adapter is cheap
to add later if an operator's network can reach it.

### 3.10 Keyed vendors with free tiers (operator-supplied keys, all optional)

None of these were exercised with real keys (the task forbids sign-ups). Limits are from the vendors' pricing or
documentation pages fetched today unless marked otherwise; they change often — keep them in configuration, not code.

| Vendor | Free-tier limits | Data on the free tier | Licence note | Probe today |
|---|---|---|---|---|
| Alpha Vantage | 25 requests/day [D] | raw daily, corporate actions, fundamentals, news | — | `demo` key works for documented examples [V] |
| Twelve Data | 8 API credits/minute, 800/day [D] | US equities daily + intraday, quote | free plan not licensed for commercial use [D] | `time_series` for AAPL with `apikey=demo` → 200; `quote` → 401 [V] |
| Tiingo | 50 requests/hour, 1,000/day, 500 unique symbols/month, 1 GB/month [D] | EOD with `adjClose`, `divCash`, `splitFactor`; IEX intraday | internal/personal use only [D] | not probed (token required) |
| EODHD | 20 API calls/day, 1 year of EOD history [D] | EOD, delayed "real-time" | — | `api_token=demo` → 200 for `AAPL.US` [V] |
| marketstack | 100 requests/month, EOD only, 1 year [D] | EOD | non-commercial [D] | not probed |
| Massive (formerly Polygon.io, renamed in late 2025) | 5 calls/minute, 2 years of history, end-of-day [I — third-party summaries; vendor page not captured] | aggregates, reference data | — | not probed |
| Financial Modeling Prep | unverified (pricing page returned 403 to the fetcher) | — | — | — |
| Finnhub | unverified (documentation page did not render for the fetcher) | — | — | — |
| Alpaca Market Data | key required (`401` without) [V]; free plan terms not verified | IEX-sourced real-time quotes/bars per documentation [unverified] | — | 401 [V] |

Verified demo payloads: Twelve Data `{"meta":{"symbol","interval","currency","exchange_timezone","exchange","mic_code",
"type"},"values":[{"datetime","open","high","low","close","volume"}]}` (strings, newest first; closes show float noise
`352.26999`); EODHD EOD `[{"date","open","high","low","close","adjusted_close","volume"}]` (numbers, oldest first),
EODHD real-time `{"code":"AAPL.US","timestamp":1796850000,"gmtoffset":0,"open","high","low","close","volume",
"previousClose","change","change_p"}`.

Design consequence: a keyed adapter is worth building for at most one or two vendors (suggested: **Tiingo** for
adjusted EOD + dividends/splits and **Twelve Data** or **Alpaca** for intraday), each behind the same provider
interface, with per-key daily budgets enforced by the rate limiter.

### 3.11 Rates, macro and FX

#### 3.11.1 FRED graph CSV (keyless) [V]

```
GET https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10&cosd=2016-01-01&coed=2026-12-10
User-Agent: <honest tool UA, e.g. python-httpx/0.29.0, or "AppName/1.0 (contact)">
```

* Response: CSV, header `observation_date,<SERIES_ID>`, ISO dates, **missing observations are empty fields**
  (`2026-12-09,,50735.17,...`), not `.` as in the older FRED downloads.
* **User-Agent sensitivity (measured)** — the opposite of Nasdaq:

| User-Agent | Result |
|---|---|
| Chrome-like browser string (sent by curl) | HTTP/2 `INTERNAL_ERROR`, empty reply or timeout (6 of 6 attempts failed) |
| `MarketDataResearch/1.0` (no contact part) | failed |
| `curl/8.5.0`, `python-httpx/0.29.0`, `python-requests/2.32.3`, `Wget/1.21.4` | 200 |
| `MarketDataResearch/1.0 (admin@example.com)` | 200 |

  A fake browser UA without a matching browser TLS/HTTP2 fingerprint is evidently treated as a bot. Use the HTTP
  library's default UA or the operator's declared UA for this host — **never the browser UA used for Nasdaq**.
* Several series in one call: `id=DGS3MO,DGS2,DGS10` with **`cosd` and `coed` repeated once per series**
  (`cosd=2026-12-01,2026-12-01,2026-12-01`). With a single `cosd` only the first series is clipped and the file
  contains the full history of the others (355 KB from 1962 in the test).
* Series of **different frequencies in one call return a ZIP archive** (`README.txt`, `monthly.csv`, `daily.csv`,
  `daily,_7-day.csv`) instead of a CSV: group requests by frequency, or request one series per call and detect the
  `PK\x03\x04` magic.
* Useful series: `DGS1MO, DGS3MO, DGS6MO, DGS1, DGS2, DGS5, DGS10, DGS30` (Treasury constant-maturity yields, daily, %),
  `DTB3` (3-month T-bill), `DFF` / `FEDFUNDS` (fed funds, daily 7-day / monthly), `SOFR`, `T10Y2Y`, `CPIAUCSL`,
  `UNRATE`, `VIXCLS`, `SP500`, `DJIA`, `NASDAQCOM`.
* **Index levels through FRED**: `SP500` and `DJIA` are licensed series and FRED serves only the **trailing 10 years**
  (first `SP500` observation today: 2016-12-12); `NASDAQCOM` and `VIXCLS` are available as closes only; the latest
  day lags (the `SP500` field for 2026-12-09 was still empty at 13:50 UTC on 2026-12-10).
* The official API `https://api.stlouisfed.org/fred/series/observations?series_id=DGS10&file_type=json` requires a
  free `api_key` (the keyless call is rejected) [V]. Terms [D]: applications must display "This product uses the FRED®
  API but is not endorsed or certified by the Federal Reserve Bank of St. Louis."; users agree to the FRED API Terms
  of Use; series copyrighted by third parties (S&P, Dow Jones, ICE, …) need the owner's permission for redistribution.
  The graph-CSV endpoint is a website download without an API contract.

#### 3.11.2 US Treasury daily rates (keyless, public domain) [V]

```
GET https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{YEAR|all}/all?type={TYPE}&field_tdr_date_value={YEAR|all}&page&_format=csv
GET https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/all/{YYYYMM}?type={TYPE}&field_tdr_date_value_month={YYYYMM}&page&_format=csv
```

| `type` | Columns (current) |
|---|---|
| `daily_treasury_yield_curve` | `Date,"1 Mo","1.5 Month","2 Mo","3 Mo","4 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","20 Yr","30 Yr"` (14 tenors in 2026; **9 in 1990**: `"3 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","30 Yr"`) |
| `daily_treasury_bill_rates` | `Date`, then `"4 WEEKS BANK DISCOUNT","4 WEEKS COUPON EQUIVALENT"`, … for 4, 6, 8, 13, 17, 26, 52 weeks |
| `daily_treasury_real_yield_curve` | `Date,"5 YR","7 YR","10 YR","20 YR","30 YR"` |

* Dates are `MM/DD/YYYY`, **newest first**; values in percent; empty field when a tenor did not exist.
* `all/all` returns the complete history in one file: 9,240 rows from 1990-01-02 to 2026-12-09, 632 KB. The column set
  is the union of all eras → parse **by header name**, never by position (the header itself changes over time:
  `"1.5 Month"` was added in 2025, `"4 Mo"` in 2022, `"2 Mo"` in 2018 [I for the exact years]).
* The previous business day's rates were present at 13:40 UTC (publication is in the late afternoon ET of the same day [D]).
* XML (OData/Atom) alternative:
  `https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month=202612`
  → `<entry><content><m:properties><d:NEW_DATE>2026-12-09T00:00:00</d:NEW_DATE><d:BC_1MONTH>…<d:BC_30YEAR>`;
  the year/all variants (`field_tdr_date_value=2026`) are paginated at 300 entries (`&page=N`). CSV is simpler.
* **Risk-free rate for Sharpe/alpha**: `"13 WEEKS COUPON EQUIVALENT"` (bill rates) or the `"3 Mo"` par yield;
  daily rate = `(1 + y/100) ** (1/252) - 1`.

#### 3.11.3 New York Fed reference rates (keyless) [V]

`https://markets.newyorkfed.org/api/rates/secured/sofr/last/5.json`,
`https://markets.newyorkfed.org/api/rates/unsecured/effr/last/5.json`,
`https://markets.newyorkfed.org/api/rates/all/latest.json`,
`https://markets.newyorkfed.org/api/rates/secured/sofr/search.json?startDate=2026-11-01&endDate=2026-12-10` →
`{"refRates":[{"effectiveDate":"2026-12-09","type":"SOFR","percentRate":3.91,"percentPercentile1":3.85,
"percentPercentile25":3.89,"percentPercentile75":3.96,"percentPercentile99":3.99,"volumeInBillions":3255,
"revisionIndicator":""}]}`; EFFR rows add `targetRateFrom` / `targetRateTo` (the FOMC target range: 3.75–4.00 today).
SOFR for day D is published on D+1 around 08:00 ET [D].

#### 3.11.4 Fiscal Data and FX [V]

* `https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/avg_interest_rates?sort=-record_date&page[size]=3`
  → `{"data":[{"record_date","security_type_desc","security_desc","avg_interest_rate_amt",...}],"meta":{...},"links":{...}}`
  (strings; monthly); `.../v1/accounting/od/auctions_query?sort=-auction_date&page[size]=3&filter=security_type:eq:Bill`
  for auction results. Keyless, public domain.
* FX reference rates (daily, ~16:00 CET, ECB): `https://api.frankfurter.dev/v1/latest?base=USD` →
  `{"amount":1.0,"base":"USD","date":"2026-12-09","rates":{"EUR":0.91912,"JPY":161.19,"HKD":7.8276,"CNY":6.6744,...}}`
  and the ECB original `https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml`
  (`<Cube time='2026-12-09'><Cube currency='USD' rate='…'/>`, EUR-based). Historical ranges
  (`/v1/2020-01-01..2020-12-31`, ECB `eurofxref-hist.xml`) are documented but were not fetched today. Sufficient for
  converting non-USD instruments at end of day; not a tradable intraday FX feed.

### 3.12 Crypto market data (keyless public REST) [V]

| Venue | Reachable | Candles | Ticker | Row format / notes |
|---|---|---|---|---|
| **Coinbase Exchange** | 200, ~0.3 s | `https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity={60\|300\|900\|3600\|21600\|86400}&start=ISO&end=ISO` | `/products/BTC-USD/ticker` → `{ask,bid,volume,trade_id,price,size,time,rfq_volume}` (strings, `time` ISO-8601 UTC with ns) | rows **`[time, low, high, open, close, volume]`** (numbers; `time` = bucket start, epoch seconds), **newest first**; max 300 rows per ranged request [D] (the un-ranged call returned 350); daily history to 2015-07-20; `/products` (847 products: `id,base_currency,quote_currency,quote_increment,base_increment,status,trading_disabled,...`), `/products/{id}/stats` (`open,high,low,last,volume,volume_30day`). Public limit 10 req/s per IP, burst 15 [D]. |
| **Kraken** | 200, ~0.3 s | `https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval={1\|5\|15\|30\|60\|240\|1440\|10080\|21600}` | `/0/public/Ticker?pair=XBTUSD,ETHUSD,SOLUSD` → per pair `a` ask `[price, wholeLot, lot]`, `b` bid, `c` last `[price, volume]`, `v` volume `[today, 24h]`, `p` VWAP, `t` trades, `l` low, `h` high, `o` open | envelope `{"error":[],"result":{...}}`; rows `[time, open, high, low, close, vwap, volume, count]` (prices as strings), **oldest first**, the last row is the still-open bar, `result.last` = cursor; **at most 720 rows regardless of `since`** → no deep history over REST; result keys use Kraken's internal names (`XBTUSD` → `XXBTZUSD`, `ETHUSD` → `XETHZUSD`, but `SOLUSD` → `SOLUSD`): map through `/0/public/AssetPairs` (`altname`, `wsname`, `pair_decimals`, `lot_decimals`). |
| **Bitstamp** | 200 | `https://www.bitstamp.net/api/v2/ohlc/btcusd/?step={60…86400}&limit=N&start=<epoch s>` | `/api/v2/ticker/btcusd/` → `{timestamp,open,high,low,last,volume,vwap,bid,ask,side,open_24,percent_change_24,market_type}` | `{"data":{"pair":"BTC/USD","ohlc":[{"timestamp":"1325376000","open","high","low","close","volume"}]}}` (strings, oldest first); **daily bars back to 2012-01-01 verified** (`start=1325376000`) → best keyless source for long BTC history. |
| Binance | `api.binance.com` → **HTTP 451** ("Service unavailable from a restricted location") | `https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1h&limit=5` → 200 (market-data-only mirror); `https://api.binance.us/api/v3/klines` → 200 | `https://data-api.binance.vision/api/v3/ticker/price?symbols=["BTCUSDT","ETHUSDT"]` | rows `[openTime ms, open, high, low, close, volume, closeTime ms, quoteVolume, trades, takerBuyBase, takerBuyQuote, ignore]`, oldest first; USDT pairs, not USD. |
| OKX | 200 | `https://www.okx.com/api/v5/market/candles?instId=BTC-USDT&bar=1H&limit=5` | `/api/v5/market/ticker?instId=BTC-USDT` → `data[0]{instId,last,lastSz,askPx,askSz,bidPx,bidSz,open24h,high24h,low24h,volCcy24h,vol24h,ts}` | `{"code":"0","data":[[ts ms, o, h, l, c, vol, volCcy, volCcyQuote, confirm]]}` strings, newest first; `confirm="0"` = bar still open. |
| Gemini | 200 | `https://api.gemini.com/v2/candles/btcusd/1hr` | — | `[time ms, open, high, low, close, volume]`, newest first |
| Bitfinex | 200 | `https://api-pub.bitfinex.com/v2/candles/trade:1h:tBTCUSD/hist?limit=5` | — | `[mts, open, close, high, low, volume]` (note close before high), newest first |
| KuCoin | 200 | `https://api.kucoin.com/api/v1/market/candles?type=1hour&symbol=BTC-USDT&startAt=&endAt=` | — | not analysed further |
| Bybit | **403** (CloudFront: "configured to block access from your country") | — | — | unusable from US datacenters |
| CoinGecko | **429** on `/api/v3/ping` (shared IP exhausted the keyless quota) | — | — | needs a (free "demo") key in practice |
| Coinpaprika | 200 | — | `https://api.coinpaprika.com/v1/tickers/btc-bitcoin` → `{id,name,symbol,rank,total_supply,max_supply,quotes{USD{price,volume_24h,market_cap,...}}}` | aggregator; good for market-cap metadata |
| CryptoCompare | 401 without key | — | — | — |

Design notes: candle column order differs per venue (Coinbase `t,l,h,o,c,v`; Bitfinex `t,o,c,h,l,v`; Kraken has `vwap`
in the middle) → one explicit mapping function per venue with a fixture test. All timestamps are UTC bucket starts.
Crypto trades 24/7 → use the `24/7` calendar and define the "daily bar" as 00:00–24:00 UTC (what all venues above do).
Recommended chain: Coinbase Exchange (primary, USD pairs) → Kraken (quotes/recent bars) → Bitstamp (deep daily history)
→ `data-api.binance.vision` (USDT pairs). The Nasdaq API also quotes a few coins (`assetclass=crypto`, fixture
`nasdaq_quote_info_BTC_crypto.json`) but adds nothing over the venues.

### 3.13 News [V]

| Source | Request | Result today | Notes |
|---|---|---|---|
| Nasdaq news API | `https://www.nasdaq.com/api/news/topic/articlebysymbol?q=aapl%7cstocks&offset=0&limit=5&fallback=true` | 200 JSON (section 3.1) | per-symbol, paginated by `offset`/`limit`; browser UA required; the `api.nasdaq.com` host answers this path with a 301 to `www.nasdaq.com` |
| Nasdaq RSS | `https://www.nasdaq.com/feed/rssoutbound?symbol=AAPL` | 200, 15 items | simplest per-symbol feed |
| Google News RSS | `https://news.google.com/rss/search?q=AAPL+stock&hl=en-US&gl=US&ceid=US:en` | 200 (flaky: reported 503 from this network earlier in the day) | `<item><title><link>` (Google redirect URL) `<pubDate><description>` (HTML) `<source url=…>`; headline + source only |
| Bing News RSS | `https://www.bing.com/news/search?q=AAPL+stock&format=rss` | 200 | similar shape; links are Bing redirect URLs |
| Seeking Alpha | `https://seekingalpha.com/api/sa/combined/AAPL.xml` | 200, 30 items | channel description states the feed is "limited to personal, non-commercial use" |
| MarketWatch | `https://feeds.content.dowjones.io/public/rss/mw_topstories` | 200 | market-wide top stories, not per symbol |
| CNBC | `https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114` | 403 | blocked |
| GDELT DOC 2.0 | `https://api.gdeltproject.org/api/v2/doc/doc?query=…&mode=artlist&format=json` | 429 ("Please limit requests to one every 5 seconds") | shared-IP throttling; unusable as a default |
| SEC filings | `data.sec.gov/submissions/CIK##########.json` (8-K, 10-Q, …) | 200 | authoritative "events"; the legacy `browse-edgar … output=atom` feed returned 504 |
| Alpha Vantage `NEWS_SENTIMENT` | keyed | 200 with `demo` | includes per-ticker sentiment scores; 25 requests/day on a free key |

Recommendation: news = `nasdaq_rss` → `nasdaq_news_api` → `google_news_rss`, de-duplicated on normalised title + URL,
cached 10–15 min per symbol, storing only headline, source, URL, timestamp and a short summary (never full article
text — copyright). LLM features should receive headlines/summaries with their URLs and timestamps.

### 3.14 Cboe and OpenFIGI [V]

* **Cboe delayed quotes** (`https://cdn.cboe.com/api/global/delayed_quotes/quotes/AAPL.json`,
  `.../charts/historical/AAPL.json`, `.../charts/intraday/AAPL.json`, `_SPX`, `_VIX`, and
  `https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv`): every request was redirected (307) to
  `cdn-api.cboe.com` and answered **403 by Cloudflare** (9 of 9). An attempt to retry with different headers was
  refused by this environment's safety policy and was not pursued — blocked sources are reported, not circumvented.
  Only `https://cdn-api.cboe.com/api/us/equities/market-statistics/cboe-listed-symbols/bzx/cboe-listed-symbols.csv`
  returned 200. Consequence: no keyless S&P 500 / VIX intraday source; `VIXCLS` and `SP500` daily closes come from FRED.
* **OpenFIGI** — `POST https://api.openfigi.com/v3/search` with JSON body `{"query":"AAPL","exchCode":"US"}` works
  without a key; response header `ratelimit-policy: 5;w=60` (5 requests/minute keyless).
  `data[]{figi,name,ticker,exchCode,compositeFIGI,securityType,marketSector,shareClassFIGI,securityType2,securityDescription}`.
  Useful as a stable instrument identifier (`compositeFIGI`, `shareClassFIGI`) if the product ever needs to survive
  ticker changes; not needed for an MVP.

### 3.15 Python libraries — versions on PyPI today and verdicts [V for versions]

| Package | Latest (release date) | Licence | Verdict |
|---|---|---|---|
| `httpx` | 0.29.0 | BSD-3 | **Use.** All recommended sources need only `httpx` + stdlib (`json`, `csv`, `zoneinfo`, `decimal`). |
| `exchange-calendars` | 4.13.4 (2026-11-29) | Apache-2.0 | **Use** for sessions/holidays/early closes (section 4). Pulls in `pandas`/`numpy`. |
| `pandas-market-calendars` | 5.7.1 (2026-12-07) | MIT | Alternative with explicit pre/post-market columns; one of the two is enough. |
| `yfinance` | 1.8.0 (2026-11-03) | Apache-2.0 | **Optional extra only.** Deps: `beautifulsoup4, curl_cffi>=0.17, lxml, numpy, pandas, peewee, platformdirs, protobuf, pytz, requests, websockets`. Yahoo is blocked from this datacenter (section 3.4); no back-off on 429; frequent breaking changes upstream. |
| `akshare` | 1.20.76 (2026-12-09) | MIT | **Do not depend.** 181 releases in the last 12 months, requires Python >= 3.11.5, 989 public functions scraping 212 hosts; function names are suffixed by back-end (`stock_us_hist_em`, `stock_us_hist_sina`, `stock_us_spot_sina`, `stock_zh_a_hist_em`, `stock_zh_a_hist_sina`, `stock_zh_a_hist_tx`, `stock_hk_hist_em`, `stock_hk_hist_sina`, …); the `_em` (Eastmoney) back-ends are unreachable here. Use it as a reference for endpoint knowledge and call Sina/Tencent directly. |
| `pandas-datareader` | 0.11.1 (2026-06-24) | BSD-3 | Not needed: its Yahoo and Stooq readers hit hosts that are blocked here; FRED is a one-line CSV fetch. |
| `curl-cffi` | 0.17.1 | MIT | Not needed by the recommended chain (only relevant to Yahoo impersonation). |
| `ccxt` | 4.5.97 | MIT | Optional for crypto; large; three venue adapters by hand are simpler. |
| `edgartools` | 6.5.0 | MIT | Optional; `companyfacts` JSON is easy to consume directly. |
| `massive` 2.14.0 / `polygon-api-client` 1.16.3 (stale) | — | MIT | Vendor clients for Massive (ex-Polygon); only with an operator key. |
| `alpha-vantage` 3.0.0 (2024), `fredapi` 0.5.2 (2024), `tiingo` 0.16.1, `finnhub-python` 2.4.30, `yahooquery` 2.4.1 (2025), `tushare` 1.4.29 (token), `baostock` 0.9.4 | — | — | Not needed; thin HTTP calls are sufficient and several of these are unmaintained. |
| `pandas` 3.1.2 / `numpy` 2.5.5 | — | BSD-3 | Present anyway for analytics; keep provider adapters free of them (plain dataclasses in, DataFrames only at the analytics boundary). |

## 4. Trading calendars and session times

**Library check (installed today in a Python 3.13 venv)** [V]

| Check | `exchange_calendars` 4.13.4 | `pandas_market_calendars` 5.7.1 |
|---|---|---|
| Calendars | 72 names (ISO MIC codes: `XNYS`, `XNAS`, `XHKG`, `XTKS`, `XLON`, `XETR`, `XPAR`, `XTSE`, `XKRX`, `XASX`, …; `24/7`) | 304 names (`NYSE`, `NASDAQ`, `CME_*`, plus the `exchange_calendars` mirrors) |
| Default date window | first session 2006-12-11, last 2027-12-10 (20 years back, 1 year ahead of "today") | computed on demand per `schedule(start, end)` |
| Explicit window | `xcals.get_calendar("XNYS", start="1990-01-01", end="2028-12-31")` works, 0.14 s | — |
| NYSE 2027 holidays | consistent | 01-01, 01-18, 02-15, 03-26, 05-31, 06-18, 07-05, 09-06, 11-25, 12-24 (→ 251 sessions) |
| Early closes | 2026-12-24 closes 18:00 UTC (13:00 ET) | `market_close` column reflects early closes |
| Extended hours | not modelled | `pre` (04:00) and `post` (20:00) columns via `schedule(..., start="pre", end="post")` |
| Mainland China | **`XSHG` holiday data ends 2026-12-31** (cannot be instantiated into 2027); no `XSHE`; `XBOM`, `XSES` also end in 2026 | `SSE` returns 246 "valid days" for 2027 — almost certainly without the not-yet-announced 2027 public holidays; treat as unreliable |

Rules for the platform:

1. One `CalendarService` wraps `exchange_calendars`; everything else asks it (`is_session(date)`, `session_open_close(date)`,
   `next_open(ts)`, `previous_close(ts)`, `sessions_in_range(a, b)`, `minutes(session)`). Store UTC instants; convert with
   `zoneinfo.ZoneInfo("America/New_York")` only for display and for decoding "fake-UTC" source timestamps.
2. US equities: regular session 09:30–16:00 ET (390 minutes; 210 on 13:00 early-close days), pre-market 04:00–09:30,
   after-hours 16:00–20:00 (matches Nasdaq `/market-info`: `preMarketOpeningTime` 04:00, `afterHoursMarketClosingTime`
   20:00). The simulator should fill market orders only inside the regular session by default; extended-hours trading
   is an option per account.
3. Pin and update the calendar package at least yearly (holiday tables for year N+1 arrive during year N; Chinese
   holidays are announced only in the preceding November/December). At start-up, log a warning if the calendar's
   last session is less than 60 days ahead.
4. Cross-check "today" against Nasdaq `/market-info` (`isBusinessDay`, `mrktStatus`, `marketClosingTime`): on
   disagreement (unscheduled closure, emergency early close) trust the live source for today, raise an operator alert.
5. Crypto uses the `24/7` calendar with UTC day boundaries.
6. Historical replay uses the same service, so that replay clocks skip nights, weekends and holidays and honour early
   closes exactly as live mode does.

<!-- APPEND-MARKER -->
