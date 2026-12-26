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
* On an ex-date (observed on 2026-12-24, half an hour after the open, at the four US stocks of the day with a dividend that were
  looked at) [V]: field 4 is the previous close **less the dividend**, for example `PM` 182.27 (close 183.87, dividend 1.60) and
  `HUM` 433.88 (434.76, 0.885), and the daily row of the running session already carries the annotation. So a quote tells that
  something went ex before any calendar does. No US split took effect that day; that field 4 is restated for one in the
  same way is an inference [I]. The splits of the days before were annotated on the following morning at the latest, with the
  right ratio and date (`XXII` 1:10 and `FLD` 1:25 of 2026-12-23, `AATD` 1:30 of 2026-12-22, `TRNR` 1:22 of 2026-12-21) [V].
* After the close (observed on 2026-12-23 every 10 s, eight symbols) [V]: the price of the last seconds is replaced by that
  of 16:00:00 or 16:00:01 within a minute and does not follow the trades after hours. **15:43 minutes after the close two of
  the eight were corrected** by two cents: `KO` 93.57 to 93.59, now with the time 16:00:38, `SPY` 734.46 to 734.44. After that
  only the volumes went on, and the daily bars showed the same closing prices. So the closing price can be taken from the
  quote, but not before the delayed tape has caught up with the closing auction. Index quotes are calculated for some minutes more.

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
* **The row of the latest session depends on `end`** (observed on 2026-12-23 between 16:22 and 16:35 in New York, `usKO.N`,
  `usSPY.AM`, `us.INX`, `us.IXIC`; the raw series is `.../kline/kline`) [V]: with an empty `end` both series contain it. With
  `end` = the day of the session it is missing, half an hour after the close and hours before the vendor files it; with
  `end` = the next day, which is the present date in Beijing, only the raw series has it, and with an `end` weeks ahead
  neither has. With an empty `end` the adjusted series ignores `start`. So ask without `end` for days up to the present one.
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

Licence column: `yfinance` and `akshare` were read from today's PyPI metadata; the other licences are quoted from memory of
the projects and must be re-checked before a dependency is added.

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

## 5. Price adjustment semantics and corporate actions

### 5.1 Three price bases

| Basis | Definition | Needed for |
|---|---|---|
| `raw` | prices and volumes exactly as traded on that day | replaying history "as it was" (order prices, lot sizes), matching news, exact dividend cash |
| `split` | raw price divided by the cumulative split factor of all later splits; volume multiplied by it | charts, technical indicators, price-return backtests; **equal to live quote basis** until the next split |
| `total` | `split` price multiplied by the dividend factors of all later ex-dates | total-return performance, benchmark comparison |

### 5.2 What each source returns

| Source | OHLC basis | Volume basis | Evidence |
|---|---|---|---|
| Nasdaq `chart` / `historical` | `split` (spin-offs included as a factor) | split-adjusted | AAPL 2020-08-28 close `124.8075`, volume `187,629,920` [V] |
| Sina `getDailyK` | `raw` | raw | AAPL 2020-08-28 close `499.23`, volume `46,907,479` [V] |
| Tencent `usfqkline …,qfq` | `total` (forward-adjusted for splits and dividends) | appears raw [I] | 2012-11-07 close `16.82` vs Nasdaq split-basis `19.9286` [V] |
| Alpha Vantage `TIME_SERIES_DAILY` | `raw` | raw | [V demo] |
| Alpha Vantage `…_DAILY_ADJUSTED` | raw OHLC + `5. adjusted close` (`total`) + `7. dividend amount` + `8. split coefficient` | raw | [V demo] |
| EODHD `eod` | raw OHLC + `adjusted_close` | raw | [V demo: field names; basis D] |
| Yahoo `chart` | `split` OHLC + `adjclose` (`total`) | split-adjusted | [D], not re-verified |
| Twelve Data `time_series` | split-adjusted by default per documentation | — | [D], not verified |

### 5.3 Recipe: derive splits and all three bases from keyless data

1. Download `raw` bars from Sina and `split` bars from Nasdaq for the same symbol.
2. For every common date compute `k(t) = raw_close(t) / split_close(t)`. `k` is piecewise constant. Snap it to the
   cumulative factor `K(t)` (median of `k` between change points; round to a small rational for true splits, keep 4
   decimals for spin-off factors).
3. A corporate action exists on each date `d` where `K` changes: `ratio(d) = K(d-1) / K(d)`.
   Worked example (AAPL): `k = 499.23 / 124.8075 = 4.0000` on 2020-08-28 and `1.0000` from 2020-08-31 → 4-for-1 split
   effective 2020-08-31; `k = 28` before 2014-06-09 and `4` after → 7-for-1.
4. Persist `raw` bars and a `splits(symbol, ex_date, ratio)` table. Then
   `split_price(t) = raw_price(t) / K(t)`, `split_volume(t) = raw_volume(t) × K(t)`, with `K(t) = Π ratio(d)` over
   splits with `d > t`.
5. Dividends `D(e)` per ex-date `e` (same share basis as the close used) come from Nasdaq `/quote/{sym}/dividends`
   (Nasdaq-listed only), the Tencent kline annotation (`cqr` + `FHcontent`, all US listings), Nasdaq
   `/calendar/dividends?date=` going forward (all listings), or a keyed vendor. Dividend factor
   `f(e) = 1 - D(e) / C(e-1)` where `C(e-1)` is the previous session's close;
   `total_price(t) = split_price(t) × Π f(e)` over ex-dates `e > t`.
6. Where Sina history is truncated (ticker changes: META, AVGO; or 2001 for XOM/SPY/QQQ) only the `split` basis is
   available keyless for earlier dates; splits inside that range cannot be recovered from the ratio, but they are
   already applied in the Nasdaq series, which is all the `split` and `total` bases need.

**Worked example — dividend factor (AAPL, from today's captures).** Nasdaq lists ex-date `11/12/2026`, cash amount
`$0.27`; the split-basis close of the previous session (2026-11-11) is `355.63` →
`f = 1 − 0.27 / 355.63 = 0.999241`. The `total`-basis close for 2026-11-11 is `355.63 × 0.999241 = 355.36`, and every
earlier bar is multiplied by this factor too (and by the factors of all later ex-dates).

Nasdaq dividend amounts are **as paid, not split-adjusted**: AAPL shows `$0.82` for 08/07/2020 (before the 4-for-1
split) and `$0.205` for 11/06/2020; `$3.29` for 05/08/2014 and `$0.47` for 08/07/2014. Divide each amount by `K(e)`
(the cumulative split factor in force on its ex-date) before combining it with split-basis closes.

Cross-check against Tencent's forward-adjusted (`qfq`) series [V]: on 2023-10-03 Tencent's close is `169.95` and
Nasdaq's split-basis close `172.40` (ratio 0.98579); the product of the 13 dividend factors after that date computed
with this recipe is 0.98591 — 0.012 % apart. On 2012-11-07 the ratio is 0.84401 versus 0.84985 from the recipe (55
dividends, 0.7 % apart): Tencent evidently uses a slightly different method, one more reason to compute factors
in-house. Tencent's ex-date annotation (`cqr 2026-11-12`, "0.27 USD per share") matches Nasdaq's record.

### 5.4 Cross-validation between Nasdaq and Sina (20 symbols, done today) [V]

| Symbol | Step in `k = Sina raw / Nasdaq` | Interpretation |
|---|---|---|
| AAPL | 28 → 4 on 2014-06-09; 4 → 1 on 2020-08-31 | 7-for-1, 4-for-1 |
| AMZN | 20 → 1 on 2022-06-06 | 20-for-1 |
| GOOGL | 20 → 1 on 2022-07-18 | 20-for-1 |
| TSLA | 15 → 3 on 2020-08-31; 3 → 1 on 2022-08-25 | 5-for-1, 3-for-1 |
| AVGO | 10 → 1 on 2024-07-15 | 10-for-1 |
| V | 4 → 1 on 2015-03-19 | 4-for-1 |
| IBM | 1.0332 → 1 on 2021-11-04 | Kyndryl spin-off folded into the price history (Alpha Vantage reports the same event as `split_factor 1.0460` — vendors disagree on spin-off factors) |

* Last 250 sessions: maximum relative close difference <= 0.002 % for most symbols; isolated outliers NVDA 0.106 %,
  SPY 0.2 %, IWM 0.062 % (one day each); median volume difference 0.
* Older Sina data has isolated bad segments (NVDA 2009–2011, MSFT 2014-07-15/16, JPM and V 2011-12-29). The automatic
  split detector must therefore require a ratio change that **persists for at least 5 sessions** and is close to a
  plausible ratio; isolated deviations are data errors → keep the Nasdaq value, flag the bar.

### 5.5 Operational rules

* **MVP:** store and serve the Nasdaq `split` basis as the default for charts, indicators, replay and backtests; live
  quotes are on the same basis. Store Sina `raw` bars in parallel where available (cheap) so that `raw` and `total`
  can be offered as API options (`adjust=raw|split|total`).
* A new split silently rewrites the whole Nasdaq history. Detect it by (a) Nasdaq `/calendar/splits?date=today`
  (upcoming and recent ~6 months) and (b) an **overlap check** on every incremental refresh: re-fetch the last 10
  sessions; if stored closes differ from fresh ones by a common ratio, mark the symbol dirty, re-download its full
  history, and let the simulator apply the split to positions (`qty × ratio`, `avg_cost / ratio`), open orders
  (limit/stop prices ÷ ratio, qty × ratio) and alerts.
* An announced split is not certain before its ex-date [V]: Cenntro Electric (`CENN`) put its 1-for-10 reverse split of 2023-12-01 off
  on the day before, without a new date, because the central depository had not confirmed it yet
  ([press release](https://www.sec.gov/Archives/edgar/data/1707919/000114036123055287/ef20015695_ex99-1.htm)). So the entry of a
  calendar has to be asked for again on the morning of its ex-date, before positions follow it.
* Paper-trading dividends: on the ex-date credit `shares_held_at_previous_close × D` to cash (debit for shorts);
  record as a ledger entry with the source. If dividend data for a symbol is unavailable, say so in the UI instead of
  silently ignoring it.
* Never mix bases in one series; every bar carries its `adjustment` tag and the cache key includes it.

## 6. Symbology mapping

Canonical form recommended for the platform: upper-case ticker in the **Nasdaq / CQS "dot" style** (`BRK.B`), plus an
`asset_class` (`stock`, `etf`, `index`, `crypto`) and the listing exchange; indices and crypto get reserved prefixes
(`^SPX`, `BTC-USD`). Each provider adapter owns a pure function `to_provider_symbol(instrument) -> str | None`
(`None` = not supported → the chain skips that provider).

| Canonical | Nasdaq API | Sina daily / minute | Sina `hq` | Tencent `qt` | Tencent kline / minute | Yahoo [D] | SEC |
|---|---|---|---|---|---|---|---|
| `AAPL` (stock) | `AAPL` + `assetclass=stocks` | `aapl` | `gb_aapl` | `usAAPL` | `usAAPL.OQ` | `AAPL` | ticker `AAPL` → CIK `0000320193` |
| `BRK.B` | `BRK.B` (`historical` echoes `BRK/B`; `BRK-B` and `BRK%2FB` fail) | `brk.b` | **not supported**: `gb_brk.b` returns an empty string [V] | `usBRK.B` | `usBRK.B.N` | `BRK-B` | `BRK-B` in `company_tickers.json`, `brk-b` in `ticker.txt` |
| `SPY` (ETF) | `SPY` + `assetclass=etf` | `spy` | `gb_spy` | `usSPY` | `usSPY.AM` | `SPY` | — (no operating-company fundamentals) |
| `^SPX` S&P 500 | not available | `.inx` | `gb_$inx` | `us.INX` | — | `^GSPC` | — |
| `^DJI` Dow Jones | not available | `.dji` | `gb_$dji` | `us.DJI` | — | `^DJI` | — |
| `^IXIC` Nasdaq Composite | `COMP` + `assetclass=index` | `.ixic` | `gb_$ixic` | `us.IXIC` | — | `^IXIC` | — |
| `^NDX` Nasdaq-100 | `NDX` + `assetclass=index` | not probed | not probed | not probed | — | `^NDX` | — |
| `^VIX` | not available (FRED `VIXCLS` daily) | — | — | — | — | `^VIX` | — |
| `0700.HK` Tencent | — | — | `hk00700` | `hk00700` | `hk00700` | `0700.HK` | — |
| `600519.SS` Moutai | — | `sh600519` (CN kline API) | `sh600519` | `sh600519` | `sh600519` | `600519.SS` | — |
| `BTC-USD` | `BTC` + `assetclass=crypto` | — | — | — | — | `BTC-USD` | — |

Crypto venue symbols for `BTC-USD`: Coinbase `BTC-USD`, Kraken request `XBTUSD` (result key `XXBTZUSD`), Bitstamp
`btcusd`, Gemini `btcusd`, Bitfinex `tBTCUSD`, Binance `BTCUSDT`, OKX `BTC-USDT`, KuCoin `BTC-USDT` (the last three
quote in USDT, not USD).

Rules and pitfalls:

* The Tencent exchange suffix (`.OQ` Nasdaq, `.N` NYSE, `.AM` NYSE Arca) is not derivable with certainty for every
  venue: resolve it once by calling `qt.gtimg.cn/q=us<TICKER>` and reading field 2, then persist it in
  `provider_symbols`.
* Nasdaq Trader lists three dialects per security (`ABR$D` / `ABRpD` / `ABR-D`); only common and class shares map
  cleanly across providers. Keep preferreds, warrants, units and rights out of the tradable universe by default.
* Sina truncates history at ticker changes, and SEC `company_tickers.json` carries only current tickers. Persist the
  CIK (and optionally the FIGI) with every instrument so that renames can be followed.
* URL-encode `|` as `%7c` in Nasdaq `watchlist`/`basic` parameters and `$` as `%24` in Sina index codes if the HTTP
  client does not do it.

## 7. Recommended provider architecture

### 7.1 Principles

1. **Thin async adapters, one per source**, built on `httpx.AsyncClient` (one client per host group so that headers,
   timeouts and HTTP/2 settings are isolated). No scraping library dependencies.
2. **Capability-based chains**: each data type has an ordered provider list; the first healthy provider that supports
   the instrument answers; failures fall through.
3. **Users never trigger upstream requests.** Browsers read the platform's cache/DB; background jobs and one shared
   poller per source talk to the outside. Upstream load depends on the number of *distinct symbols*, not users.
4. **Provenance on every datum**: `source`, `as_of`, `received_at`, `delay_class`, `adjustment`, `stale`.
5. **Deterministic synthetic provider** implements the same interface: last resort in `hybrid` mode, the only
   provider in `synthetic` mode, and the test double for CI.
6. **Blocked means blocked**: 403/451/challenge pages open the circuit and alert the operator. No header rotation, no
   fingerprint tricks, no proxy pools.

### 7.2 Canonical DTOs

```python
Interval   = Literal["1m", "5m", "15m", "30m", "1h", "1d"]
Adjustment = Literal["raw", "split", "total"]
DelayClass = Literal["realtime", "delayed", "eod", "stale", "synthetic", "unknown"]

@dataclass(frozen=True, slots=True)
class Bar:
    symbol: str                 # canonical
    interval: Interval
    ts: datetime                # bar START, tz-aware UTC (daily: 00:00 UTC of the session date)
    session_date: date          # exchange-local trading date
    open: Decimal; high: Decimal; low: Decimal; close: Decimal
    volume: int | None          # None when the source has no volume (indices, Nasdaq minute line)
    adjustment: Adjustment
    source: str
    fetched_at: datetime

@dataclass(frozen=True, slots=True)
class Quote:
    symbol: str
    price: Decimal              # last trade (extended-hours trade outside the regular session if available)
    bid: Decimal | None; ask: Decimal | None
    prev_close: Decimal | None  # filled from OUR daily bars when the source is unreliable (Nasdaq pre-market)
    day_open: Decimal | None; day_high: Decimal | None; day_low: Decimal | None
    volume: int | None
    as_of: datetime             # provider timestamp converted to UTC (or received_at if the source has none)
    received_at: datetime
    session: Literal["pre", "regular", "post", "closed"]   # from CalendarService, not from the provider
    delay_class: DelayClass
    source: str

@dataclass(frozen=True, slots=True)
class Split:    symbol: str; ex_date: date; numerator: Decimal; denominator: Decimal; source: str
@dataclass(frozen=True, slots=True)
class Dividend: symbol: str; ex_date: date; amount: Decimal; currency: str; pay_date: date | None; record_date: date | None; source: str
```

Prices are `Decimal` in DTOs and scaled integers (1e-4 or 1e-6) or `NUMERIC` in storage; never binary floats in the
ledger path.

### 7.3 Provider interface and errors

```python
class Capability(StrEnum):
    QUOTES = "quotes"; DAILY_BARS = "daily_bars"; INTRADAY_BARS = "intraday_bars"; INTRADAY_LINE = "intraday_line"
    SYMBOLS = "symbols"; SEARCH = "search"; SPLITS = "splits"; DIVIDENDS = "dividends"
    FUNDAMENTALS = "fundamentals"; PROFILE = "profile"; NEWS = "news"; EVENTS = "events"
    RATES = "rates"; FX = "fx"; MARKET_STATUS = "market_status"

class MarketDataProvider(Protocol):
    id: str                                  # "nasdaq", "sina", "tencent", "sec", "treasury", "fred", "coinbase", "synthetic", ...
    host_groups: tuple[str, ...]             # rate-limit / circuit-breaker keys
    capabilities: frozenset[Capability]
    asset_classes: frozenset[str]
    max_quote_batch: int                     # nasdaq 20, sina 50, tencent 50 (20 verified for each)
    def to_provider_symbol(self, inst: Instrument) -> str | None: ...
    async def quotes(self, insts: Sequence[Instrument]) -> dict[str, Quote]: ...
    async def daily_bars(self, inst: Instrument, start: date, end: date, adjustment: Adjustment) -> list[Bar]: ...
    async def intraday_bars(self, inst: Instrument, interval: Interval, start: datetime, end: datetime) -> list[Bar]: ...
    # ... one coroutine per capability; unsupported ones raise NotSupported

class ProviderError(Exception): ...
class RateLimited(ProviderError):      retry_after: float | None
class Blocked(ProviderError): ...        # 403 / 451 / challenge page
class Unavailable(ProviderError): ...    # timeout, reset, 5xx, vendor error for all symbols
class SymbolNotSupported(ProviderError): ...
class NoData(ProviderError): ...         # valid symbol, empty answer for this request
class SchemaChanged(ProviderError): ...  # parse failure → circuit opens, operator alert, body sample logged
```

Resolution algorithm for one request `(capability, instrument, params)`:

```
for p in chain[capability]:
    if not p.enabled or instrument.asset_class not in p.asset_classes: continue
    if p.to_provider_symbol(instrument) is None:                       continue
    if circuit[p.host_group].is_open():                                continue
    if not limiter.try_reserve(p.host_group, priority):                continue   # backfill never starves quotes
    try:    data = await p.call(...); validate(data); cache.put(...); return data
    except SymbolNotSupported: negative_cache(p, instrument, 24h); continue
    except NoData:             negative_cache(p, request, 5min);   continue
    except RateLimited as e:   circuit.open(p.host_group, e.retry_after or 60s, backoff=True); continue
    except Blocked:            circuit.open(p.host_group, 6h); alert(); continue
    except (Unavailable, SchemaChanged): circuit.record_failure(...); continue
if cache.has_stale(request): return stale copy flagged stale=True
if mode == "hybrid":         return synthetic provider result flagged delay_class="synthetic"
raise MarketDataUnavailable
```

### 7.4 Default chains

The chain table is in section 1.1. Additional rules:

* **Quotes:** primary and secondary are polled **alternately**, not redundantly (e.g. Nasdaq at t = 0 s, Sina at
  t = 7.5 s for a 15 s cycle) once both are healthy; this halves per-host load and gives a continuous cross-check. A
  quote replaces the cached one only if its `as_of` is newer or the cached one is older than two poll periods.
* **Daily bars:** Nasdaq `chart` (`split` basis, 1990+) is primary; Nasdaq `historical` is the automatic fallback for
  class shares (`BRK.B`, `BF.B`; 10 years); Sina `getDailyK` supplies the `raw` basis and is the fallback for `split`
  through our own factors; Tencent `usfqkline` (800 rows per request) is the third option and is tagged `total`.
* **Indices:** `^IXIC`/`^NDX` from Nasdaq; `^SPX`/`^DJI` quotes from Sina/Tencent and daily history from Sina `.inx`
  (2004+) with FRED `SP500` (10 years) as a cross-check. Use `SPY`/`QQQ`/`DIA` ETFs as the default benchmarks: they
  have full keyless OHLCV history and identical handling to stocks.
* **Fundamentals:** SEC `companyfacts` (requires the operator's declared User-Agent) → Nasdaq `financials` (4 periods,
  no configuration needed) → keyed vendor.

### 7.5 Caching and refresh policy

| Data type | Store | Refresh / TTL | Serve stale on error |
|---|---|---|---|
| Quotes, regular session, "hot" symbols (open positions/orders, visible charts) | memory (+ last value in DB) | poll every **15 s** (configurable 10–60 s) | up to 5 min, flagged `stale`; after that the symbol shows "no live data" and market orders are rejected or queued (product decision) |
| Quotes, "warm" symbols (watchlists) | memory | 60 s | 10 min |
| Quotes, pre/post-market | memory | 60 s | 15 min |
| Quotes, market closed | DB snapshot | one fetch 20 min after the close, then none until 04:00 ET | until next session |
| Intraday minute line / bars (today) | memory + DB | 60 s while a client watches the chart; final fetch after the close, then immutable | yes |
| Daily bars before today | DB | immutable; incremental job once per session after the close (first try 16:30 ET, retry every 30 min until the new bar appears), 10-session overlap check | indefinitely |
| Today's daily bar | derived | from the live quote (`day_open/high/low`, `price`, `volume`) | — |
| Splits / dividends / earnings calendars | DB | daily 06:00 ET for today ± 14 days; per-symbol dividend history weekly for held or watched symbols | 30 days |
| Symbol universe (Nasdaq Trader + screener + SEC tickers) | DB | daily 07:00 ET, conditional GET | 30 days |
| Company profile | DB | 30 days | 180 days |
| Fundamentals (`companyfacts`) | DB (gzip JSON + extracted metric rows) | 24 h, or when `submissions` shows a new 10-K/10-Q | 90 days |
| News per symbol | DB | on demand, at most every 10 min per symbol; 30 min background for held symbols | 24 h |
| Treasury yields, FRED series, SOFR/EFFR | DB | once per day (18:30 ET, retry 08:30 ET) | 30 days |
| FX reference rates | DB | daily 17:00 CET | 7 days |
| Crypto quotes | memory | 5–10 s | 2 min |
| Crypto candles | DB | closed candles immutable; current candle every 60 s | yes |
| Market status | memory | computed locally from the calendar every second; Nasdaq `/market-info` cross-check every 5 min | — |
| Symbol search | local `instruments` table (prefix + trigram); Nasdaq autocomplete as fallback | 5 min LRU | — |

Cross-cutting: **single-flight** (concurrent identical requests share one upstream call); negative caching (unknown
symbol 24 h, vendor error 5 min); cache keys include provider-independent parameters plus `adjustment`; all TTLs are
settings.

**Scaling the poller.** With batch size 20 and a 15 s cycle, 20 hot symbols cost 4 requests/min per source; 200 hot
symbols would cost 40 requests/min (0.67 req/s) on one host — above the conservative budget below. Therefore: tiers
(hot 15 s / warm 60 s / cold on demand), alternate sources, and a configurable cap on simultaneously "hot" symbols
(default 100) with the UI showing the actual refresh age per symbol.

**Own bar recorder.** No keyless source offers deep 1-minute history (section 9.2). The poller should therefore
aggregate its quote samples into 1-minute bars (OHLC from samples, volume from differences of cumulative day volume),
and an end-of-day job should replace/complete them with Sina `getMinK` bars. The platform thereby accumulates its own
intraday history for replay from the day it is installed.

### 7.6 Pacing: token buckets per host group

| Host group | Sustained rate | Burst | Concurrency | Timeouts (connect / read) | Basis |
|---|---|---|---|---|---|
| `api.nasdaq.com`, `www.nasdaq.com` | 1 request / 2 s | 2 | 1 | 5 s / 10 s (30 s for multi-year `chart`) | verified without any 429 at 1 per 3.5 s (bulk) and 4 per minute (polling); faster is untested |
| `hq.sinajs.cn` | 1 / 3 s | 2 | 1 | 5 s / 5 s | verified at 4 per minute |
| `stock.finance.sina.com.cn` | 1 / 3 s | 1 | 1 | 5 s / 30 s | verified at 1 per 3.5 s; one 17 s response seen |
| `qt.gtimg.cn` | 1 / 3 s | 2 | 1 | 5 s / 5 s | verified at 4 per minute |
| `web.ifzq.gtimg.cn` | 1 / 3 s | 1 | 1 | 5 s / 15 s | one WAF 501 in 12 calls |
| `www.sec.gov`, `data.sec.gov` | 2 / s | 5 | 2 | 5 s / 20 s | documented cap 10 / s |
| `fred.stlouisfed.org` | 1 / 2 s | 2 | 1 | 5 s / 20 s | — |
| `home.treasury.gov` | 1 / 5 s | 1 | 1 | 5 s / 30 s | 632 KB full-history file |
| `markets.newyorkfed.org`, `api.frankfurter.dev`, ECB | 1 / 2 s | 2 | 1 | 5 s / 10 s | a few calls per day |
| `www.nasdaqtrader.com` | 1 / 10 s | 1 | 1 | 5 s / 30 s | 3 files per day |
| `api.exchange.coinbase.com` | 3 / s | 6 | 2 | 3 s / 5 s | documented 10 / s, burst 15 |
| `api.kraken.com`, `www.bitstamp.net` | 1 / s | 2 | 1 | 3 s / 5 s | conservative |
| Yahoo hosts (optional provider) | 1 / 2 s | 1 | 1 | 5 s / 10 s | circuit opens for >= 30 min on the first 429 |
| Keyed vendors | plan limits as two buckets (per minute and per day): Alpha Vantage 25/day; Twelve Data 8/min + 800/day; Tiingo 50/h + 1,000/day | — | 1 | — | documented |

Implementation notes: asynchronous token bucket keyed by host group; three priorities (`interactive` > `polling` >
`backfill`) — backfill may only take a token when the bucket is at least half full; ±10 % jitter on every periodic
job; a global cap on concurrent outbound requests (default 8); the `Retry-After` header always overrides the bucket.

### 7.7 Failure handling

| Signal | Classification | Action |
|---|---|---|
| HTTP 429 | `RateLimited` | honour `Retry-After`, else 60 s; open the circuit for the host group; double the pause on each consecutive 429 up to 30 min (Yahoo: start at 30 min — the block observed today lasted longer than the whole test) |
| HTTP 403 / 451, Cloudflare or WAF challenge HTML, proxy policy denial | `Blocked` | open circuit for 6 h, operator alert, **no evasion** |
| timeout, connection reset, HTTP 5xx | `Unavailable` | one retry after 2–5 s (jittered), then fail over; circuit opens after 5 consecutive failures or > 50 % of the last 20 calls; half-open probe after 60 s, doubling to 15 min |
| HTTP 200 with error envelope (Nasdaq `rCode != 200` or `data == null`; Alpha Vantage `Information` / `Note`; Tencent `code != 0`; HTML where JSON was expected) | per content | "symbol not exists" → `SymbolNotSupported` (no circuit penalty); vendor error → `NoData` for that request; counts toward the circuit only if it hits several symbols in a row |
| JSON/CSV shape differs from the adapter's expectations | `SchemaChanged` | open circuit until a scheduled probe (every 30 min) parses again; log a truncated body sample; alert |

Validation before data is accepted: `price > 0`; after zero → missing substitution `high >= max(open, close)` and
`low <= min(open, close)`; timestamps not in the future (beyond 2 min clock skew); daily change beyond ±50 % without a
known corporate action → quarantine and cross-check with the next provider; quotes whose `as_of` does not advance for
more than 3 poll periods during the regular session are labelled `stale`; a primary/secondary disagreement above 1 %
on a liquid symbol marks both `suspect` and prefers the newer `as_of`.

### 7.8 Operator-configurable settings

| Setting (suggested name) | Default | Purpose |
|---|---|---|
| `MARKET_DATA_MODE` | `auto` | `live` (real sources only), `synthetic` (generator only: demos, CI, air-gapped installs), `hybrid` (live with labelled synthetic fallback), `auto` (run the start-up self-test; choose `live` if at least one quote and one history provider pass, else `synthetic` with a banner) |
| `MD_CHAIN_<DATATYPE>` | section 1.1 | ordered provider ids per data type, e.g. `MD_CHAIN_QUOTES=nasdaq,sina,tencent` |
| `MD_PROVIDER_<ID>_ENABLED` | Nasdaq, Sina, Tencent, Treasury, FRED, NY Fed, Coinbase, Kraken, Bitstamp on; SEC on only when a declared UA is set; Yahoo and keyed vendors off | per-provider switch (some operators will not want traffic to mainland-China hosts) |
| `MD_BROWSER_USER_AGENT` | a current desktop Chrome string | required by `api.nasdaq.com` |
| `MD_DECLARED_USER_AGENT` | unset | `AppName/1.x (contact e-mail)` for SEC (mandatory there) and FRED |
| `HTTPS_PROXY`, `SSL_CERT_FILE` / `MD_CA_BUNDLE` | environment | outbound proxy and trust store (TLS verification is never disabled) |
| `ALPHAVANTAGE_API_KEY`, `TWELVEDATA_API_KEY`, `TIINGO_API_TOKEN`, `FRED_API_KEY`, `MASSIVE_API_KEY`, `FINNHUB_API_KEY`, `ALPACA_API_KEY_ID` / `ALPACA_API_SECRET_KEY` | unset | optional keyed providers; stored encrypted, never sent to browsers |
| `MD_QUOTE_POLL_SECONDS` / `_WARM_SECONDS` / `_EXTENDED_SECONDS` | 15 / 60 / 60 | poll cadence per tier |
| `MD_MAX_HOT_SYMBOLS` | 100 | cap on symbols polled at the hot cadence |
| `MD_RATE_<HOSTGROUP>` | section 7.6 | `rate/burst/concurrency` overrides |
| `MD_BACKFILL_YEARS` | 20 | history requested on first use of a symbol |
| `MD_UNIVERSE_FILTER` | US common stocks and ETFs, no test issues | which listings become tradable instruments |
| `MD_SYNTH_SEED`, `MD_SYNTH_UNIVERSE` | `1`, built-in list | synthetic generator configuration (section 8) |
| `MD_DISCLAIMER_TEXT` | built-in | shown wherever quotes are displayed |

### 7.9 Storage sketch (SQLite default, PostgreSQL optional)

```
instruments(id, symbol, name, asset_class, exchange, currency, round_lot, is_etf, sector, industry, country,
            ipo_year, cik, figi, status, updated_at)
provider_symbols(instrument_id, provider, provider_symbol, verified_at)
bars_daily(instrument_id, adjustment, session_date, open, high, low, close, volume, source, fetched_at,
           PRIMARY KEY (instrument_id, adjustment, session_date))
bars_intraday(instrument_id, interval, ts, open, high, low, close, volume, source,
              PRIMARY KEY (instrument_id, interval, ts))            -- retention policy per interval
quotes_last(instrument_id PRIMARY KEY, price, bid, ask, prev_close, day_open, day_high, day_low, volume,
            as_of, received_at, delay_class, source)
splits(instrument_id, ex_date, numerator, denominator, source)      dividends(instrument_id, ex_date, amount, currency, pay_date, record_date, source)
fundamentals_facts(cik, taxonomy, tag, unit, period_start, period_end, value, form, fy, fp, filed, accession)
news_items(id, instrument_id, published_at, title, url, source, summary, fetched_at, UNIQUE(url))
rates(series, obs_date, value, source, PRIMARY KEY (series, obs_date))
provider_health(host_group PRIMARY KEY, state, opened_until, consecutive_failures, last_ok_at, last_error)
http_cache(url_hash PRIMARY KEY, etag, last_modified, fetched_at, body BLOB)
```

Sizing: 20 years of daily bars = ~5,030 rows per symbol; 500 actively used symbols ≈ 2.5 M rows — fine for SQLite.
Backfill **on first use of a symbol**, not for the whole 13,000-symbol universe (that would be ~65 M rows and ~11 h
of paced downloads at 1 request per 3 s).

### 7.10 Attribution and terms

* Label every screen that shows prices: data may be delayed or inaccurate, simulation/education only, not investment
  advice; show `source` and `as_of` in tooltips.
* Nasdaq, Sina, Tencent and Yahoo endpoints are **unofficial website back-ends** without redistribution rights. A
  self-hosted, virtual-money simulator that fetches on behalf of its own users at low frequency is the least
  problematic use, but the platform must not expose bulk export or public API endpoints for third-party data, and
  operators with commercial intent should configure a licensed (keyed) provider.
* SEC and Treasury data are US-government public information. FRED requires the notice quoted in 3.11.1 when its API
  is used and owner permission for third-party copyrighted series (S&P 500, DJIA). Seeking Alpha's feed is
  personal/non-commercial only — leave it disabled by default.

### 7.11 Health and self-test

At start-up (and from an admin button) run one paced probe per enabled provider — batch quote for `AAPL,MSFT,SPY`, five
daily bars, one rates file — and expose `GET /api/admin/market-data/health` with per-host-group circuit state, last
success, rolling error rate, latency percentiles and remaining token budgets. The same probe decides `auto` mode.

## 8. Deterministic synthetic market data generator

A stdlib-only reference prototype (~280 lines, `synth.py` in the research scratch area, not committed) was written and
measured today. This section is its specification; the production module should be a clean re-implementation with the
golden tests of 8.5.

### 8.1 Requirements

| # | Requirement | How it is met |
|---|---|---|
| R1 | Bit-exact output on every OS, CPU, Python version and process | integer arithmetic only; randomness = BLAKE2b of a text key; no `random`, no floats in the path, no `hash()`, no libm |
| R2 | Random access: a bar is a pure function of `(seed, symbol, session index)` — independent of request order, caching, or which other symbols exist | counter-based hashing; price path always integrated outward from a fixed anchor session |
| R3 | Hierarchical consistency: minute bars aggregate **exactly** to the daily bar (O, H, L, C, V), quotes lie inside the minute bar | top-down construction (daily first, then a bridge through O → H/L → C) with exact integer volume allocation |
| R4 | Plausible stylised facts so that charts, indicators and risk numbers look sane | market factor + beta, volatility regimes, fat-tail shocks, overnight gaps, volume coupled to absolute return, U-shaped intraday volume |
| R5 | Same provider interface as live sources | `SyntheticProvider` implements `quotes`, `daily_bars`, `intraday_bars`, `symbols`, … |
| R6 | Works for unknown symbols | parameters derived from the hash of `(seed, symbol)`; an optional table pins well-known tickers to realistic levels |

### 8.2 Algorithm

**Units.** Prices are integers in 1e-4 USD (`PIP = 10_000` per dollar); returns are integers in ppm
(`PPM = 1_000_000`); published bar prices are rounded to cents (`(x + 50) // 100 * 100`), the internal path is not, so
rounding never accumulates.

**Hash primitives.**

```python
def u64(*parts) -> int:                       # 64-bit uniform
    return int.from_bytes(hashlib.blake2b("|".join(map(str, parts)).encode(), digest_size=8).digest(), "big")

def uniform_int(n, *parts) -> int:            # integer in [0, n)
    return u64(*parts) % n

def gauss_milli(*parts) -> int:               # ~N(0,1) in units of 1e-3, Irwin-Hall with 12 uniform 16-bit terms
    h = hashlib.blake2b("|".join(map(str, parts)).encode(), digest_size=24).digest()
    s = sum(int.from_bytes(h[i:i+2], "big") for i in range(0, 24, 2))
    return (s - 6 * 65535) * 1000 // 65536
```

Key strings are `"|"`-joined decimal/str representations, e.g. `"synth-v1|AAPL|idio|1742"`. Python's floor division
semantics for negative integers are part of the contract (a port to another language must replicate them).

**Session index.** `k = number of sessions between REF_DATE (2020-01-02) and the date`, `k = 0` at the anchor,
negative before it. The prototype counts weekdays; production must use `CalendarService` sessions (8.4).

**Per-symbol parameters** (`params(seed, symbol)`): reference price at the anchor (`ref_price`: table value or
`5 + uniform_int(495)` dollars), market beta in 1e-3 (`400 + uniform_int(1400)`), total annual volatility 15–59 %
converted to daily ppm with `× 63 / 1000` (≈ 1/√252), idiosyncratic sigma `sqrt(total² − (beta × 10_000 ppm)²)` via
`math.isqrt`, drift `150 + uniform_int(300)` ppm per session (≈ 3.8–11 % p.a.) plus `sigma²/2` volatility-drag
compensation, base volume `(1 + uniform_int(60)) × 500_000` shares, quoted spread 1–8 bps.

**Daily return** for session `k`:

```
reg   = regime_milli(seed, k)                 # value-noise: knots every 40 sessions, 0.6 … 2.2, normalised by RMS 1.230
m     = gauss_milli(seed, "MKT", k)           # one market shock per session, shared by ALL symbols
e     = gauss_milli(seed, symbol, "idio", k)
if uniform_int(100, seed, symbol, "jump", k) < 2:  e *= 3          # 2 % of days: 3-sigma-scale shock (fat tails)
total = mu + beta*MARKET_SIGMA_PPM//1000 * m//1000 * reg//1000
           + sigma_idio * e // 1077 * reg // 1000                  # 1077 = 1000*sqrt(0.98 + 0.02*9)
total = clamp(total, -350_000, +350_000)                           # ±35 % hard limit
share = 15 + uniform_int(35, seed, symbol, "gapshare", k)          # 15–49 % of the move happens overnight
overnight = total * share // 100 ;  intraday = total - overnight
```

with `MARKET_SIGMA_PPM = 10_000` (1 % per day ≈ 16 % annualised).

**Price path.** Forward from the anchor: `open_k = close_{k-1} + close_{k-1} × overnight // PPM`,
`close_k = max(100, open_k + open_k × intraday // PPM)`. Backward (dates before the anchor): the inverse recurrences
with integer division. Paths are computed in buckets of 2,048 sessions starting at the anchor and memoised, so the
value at `k` is independent of the query pattern.

**Daily bar.** `wick = max(sigma_idio, beta × sigma_mkt) × reg`; `high = max(O, C) × (1 + |g_hi| × wick / 2000)`,
`low = min(O, C) × (1 − |g_lo| × wick / 2000)`; volume
`= base × (1 + 3 × |total| / (sigma_idio + beta × sigma_mkt)) × U(0.6, 1.5) × reg`; finally round O/H/L/C to cents
and enforce `H >= max(O, C)`, `L <= min(O, C)`.

**Minute bars (top-down).** For `n = 390` regular minutes: draw `t_hi`, `t_lo` uniformly; anchors on minute closes
`{-1: O, t_hi: H (only if H > max(O, C)), t_lo: L (only if L < min(O, C)), n-1: C}`; between consecutive anchors
interpolate linearly and add a **bridge noise** (`gauss_milli` per minute minus the linear interpolation of the two end
noises, i.e. zero at both anchors) scaled by `(H − L) / 12_000` per milli-sigma; round to cents and clip to `[L, H]`.
Minute `i` has `open = close_{i-1}` (minute 0 opens at `O`), `high/low = max/min(open, close)`. Volume weights
`(1000 + 6000 × (2i − n)² / n²) × U(700, 1300)` (U-shape: first and last minutes ≈ 7× the midday level), allocated by
integer division with the remainder added to the last minute → `Σ volume_i == V` exactly.

**Quote at second `s` of the session.** Linear interpolation from the minute's open to its close, rounded to cents;
`bid/ask = last ∓ max($0.005, last × spread_bps / 20_000)`.

### 8.3 Measured behaviour of the prototype (Python 3.13, this container)

| Check | Result |
|---|---|
| Speed | 5,462 daily bars for one symbol in 0.24–0.4 s (cold); 10 symbols × 21 years = 54,620 bars in 3.85 s; 390 minute bars in 2–4 ms |
| Aggregation | 126 symbol-days tested: 0 mismatches between `agg(1-minute)` and the daily bar in O, H, L, C and V |
| Determinism | identical output across separate interpreter processes and different `PYTHONHASHSEED` values; golden values `u64("synth-v1","x",1) = 15120648244417037020`, `gauss_milli("synth-v1","MKT",5) = 1606` |
| Stylised facts (20 years) | AAPL annualised vol 0.276 (target 0.28), excess-kurtosis-type statistic 5.17 (fat tails), lag-1 autocorrelation of absolute returns 0.108 (volatility clustering); SPY vol 0.161; correlation AAPL–MSFT 0.456, AAPL–SPY 0.686 |

### 8.4 Production extensions (design)

1. **Real calendar.** Session index from `CalendarService` (XNYS); early-close days use `n = 210` minutes. The
   generator version string must include the calendar data version, or the session list must be frozen into the
   seed's metadata, so that a calendar update cannot shift historic synthetic prices.
2. **Random access cost.** Persist (or lazily cache) path checkpoints every 256 sessions per `(seed, symbol)` so a
   cold request integrates at most 256 steps.
3. **Live clock.** In `synthetic` mode "now" maps to `(current session, second of session)`; outside sessions the
   quote is the last close. A replay clock (historical date, speed factor) uses the same functions — nothing is
   stored, everything is recomputed on demand.
4. **Extended hours** (optional): reserve part of the overnight return for pre-market (04:00–09:30) and after-hours
   (16:00–20:00) bridges with 1/20 of the regular volume.
5. **Corporate actions.** Deterministic synthetic dividends (quarterly, yield 0–4 % from the symbol hash) and rare
   splits (when the raw price exceeds a hash-chosen threshold) to exercise the ledger logic; exposed through the same
   `splits`/`dividends` capabilities; the path above is then defined as the `split` basis.
6. **Other asset classes.** Crypto: `24/7` calendar, 1,440 minutes per UTC day, no overnight gap, higher sigma;
   indices and ETFs: beta 1 (or sector betas) and zero idiosyncratic sigma, exactly like `SPY` in the prototype.
7. **Universe and metadata.** A built-in list of ~50 fictional or well-known tickers with sector, name and
   `ref_price`; unknown tickers are accepted and parameterised by hash (R6).
8. **Versioning.** `SYNTH_VERSION` is part of every hash key in production (`"v1|seed|…"`); any change to formulas
   bumps it. Stored orders/trades reference `(mode, seed, version)`.

### 8.5 Tests to ship with it

* **Golden vectors**: the two hash values above plus a table of ~20 `(symbol, date) → (O, H, L, C, V)` and
  `(symbol, date, minute) → bar` tuples checked into the repository; the test runs under two different
  `PYTHONHASHSEED` values and (in CI) on Linux and macOS/Windows runners.
* **Properties** (Hypothesis or plain loops): aggregation exactness for random `(symbol, date)`; `L <= O, C <= H`;
  prices >= $0.01; volumes >= 0; `quote` inside `[low, high]` of its minute; independence from call order
  (shuffle requests, compare).
* **Statistical acceptance bands** on a fixed seed: annualised vol within ±15 % of the target, kurtosis above 4,
  autocorrelation of |r| above 0.05, pairwise correlation increasing with beta.

### 8.6 Synthetic intraday inside real daily bars (hybrid replay)

No keyless source provides multi-year intraday history (section 9.2), but 20+ years of real daily bars are available.
The minute-bar stage of the generator takes `(O, H, L, C, V)` as *input*, so it can be driven by a **real** daily bar:

```
real = daily_bars_real(symbol, date)                     # Nasdaq split basis, cleaned (zero → missing, cents)
mins = synth_minute_bars(seed, symbol, date, O=real.open, H=real.high, L=real.low, C=real.close, V=real.volume)
assert aggregate(mins) == real                           # exact by construction
```

Properties: every simulated day opens, peaks, bottoms and closes at the real prices and trades the real volume; the
path in between is deterministic fiction keyed by `(seed, symbol, date)`; overnight gaps are the real gaps. This gives
historical replay at minute (or second) resolution for any date with a daily bar, at zero storage cost.

Rules: tag such bars `source = "synthetic-intraday/<daily source>"` and `delay_class = "synthetic"`; state in the UI
that intraday paths in replay are simulated; do not present them as historical intraday data nor use them to evaluate
intraday strategies; when real minute bars exist (own recorder, Sina `getMinK` for recent sessions), prefer them.
Input hygiene: convert provider floats to integer pips with rounding; if `H < max(O, C)` or `L > min(O, C)` after
cleaning (bad vendor rows), widen H/L to include O and C before generating.

## 9. Feasibility from this container (keyless sources only)

Environment: Linux sandbox, Python 3.13.18, `httpx` 0.29.0 and curl 8.5.0, all HTTPS through a TLS-re-terminating
egress proxy on a shared US datacenter address. Pacing: >= 3 s between requests to one host for bulk work, one
batched request per host per poll cycle for quotes. Test universe (20 symbols): AAPL, MSFT, NVDA, AMZN, GOOGL, META,
TSLA, AVGO, JPM, V, WMT, XOM, UNH, KO, DIS, IBM, BRK.B, SPY, QQQ, IWM.

### 9.1 (i) 10+ years of daily bars for ~20 symbols — **feasible** [V]

Run at 13:53 UTC, requested range 2006-12-10 → 2026-12-10 (20 years), 3.5 s spacing per host, the two sources in
parallel:

| Source | Request per symbol | Symbols OK | Wall time | Latency median / max | Payload per symbol | Result |
|---|---|---|---|---|---|---|
| Nasdaq `chart` | `GET https://api.nasdaq.com/api/quote/{SYM}/chart?assetclass={stocks\|etf}&fromdate=2006-12-10&todate=2026-12-10` | **19 / 20** | 75.8 s | 2.8 s / 4.66 s | 0.8–1.0 MB JSON | 5,030 rows for every symbol listed over the whole period (shorter for META, TSLA, AVGO, V); `split` basis. `BRK.B` failed twice with the vendor error. |
| Sina `getDailyK` | `GET https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20x=/US_MinKService.getDailyK?symbol={sym}&___qn=3` | **20 / 20** | 81.4 s | 1.04 s / 17.28 s | 0.1–0.9 MB | full listing history on the `raw` basis (AAPL 10,092 rows from 1984); truncated at ticker changes (META 2022-06-09, AVGO 2016-02-01) and at 2001-01-02 for XOM, SPY, QQQ |

* No HTTP 429, no `Retry-After`, no blocked responses on either host. Symbol-level failure rate: Nasdaq 5 % (one
  deterministic class-share case), Sina 0 %.
* `BRK.B` is covered by Nasdaq `historical` (trailing 10 years, 2,512 rows, one request), by Sina (`brk.b`, raw, full
  history) and by Tencent (`usBRK.B.N`, 800 rows per request).
* Every one of the 20 symbols therefore has >= 10 years (or its full life since IPO) from at least two independent
  keyless sources, except where Sina truncates (META, AVGO) — there Nasdaq alone carries the older part.
* Cost model: initial backfill ≈ 4 s per symbol per source at polite pacing (20 symbols ≈ 80 s; 500 symbols ≈ 30 min);
  daily maintenance needs **no** per-symbol request if today's bar is built from the polled quotes, or one small
  request per symbol after the close for an authoritative bar.
* Third source: Tencent `usfqkline` (800 rows per call → 7 calls per symbol for 20 years; `total` basis) — verified
  for single symbols, not bulk-run.

### 9.2 (ii) Quotes every ~15–60 s for ~20 symbols — **feasible** [V]

Method: `httpx` script, one thread per source, **one batched request per source per cycle** for all 20 symbols
(Kraken: 3 pairs, Coinbase: 1 product), recording status, latency, `Retry-After`, number of symbols returned and how
many prices changed since the previous poll.

Pre-market run, 13:56–13:58 UTC (08:56–08:58 ET), 8 polls at 15 s:

| Source | Polls OK | Symbols | Latency median / p95 / max | Symbols with a changed price per poll |
|---|---|---|---|---|
| Nasdaq `quote/watchlist` | 8 / 8 | 20 / 20 | 3.18 s / 3.27 s / 3.38 s | 14.6 of 20 (extended-hours trades) |
| Tencent `qt.gtimg.cn` | 8 / 8 | 20 / 20 | 1.0 s / — / 1.18 s | 0 of 20 (frozen at the previous close before 09:30 ET) |
| Kraken `Ticker` | 8 / 8 | 3 / 3 | 0.32 s | — |
| Coinbase `ticker` | 8 / 8 | 1 / 1 | 0.31 s | — |

Regular-session run, starting 1 minute after the opening bell (14:31 UTC = 09:31 ET):

<!-- R-TABLE-START -->
| Source | Cadence | Polls OK | Symbols | Latency median / p95 / max | Changed prices per poll | Quote age at receipt |
|---|---|---|---|---|---|---|
| Nasdaq `quote/watchlist` | 15 s | 33 / 33 (interim) | 20 / 20 | 2.52 s / 3.55 s / 3.69 s | 19.5 of 20 | server as-of stamp (no trade time) |
| Sina `hq.sinajs.cn` | 15 s | 33 / 33 (interim) | 19 / 20 (`BRK.B` unsupported) | 1.42 s / 1.90 s / 2.09 s | 18.4 of 19 | median 5 s, max 10 s |
| Tencent `qt.gtimg.cn` | 15 s | 33 / 33 (interim) | 20 / 20 | 1.01 s / 1.33 s / 1.41 s | 15.9 of 20 | median 17 s, max 26 s |
| Kraken `Ticker` | 15 s | 33 / 33 (interim) | 3 / 3 | 0.32 s / 0.43 s / 0.51 s | 2.9 of 3 | — |
| Coinbase `ticker` | 15 s | 33 / 33 (interim) | 1 / 1 | 0.32 s / 0.45 s / 0.66 s | 1 of 1 | — |
<!-- R-TABLE-END -->

* **Failure rate 0 %** on every source in both runs; no 429, no `Retry-After` header, no challenge pages.
  Request volume: 4 requests/minute per host at the 15 s cadence, 1 per minute at 60 s.
* **Three independent equity quote sources agree**: absolute price difference at the same poll (first ten minutes
  after the open, the most volatile part of the day) — Nasdaq vs Sina median 2.5 bps (p95 15 bps), Nasdaq vs Tencent
  median 5.1 bps (p95 26 bps), Sina vs Tencent median 3.8 bps (p95 21 bps); maxima 47–75 bps. The differences are
  consistent with the measured age differences (Sina ≈ 5 s, Tencent ≈ 17 s behind), i.e. these are separate feeds.
  Cumulative volumes at 09:34:57 ET for AAPL: Nasdaq 1,782,756, Sina 1,777,975, Tencent 1,766,205.
* A 15 s cadence is as fast as is useful: the slowest source needs 2.5–3.7 s per batch, and Tencent's data is itself
  ~17 s old.

**Regular-session semantics observed in the same run** (captures taken 09:31–09:32 ET):

| Source | Observation |
|---|---|
| Nasdaq `info` | `marketStatus: "U.S. Trading Session"`, `primaryData.isRealTime: true`, live bid/ask with sizes (`$349.04` × 45 / `$349.16` × 40), `lastTradeTimestamp: "Dec 10, 2026 9:31 AM ET"`, `volume: "1,322,135.174806"` (fractional text), `secondaryData: null` |
| Nasdaq `watchlist` | `marketStatus: "Market Open"`; `previousClosePrice` is now correct (`352.27`), but **`openingPrice` is still wrong** (AAPL `341.99` vs a real open of 348.20; MSFT `544.11` vs 453.41; SPY `763.06` vs 717.95) → ignore that field entirely |
| Nasdaq index quotes | `COMP` still showed the previous close one minute after the open (`24,063.38`, stamp "Dec 9, 2026 5:16 PM ET" in `watchlist`, `isRealTime: false` and empty change fields in `info`) while Sina's `gb_$ixic` already showed 23,974.19 — see the follow-up note at the end of this section |
| Nasdaq 1-minute `chart` | 703 points from 9:00 PM ET of the previous evening to 9:30 AM ET in one array (`timeAsOf: "Dec 10, 2026 9:30 AM ET"`); minutes without trades are omitted (47–58 points per overnight hour, 60 per hour from 4 AM) → forward-fill when resampling |
| Nasdaq `realtime-trades` | `totalRecords: 0`, empty `rows` at 09:31 ET (only the `topTable` summary was filled); not re-probed later in the session |
| Nasdaq `historical` | window `2024-01-02…2024-03-01` → `totalRecords: 0` (same as the 2020 window earlier); window `2026-11-01…2026-12-10` → 27 rows. The endpoint only serves ranges that end at (or near) the current date [I] — use `chart` for arbitrary past windows |
| `/market-info` | `marketIndicator: "Market Open"`, `uiMarketIndicator: "Open"`, `marketCountDown: "Market Closes in 6H 28M"`; also lists the overnight session halves (`preMidOpeningTime` 9:00 PM ET … `postMidClosingTime` 4:00 AM ET) |
| Tencent `qt` | timestamps advance (`2026-12-10 09:31:20`), but **bid/ask fields are 0 during the session**; `UsMinute` updates every minute (`"0932 349.35 1398546"` at 09:32) |
| Sina `hq` | last price, Beijing timestamp and `Dec 10 09:31AM EST` update in near real time; previous close at index 26; extended-hours fields zeroed during the session; **`gb_brk.b` returns an empty string** (class shares not addressable in this form); `gb_$inx` and `gb_$dji` return 30 fields, `gb_$ixic` 38, with the same indices for last (1), time (3), open/high/low (5–7) and previous close (26) |
| Sina `getMinK` | every bar size is capped at **1,023 rows**: `type=1` → 2026-12-07 12:00 … now (≈ 2.6 sessions, 390 bars per full session, first bar stamped 09:31, the forming bar included); `type=5` → ≈ 13 sessions; `type=60` → 2026-05-12 … now (≈ 148 sessions, bars stamped 10:30 … 15:30 and 16:00). Types 15 and 30 were not probed |

<!-- R-NOTE -->

### 9.3 Yahoo Finance from this container — **not feasible** [V]

<!-- YAHOO-NOTE -->Every request to `query1`/`query2.finance.yahoo.com` between 13:39 UTC and the end of the test returned HTTP 429
(one request every 5 minutes, browser User-Agent, no cookies). Nothing about Yahoo's schemas could be verified live.

### 9.4 Feasibility summary (keyless, this container)

| Capability | Verdict | Sources that worked |
|---|---|---|
| Daily OHLCV, 20+ years, US stocks/ETFs | yes | Nasdaq `chart` (split basis), Sina (raw), Tencent (total-return basis, 800 rows per call) |
| Batch quotes at 15–60 s | yes | Nasdaq `watchlist`, Sina `hq`, Tencent `qt` |
| Bid/ask | partly | Nasdaq `info` (one symbol per call); not in the batch endpoints |
| Pre-/post-market prices | yes (pre-market observed) | Nasdaq `watchlist`/`info`, Sina `hq` fields 21–24; Tencent only via kline `pandata` |
| Intraday bars, recent | yes, shallow | Sina `getMinK` (1,023 bars per size), Nasdaq 1-minute price line (today), Tencent `UsMinute` (today) |
| Intraday bars, deep history | **no** | — (own recorder, or synthetic intraday inside real daily bars, section 8.6) |
| Index levels (S&P 500, Dow, Nasdaq Composite) | yes | Sina/Tencent quotes; Sina `.inx` daily (2004+); FRED closes (10 years for S&P/Dow) |
| Splits | yes (derived) | Sina-raw / Nasdaq-split ratio; Nasdaq `calendar/splits` (rolling window) |
| Dividends | partly | Nasdaq `dividends` (Nasdaq-listed only), Tencent kline annotations, Nasdaq `calendar/dividends` |
| Fundamentals | yes | SEC `companyfacts` (declared UA needed), Nasdaq `financials` |
| Symbol universe | yes | Nasdaq Trader files, Nasdaq screener, SEC ticker files |
| Rates / macro | yes | Treasury CSV, FRED graph CSV, NY Fed |
| News | yes | Nasdaq RSS/API, Google News RSS, Bing News RSS |
| Crypto | yes | Coinbase Exchange, Kraken, Bitstamp (and others) |
| Yahoo, Stooq, Cboe, Eastmoney, CoinGecko, GDELT, Bybit, binance.com | **no** from here | blocked, throttled or unreachable |

## 10. Saved samples

Directory: `docs/research/samples/` — small, trimmed, faithful captures taken today (2026-12-10). `manifest.json`
in the same directory lists, for every file, the exact request, the byte size and what was trimmed. Trimming rules:
arrays cut to their first/last elements, very wide dictionaries reduced to a few entries; **keys, strings and number
lexemes are never renamed or rewritten**; JSON was re-indented; text bodies in GBK/GB18030 are stored byte-for-byte.
No file exceeds 30 KB. No Yahoo sample exists (every request was rejected). The Nasdaq requests used the browser
User-Agent of section 3.1, SEC requests a declared User-Agent with an `example.com` contact, FRED the default
`curl`/`httpx` agent, Sina `hq` the `Referer` header of section 3.5.3.

111 sample files (plus `manifest.json`), 209,214 bytes in total:

| File | Bytes | Exact request | Trimming |
|---|---|---|---|
| `nasdaq_quote_info_AAPL.json` | 1,784 | `GET https://api.nasdaq.com/api/quote/AAPL/info?assetclass=stocks  (headers: User-Agent: <browser-like>, Accept: application/json, text/plain, */*) [pre-market capture]` | none (complete body) |
| `nasdaq_quote_info_AAPL_regular.json` | 1,469 | `GET https://api.nasdaq.com/api/quote/AAPL/info?assetclass=stocks  (headers: User-Agent: <browser-like>, Accept: application/json, text/plain, */*) [regular-session capture]` | none (complete body) |
| `nasdaq_quote_info_SPY_etf.json` | 1,139 | `GET https://api.nasdaq.com/api/quote/SPY/info?assetclass=etf` | none (complete body) |
| `nasdaq_quote_info_COMP_index.json` | 944 | `GET https://api.nasdaq.com/api/quote/COMP/info?assetclass=index` | none (complete body) |
| `nasdaq_quote_info_BTC_crypto.json` | 756 | `GET https://api.nasdaq.com/api/quote/BTC/info?assetclass=crypto` | none (complete body) |
| `nasdaq_error_symbol_not_exists.json` | 190 | `GET https://api.nasdaq.com/api/quote/ZZZZQ/info?assetclass=stocks  (HTTP 200, status.rCode 400)` | none (complete body) |
| `nasdaq_error_vendor_chart_BRK.B.json` | 294 | `GET https://api.nasdaq.com/api/quote/BRK.B/chart?assetclass=stocks&fromdate=2016-12-10&todate=2026-12-10  (HTTP 200, data null, bCodeMessage 2001)` | none (complete body) |
| `nasdaq_historical_AAPL.json` | 2,022 | `GET https://api.nasdaq.com/api/quote/AAPL/historical?assetclass=stocks&fromdate=2016-12-10&todate=2026-12-10&limit=9999&offset=0` | data.tradesTable.rows: kept first 6 + last 4 of 2512 |
| `nasdaq_historical_COMP_index.json` | 1,191 | `GET https://api.nasdaq.com/api/quote/COMP/historical?assetclass=index&fromdate=2016-12-10&todate=2026-12-10&limit=5&offset=0` | none (complete body) |
| `nasdaq_chart_AAPL_daily.json` | 2,999 | `GET https://api.nasdaq.com/api/quote/AAPL/chart?assetclass=stocks&fromdate=2000-01-01&todate=2026-12-10` | data.chart: kept first 4 + last 6 of 6775 |
| `nasdaq_chart_AAPL_daily_split2020.json` | 2,705 | `GET https://api.nasdaq.com/api/quote/AAPL/chart?assetclass=stocks&fromdate=2020-08-24&todate=2020-09-03` | none (complete body) |
| `nasdaq_chart_IBM_daily_1990.json` | 1,805 | `GET https://api.nasdaq.com/api/quote/IBM/chart?assetclass=stocks&fromdate=1970-01-01&todate=2026-12-10  (history starts 1990-01-02; early rows have open '0')` | data.chart: kept first 3 + last 2 of 9303 |
| `nasdaq_chart_COMP_index_daily.json` | 1,611 | `GET https://api.nasdaq.com/api/quote/COMP/chart?assetclass=index&fromdate=1990-01-01&todate=2026-12-10` | data.chart: kept first 3 + last 3 of 9534 |
| `nasdaq_chart_AAPL_intraday_premarket.json` | 2,257 | `GET https://api.nasdaq.com/api/quote/AAPL/chart?assetclass=stocks  (captured 08:40 ET: overnight/pre-market session points)` | data.chart: kept first 4 + last 3 of 652; data.volumeChart: kept first 4 + last 3 of 652 |
| `nasdaq_chart_AAPL_intraday_regular.json` | 2,490 | `GET https://api.nasdaq.com/api/quote/AAPL/chart?assetclass=stocks  (captured during the regular session)` | data.chart: kept first 4 + last 4 of 703; data.volumeChart: kept first 4 + last 4 of 703 |
| `nasdaq_watchlist.json` | 1,974 | `GET https://api.nasdaq.com/api/quote/watchlist?symbol=aapl%7cstocks&symbol=msft%7cstocks&symbol=spy%7cetf&symbol=comp%7cindex  [pre-market capture]` | none (complete body) |
| `nasdaq_watchlist_regular.json` | 1,963 | `GET https://api.nasdaq.com/api/quote/watchlist?symbol=aapl%7cstocks&symbol=msft%7cstocks&symbol=spy%7cetf&symbol=comp%7cindex  [regular-session capture]` | none (complete body) |
| `nasdaq_quote_basic.json` | 1,369 | `GET https://api.nasdaq.com/api/quote/basic?symbol=aapl%7cstocks&symbol=msft%7cstocks&symbol=spy%7cetf&symbol=comp%7cindex` | none (complete body) |
| `nasdaq_dividends_AAPL.json` | 2,338 | `GET https://api.nasdaq.com/api/quote/AAPL/dividends?assetclass=stocks` | data.dividends.rows: kept first 5 + last 2 of 84 |
| `nasdaq_dividends_KO_not_available.json` | 654 | `GET https://api.nasdaq.com/api/quote/KO/dividends?assetclass=stocks&limit=9999  (NYSE-listed: no dividend history)` | none (complete body) |
| `nasdaq_summary_AAPL.json` | 1,485 | `GET https://api.nasdaq.com/api/quote/AAPL/summary?assetclass=stocks` | none (complete body) |
| `nasdaq_market_info.json` | 1,398 | `GET https://api.nasdaq.com/api/market-info  [pre-market capture]` | none (complete body) |
| `nasdaq_market_info_regular.json` | 1,390 | `GET https://api.nasdaq.com/api/market-info  [regular-session capture]` | none (complete body) |
| `nasdaq_screener_stocks_download.json` | 3,676 | `GET https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=25&offset=0&download=true` | data.rows: kept first 6 + last 2 of 7331 |
| `nasdaq_screener_etf_download.json` | 2,630 | `GET https://api.nasdaq.com/api/screener/etf?tableonly=true&limit=25&offset=0&download=true` | data.data.rows: kept first 6 + last 2 of 5515 |
| `nasdaq_autocomplete_appl.json` | 3,231 | `GET https://api.nasdaq.com/api/autocomplete/slookup/10?search=appl` | none (complete body) |
| `nasdaq_financials_AAPL_annual.json` | 14,876 | `GET https://api.nasdaq.com/api/company/AAPL/financials?frequency=1  (1 = annual, 2 = quarterly)` | none (complete body) |
| `nasdaq_company_profile_AAPL.json` | 1,432 | `GET https://api.nasdaq.com/api/company/AAPL/company-profile` | none (complete body) |
| `nasdaq_eps_AAPL.json` | 1,055 | `GET https://api.nasdaq.com/api/quote/AAPL/eps` | none (complete body) |
| `nasdaq_calendar_earnings.json` | 1,644 | `GET https://api.nasdaq.com/api/calendar/earnings?date=2026-12-10` | data.rows: kept first 4 of 38 |
| `nasdaq_calendar_dividends.json` | 1,975 | `GET https://api.nasdaq.com/api/calendar/dividends?date=2026-12-10` | data.calendar.rows: kept first 4 of 62 |
| `nasdaq_calendar_splits.json` | 1,532 | `GET https://api.nasdaq.com/api/calendar/splits?date=2026-12-10` | data.rows: kept first 8 of 22 |
| `nasdaq_news_AAPL.json` | 2,527 | `GET https://www.nasdaq.com/api/news/topic/articlebysymbol?q=aapl%7cstocks&offset=0&limit=5&fallback=true  (api.nasdaq.com 301-redirects here)` | data.rows: kept first 3 of 5 |
| `nasdaq_rss_AAPL.xml` | 2,449 | `GET https://www.nasdaq.com/feed/rssoutbound?symbol=AAPL` | kept first 2 of 15 <item> elements |
| `nasdaqtrader_nasdaqlisted.txt` | 906 | `GET https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt` | kept first 12 + last 2 of 5608 lines; last line is the 'File Creation Time' footer |
| `nasdaqtrader_otherlisted.txt` | 1,234 | `GET https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt` | kept first 14 + last 2 of 7718 lines; last line is the 'File Creation Time' footer |
| `nasdaqtrader_nasdaqtraded.txt` | 870 | `GET https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt` | kept first 10 + last 2 of 13324 lines; last line is the 'File Creation Time' footer |
| `sec_company_tickers.json` | 492 | `GET https://www.sec.gov/files/company_tickers.json  (headers: User-Agent: 'MarketDataResearch/1.0 (admin@example.com)' (declared UA with contact; browser/curl UAs get 403 on www.sec.gov))` | kept first 6 of 10338 entries (object keyed by row index) |
| `sec_company_tickers_exchange.json` | 425 | `GET https://www.sec.gov/files/company_tickers_exchange.json  (headers: User-Agent: 'MarketDataResearch/1.0 (admin@example.com)' (declared UA with contact; browser/curl UAs get 403 on www.sec.gov))` | data: kept first 8 of 10338 |
| `sec_submissions_AAPL_trimmed.json` | 2,637 | `GET https://data.sec.gov/submissions/CIK0000320193.json  (headers: User-Agent: 'MarketDataResearch/1.0 (admin@example.com)' (declared UA with contact; browser/curl UAs get 403 on www.sec.gov))` | filings.recent.*: kept first 4 of 1001 parallel-array entries |
| `sec_companyfacts_AAPL_trimmed.json` | 15,226 | `GET https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json  (headers: User-Agent: 'MarketDataResearch/1.0 (admin@example.com)' (declared UA with contact; browser/curl UAs get 403 on www.sec.gov))` | facts.us-gaap: kept 6 of 512 concepts; every units[*] array: kept last 5 facts |
| `sec_companyconcept_AAPL_Revenue.json` | 2,370 | `GET https://data.sec.gov/api/xbrl/companyconcept/CIK0000320193/us-gaap/RevenueFromContractWithCustomerExcludingAssessedTax.json  (headers: User-Agent: 'MarketDataResearch/1.0 (admin@example.com)' (declared UA with contact; browser/curl UAs get 403 on www.sec.gov))` | units.USD: kept first 2 + last 6 of 120 |
| `sec_frames_Assets_CY2025Q4I.json` | 1,179 | `GET https://data.sec.gov/api/xbrl/frames/us-gaap/Assets/USD/CY2025Q4I.json  (headers: User-Agent: 'MarketDataResearch/1.0 (admin@example.com)' (declared UA with contact; browser/curl UAs get 403 on www.sec.gov))` | data: kept first 5 of 6246 |
| `sec_ticker.txt` | 114 | `GET https://www.sec.gov/include/ticker.txt  (headers: User-Agent: 'MarketDataResearch/1.0 (admin@example.com)' (declared UA with contact; browser/curl UAs get 403 on www.sec.gov))` | kept first 10 of 12084 lines |
| `alphavantage_daily_IBM_demo.json` | 858 | `GET https://www.alphavantage.co/query?function=TIME_SERIES_DAILY&symbol=IBM&apikey=demo` | 'Time Series (Daily)': kept first 4 of 100 dates |
| `alphavantage_daily_adjusted_IBM_demo.json` | 1,239 | `GET https://www.alphavantage.co/query?function=TIME_SERIES_DAILY_ADJUSTED&symbol=IBM&apikey=demo` | 'Time Series (Daily)': kept first 4 of 100 dates |
| `alphavantage_intraday_IBM_demo.json` | 914 | `GET https://www.alphavantage.co/query?function=TIME_SERIES_INTRADAY&symbol=IBM&interval=5min&apikey=demo` | 'Time Series (5min)': kept first 4 of 100 dates |
| `alphavantage_global_quote_IBM_demo.json` | 320 | `GET https://www.alphavantage.co/query?function=GLOBAL_QUOTE&symbol=IBM&apikey=demo` | none (complete body) |
| `alphavantage_demo_key_rejected.json` | 218 | `GET https://www.alphavantage.co/query?function=TIME_SERIES_DAILY&symbol=AAPL&apikey=demo  (demo key only serves the documented example queries)` | none (complete body) |
| `alphavantage_dividends_IBM_demo.json` | 857 | `GET https://www.alphavantage.co/query?function=DIVIDENDS&symbol=IBM&apikey=demo` | data: kept first 4 + last 1 of 112 |
| `alphavantage_splits_IBM_demo.json` | 179 | `GET https://www.alphavantage.co/query?function=SPLITS&symbol=IBM&apikey=demo` | none (complete body) |
| `alphavantage_overview_IBM_demo.json` | 2,678 | `GET https://www.alphavantage.co/query?function=OVERVIEW&symbol=IBM&apikey=demo` | none (complete body) |
| `alphavantage_symbol_search_demo.json` | 546 | `GET https://www.alphavantage.co/query?function=SYMBOL_SEARCH&keywords=tesco&apikey=demo` | bestMatches: kept first 2 of 5 |
| `alphavantage_market_status_demo.json` | 699 | `GET https://www.alphavantage.co/query?function=MARKET_STATUS&apikey=demo` | markets: kept first 3 of 16 |
| `alphavantage_news_sentiment_AAPL_demo.json` | 1,631 | `GET https://www.alphavantage.co/query?function=NEWS_SENTIMENT&tickers=AAPL&apikey=demo` | feed: kept first 1 of 50 |
| `alphavantage_listing_status_demo.csv` | 850 | `GET https://www.alphavantage.co/query?function=LISTING_STATUS&apikey=demo` | kept first 12 of 14577 lines |
| `fred_fredgraph_multi_DGS3MO_DGS2_DGS10.csv` | 191 | `GET https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO,DGS2,DGS10&cosd=2026-12-01,2026-12-01,2026-12-01&coed=2026-12-09,2026-12-09,2026-12-09` | none (complete body) |
| `fred_fredgraph_indices_SP500_DJIA_NASDAQCOM_VIXCLS.csv` | 341 | `GET https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500,DJIA,NASDAQCOM,VIXCLS&cosd=2026-12-01,2026-12-01,2026-12-01,2026-12-01` | none (complete body) |
| `treasury_yield_sample.csv` | 1,244 | `GET https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/2026/all?type=daily_treasury_yield_curve&field_tdr_date_value=2026&page&_format=csv` | kept first 12 + last 3 of 236 lines |
| `treasury_yield_1990_sample.csv` | 461 | `GET https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/1990/all?type=daily_treasury_yield_curve&field_tdr_date_value=1990&page&_format=csv` | kept first 6 + last 2 of 251 lines; note the different (shorter) tenor column set |
| `treasury_bill_rates_sample.csv` | 782 | `GET https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/2026/all?type=daily_treasury_bill_rates&field_tdr_date_value=2026&page&_format=csv` | kept first 6 of 236 lines |
| `treasury_real_yield_sample.csv` | 223 | `GET https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/2026/all?type=daily_treasury_real_yield_curve&field_tdr_date_value=2026&page&_format=csv` | kept first 6 of 236 lines |
| `treasury_yield_sample.xml` | 3,761 | `GET https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month=202612` | kept first 2 of 7 <entry> elements |
| `fiscaldata_avg_interest_rates.json` | 2,798 | `GET https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/avg_interest_rates?sort=-record_date&page[size]=3` | none (complete body) |
| `nyfed_sofr_last5.json` | 1,366 | `GET https://markets.newyorkfed.org/api/rates/secured/sofr/last/5.json` | none (complete body) |
| `nyfed_effr_last5.json` | 1,616 | `GET https://markets.newyorkfed.org/api/rates/unsecured/effr/last/5.json` | none (complete body) |
| `ecb_eurofxref_daily.xml` | 1,547 | `GET https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml` | none (complete body) |
| `frankfurter_latest_USD.json` | 568 | `GET https://api.frankfurter.dev/v1/latest?base=USD` | none (complete body) |
| `coinbase_candles_BTC-USD.json` | 631 | `GET https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=3600  (rows: [time, low, high, open, close, volume], newest first)` | (root): kept first 8 + last 2 of 350 |
| `coinbase_candles_BTC-USD_1d_2015.json` | 393 | `GET https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=86400&start=2015-07-20T00:00:00Z&end=2015-08-10T00:00:00Z` | (root): kept first 5 + last 2 of 22 |
| `coinbase_ticker_BTC-USD.json` | 213 | `GET https://api.exchange.coinbase.com/products/BTC-USD/ticker` | none (complete body) |
| `coinbase_stats_BTC-USD.json` | 222 | `GET https://api.exchange.coinbase.com/products/BTC-USD/stats` | none (complete body) |
| `coinbase_products.json` | 1,493 | `GET https://api.exchange.coinbase.com/products` | (root): kept first 3 of 847 |
| `kraken_ohlc_XBTUSD_1h.json` | 687 | `GET https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=60  (rows: [time, open, high, low, close, vwap, volume, count])` | result.XXBTZUSD: kept first 4 + last 3 of 721 |
| `kraken_ticker.json` | 1,020 | `GET https://api.kraken.com/0/public/Ticker?pair=XBTUSD,ETHUSD,SOLUSD` | none (complete body) |
| `kraken_assetpairs.json` | 1,374 | `GET https://api.kraken.com/0/public/AssetPairs?pair=XBTUSD,ETHUSD` | none (complete body) |
| `bitstamp_ohlc_btcusd_1h.json` | 886 | `GET https://www.bitstamp.net/api/v2/ohlc/btcusd/?step=3600&limit=5` | none (complete body) |
| `bitstamp_ohlc_btcusd_1d_2012.json` | 805 | `GET https://www.bitstamp.net/api/v2/ohlc/btcusd/?step=86400&limit=5&start=1325376000` | none (complete body) |
| `bitstamp_ticker_btcusd.json` | 296 | `GET https://www.bitstamp.net/api/v2/ticker/btcusd/` | none (complete body) |
| `binance_vision_klines_BTCUSDT_1h.json` | 913 | `GET https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1h&limit=5` | none (complete body) |
| `binance_com_451_restricted.json` | 223 | `GET https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1h&limit=5  (HTTP 451 from this US datacenter IP)` | none (complete body) |
| `okx_candles_BTC-USDT_1H.json` | 648 | `GET https://www.okx.com/api/v5/market/candles?instId=BTC-USDT&bar=1H&limit=5` | none (complete body) |
| `okx_ticker_BTC-USDT.json` | 463 | `GET https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT` | none (complete body) |
| `gemini_candles_btcusd_1hr.json` | 308 | `GET https://api.gemini.com/v2/candles/btcusd/1hr  (rows: [time_ms, open, high, low, close, volume])` | (root): kept first 5 of 1463 |
| `bitfinex_candles_tBTCUSD_1h.json` | 274 | `GET https://api-pub.bitfinex.com/v2/candles/trade:1h:tBTCUSD/hist?limit=5  (rows: [mts, open, close, high, low, volume])` | none (complete body) |
| `coinpaprika_ticker_btc.json` | 962 | `GET https://api.coinpaprika.com/v1/tickers/btc-bitcoin` | none (complete body) |
| `coingecko_429_shared_ip.json` | 202 | `GET https://api.coingecko.com/api/v3/ping  (HTTP 429 from this shared datacenter IP)` | none (complete body) |
| `tencent_qt_multi_gbk.txt` | 2,361 | `GET https://qt.gtimg.cn/q=sh600519,sz000001,hk00700,usAAPL,sh000001  (body is GBK-encoded; bytes unmodified)` | none (complete body) |
| `tencent_qt_us20_gbk.txt` | 7,667 | `GET https://qt.gtimg.cn/q=usAAPL,usMSFT,...,usIWM (20 symbols)  (GBK-encoded; bytes unmodified)` | none (complete body) |
| `tencent_usfqkline_AAPL_qfq.json` | 1,758 | `GET https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=usAAPL.OQ,day,,,5,qfq  (rows: [date, open, close, high, low, volume])` | none (complete body) |
| `tencent_fqkline_hk00700_qfq.json` | 1,676 | `GET https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=hk00700,day,,,5,qfq` | none (complete body) |
| `tencent_fqkline_sh600519_qfq.json` | 1,985 | `GET https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh600519,day,,,5,qfq` | none (complete body) |
| `tencent_minute_usAAPL.json` | 2,146 | `GET https://web.ifzq.gtimg.cn/appstock/app/UsMinute/query?code=usAAPL.OQ  (rows: 'HHMM price cumulative_volume')` | data.usAAPL.OQ.data.data: kept first 5 + last 3 of 391 |
| `sina_hq_gb18030.txt` | 1,119 | `GET https://hq.sinajs.cn/list=sh600519,sz000001,hk00700,gb_aapl  with header 'Referer: https://finance.sina.com.cn/' (403 without it; GB18030-encoded; bytes unmodified)` | none (complete body) |
| `sina_us_dailyk_aapl.js` | 831 | `GET https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20x=/US_MinKService.getDailyK?symbol=aapl&___qn=3  (unadjusted daily bars since 1984)` | array: kept first 4 + last 4 of 10092 elements (byte-level cut) |
| `sina_us_mink_aapl_5m.js` | 762 | `GET https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20x=/US_MinKService.getMinK?symbol=aapl&type=5&___qn=3` | array: kept first 3 + last 3 of 1023 elements (byte-level cut) |
| `sina_cn_kline_sh600519.json` | 561 | `GET https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol=sh600519&scale=240&ma=no&datalen=5` | none (complete body) |
| `twelvedata_time_series_AAPL_demo.json` | 1,019 | `GET https://api.twelvedata.com/time_series?symbol=AAPL&interval=1day&outputsize=5&apikey=demo` | none (complete body) |
| `eodhd_eod_AAPL_demo.json` | 1,072 | `GET https://eodhd.com/api/eod/AAPL.US?api_token=demo&fmt=json&from=2026-12-01` | none (complete body) |
| `eodhd_realtime_AAPL_demo.json` | 223 | `GET https://eodhd.com/api/real-time/AAPL.US?api_token=demo&fmt=json` | none (complete body) |
| `openfigi_search_AAPL.json` | 1,056 | `POST https://api.openfigi.com/v3/search  body {"query":"AAPL","exchCode":"US"}  (keyless: 5 requests/min)` | data: kept first 3 of 100 |
| `googlenews_rss_AAPL.xml` | 3,522 | `GET https://news.google.com/rss/search?q=AAPL+stock&hl=en-US&gl=US&ceid=US:en` | kept first 2 of 100 <item> elements |
| `seekingalpha_rss_AAPL.xml` | 1,762 | `GET https://seekingalpha.com/api/sa/combined/AAPL.xml` | kept first 2 of 30 <item> elements |
| `sina_hq_us_regular_gb18030.txt` | 1,763 | `GET https://hq.sinajs.cn/list=gb_aapl,gb_msft,gb_brk.b,gb_spy,gb_$inx,gb_$dji,gb_$ixic  with header 'Referer: https://finance.sina.com.cn/'  (regular session, 09:31 ET; gb_brk.b comes back empty)` | none (GB18030 bytes unmodified) |
| `tencent_qt_us20_regular_gbk.txt` | 7,311 | `GET https://qt.gtimg.cn/q=usAAPL,usMSFT,usNVDA,usAMZN,usGOOGL,usMETA,usTSLA,usAVGO,usJPM,usV,usWMT,usXOM,usUNH,usKO,usDIS,usIBM,usBRK.B,usSPY,usQQQ,usIWM  (regular session, 09:31 ET)` | none (GBK bytes unmodified) |
| `tencent_minute_usAAPL_regular.json` | 2,085 | `GET https://web.ifzq.gtimg.cn/appstock/app/UsMinute/query?code=usAAPL.OQ  (regular session, 09:32 ET; rows: 'HHMM price cumulative_volume')` | none (response body unmodified) |
| `sina_us_mink_aapl_1m.js` | 1,214 | `GET https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20x=/US_MinKService.getMinK?symbol=aapl&type=1&___qn=3  (regular session, 09:31 ET)` | array of 1023 rows cut to the first 5 and last 5 (text slice, rows unmodified) |
| `sina_us_mink_aapl_60m.js` | 1,244 | `GET https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20x=/US_MinKService.getMinK?symbol=aapl&type=60&___qn=3  (regular session, 09:31 ET)` | array of 1023 rows cut to the first 5 and last 5 (text slice, rows unmodified) |
| `nasdaq_historical_AAPL_past_window_empty.json` | 180 | `GET https://api.nasdaq.com/api/quote/AAPL/historical?assetclass=stocks&fromdate=2024-01-02&todate=2024-03-01&limit=100  (past window: totalRecords 0)` | none (response body unmodified) |
| `nasdaq_realtime_trades_AAPL_regular.json` | 800 | `GET https://api.nasdaq.com/api/quote/AAPL/realtime-trades?&limit=5  (regular session, 09:31 ET: rows empty)` | none (response body unmodified) |
| `nasdaq_quote_info_COMP_index_regular.json` | 752 | `GET https://api.nasdaq.com/api/quote/COMP/info?assetclass=index  (regular session, 09:31 ET: still the previous close)` | none (response body unmodified) |

## 11. Risks

1. **Unofficial endpoints drift.** Nasdaq, Sina, Tencent (and Yahoo) are website back-ends without contract; field
   names, required headers or access rules can change overnight. Mitigation: per-provider fixtures from section 10 as
   contract tests, `SchemaChanged` circuit, two fallbacks per critical data type, synthetic mode.
2. **Network-dependent reachability.** Results here reflect one shared datacenter egress: Yahoo (429), Cboe (403),
   CoinGecko (429), GDELT (429), Bybit (403), binance.com (451), Stooq (TLS reset), Eastmoney (502/empty) failed for
   reasons tied to the address or region. A production deployment may see a different set. Mitigation: start-up
   self-test and `auto` mode; never hard-code assumptions about which provider works.
3. **Licensing.** None of the keyless equity sources grants redistribution rights. Risk grows with public or
   commercial deployments. Mitigation: low-frequency server-side caching, no bulk export, clear disclaimers, optional
   licensed providers.
4. **Data quality.** Zeros and float noise in old Nasdaq rows; isolated bad segments in Sina history; wrong
   `openingPrice` and stale pre-market `previousClosePrice` in Nasdaq `watchlist`; negative prices in Tencent's
   adjusted A-share series; vendors disagree on spin-off factors. Mitigation: validation rules of section 7.7,
   cross-source checks, deriving change/open from our own bars.
5. **Corporate actions.** The Nasdaq series is rewritten retroactively at each split; dividend history for
   NYSE-listed symbols is not available from Nasdaq's per-symbol endpoint. Mitigation: overlap check, ratio-based
   split detection, Tencent annotations and forward calendars, optional keyed vendor.
6. **Dependence on mainland-China hosts for fallbacks** (latency, GBK encodings, Referer rule, possible operator
   policy objections, availability from other regions unknown).
7. **Undocumented rate limits.** The tested pace (<= 4 requests/minute/host for quotes, 1 request per 3.5 s for
   history) is safe today; anything faster is unverified. This caps simultaneously "hot" symbols at roughly 100–200.
8. **No deep intraday history** without a key: replay at minute resolution relies on synthetic paths inside real
   daily bars (must be labelled) or on the platform's own recordings.
9. **Survivorship bias.** Universe files list only current listings; delisted symbols have no keyless price history,
   so long backtests are optimistic.
10. **Time-semantics traps.** "Fake-UTC" New York wall-clock epochs (Nasdaq intraday), Beijing-time and ET strings
    (Sina/Tencent), server-time "trade" stamps (Nasdaq watchlist), DST transitions, early closes.
11. **Calendar data ageing.** Holiday tables must be refreshed yearly (`XSHG` already ends in 2026).
12. **Operator configuration burden.** SEC needs a declared contact User-Agent; proxies and private CAs must be
    configurable; Nasdaq needs a browser-like agent while FRED rejects fake browser agents.

## 12. Sources

All live requests were made today, 2026-12-10, between 13:39 and 15:00 UTC from the research sandbox.

**A. Endpoints probed live (what each was used for)**

| URL (pattern) | Used for |
|---|---|
| `https://api.nasdaq.com/api/quote/{sym}/{info,chart,historical,dividends,summary,eps,extended-trading,realtime-trades}`, `/quote/{watchlist,basic,indices}`, `/quote/list-type/nasdaq100`, `/market-info`, `/calendar/{earnings,dividends,splits}`, `/company/{sym}/{financials,company-profile,sec-filings}`, `/analyst/{sym}/earnings-date`, `/screener/{stocks,etf}`, `/marketmovers`, `/autocomplete/slookup/10` | sections 3.1, 5, 9: schemas, depth, adjustment, timestamps, error model, bulk and polling runs |
| `https://www.nasdaq.com/api/news/topic/articlebysymbol`, `https://www.nasdaq.com/feed/rssoutbound?symbol=AAPL` | news (3.13) |
| `https://charting.nasdaq.com/data/charting/{intraday,historical}` | found blocked (403) |
| `https://www.nasdaqtrader.com/dynamic/SymDir/{nasdaqlisted,otherlisted,nasdaqtraded}.txt` | symbol universe (3.2) |
| `https://www.sec.gov/files/company_tickers.json`, `company_tickers_exchange.json`, `company_tickers_mf.json`, `https://www.sec.gov/include/ticker.txt`, `https://www.sec.gov/cgi-bin/browse-edgar?...output=atom` | ticker ↔ CIK maps, User-Agent policy test (3.3) |
| `https://data.sec.gov/submissions/CIK0000320193.json`, `https://data.sec.gov/api/xbrl/{companyfacts,companyconcept,frames}/...` | fundamentals schema (3.3) |
| `https://query1.finance.yahoo.com/v8/finance/chart/AAPL`, `https://query2.finance.yahoo.com/v8/finance/chart/AAPL` | Yahoo reachability (429) (3.4, 9.3) |
| `https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20x=/US_MinKService.{getDailyK,getMinK}`, `https://hq.sinajs.cn/list=...`, `https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData`, `https://quotes.sina.cn/cn/api/jsonp_v2.php/...`, `https://suggest3.sinajs.cn/suggest/type=&key=apple`, `https://finance.sina.com.cn/stock/hkstock/00700/klc_kl.js` | Sina bars and quotes (3.5), feasibility runs (9) |
| `https://qt.gtimg.cn/q=...`, `https://web.ifzq.gtimg.cn/appstock/app/{usfqkline,fqkline}/get`, `.../UsMinute/query`, `.../minute/query`, `https://ifzq.gtimg.cn/appstock/app/kline/mkline`, `https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get`, `https://smartbox.gtimg.cn/s3/` | Tencent quotes and bars (3.6), feasibility runs (9) |
| `https://push2.eastmoney.com/api/qt/{stock/get,ulist.np/get,clist/get}`, `https://push2his.eastmoney.com/api/qt/stock/kline/get`, `https://searchapi.eastmoney.com/api/suggest/get`, `https://datacenter-web.eastmoney.com/api/data/v1/get` | Eastmoney reachability (3.7) |
| `https://www.alphavantage.co/query?function=...&apikey=demo` | Alpha Vantage payloads with the public demo key (3.8) |
| `https://stooq.com/q/d/l/?s=aapl.us&i=d`, `https://stooq.com/q/l/?s=aapl.us,msft.us&f=sd2t2ohlcv&h&e=csv`, `https://stooq.pl/q/d/l/?s=aapl.us&i=d` | Stooq reachability (failed) (3.9) |
| `https://api.twelvedata.com/{time_series,quote,stocks}`, `https://eodhd.com/api/{eod,real-time}/AAPL.US?api_token=demo`, `https://financialmodelingprep.com/...apikey=demo` (401), `https://api.tiingo.com/tiingo/daily/aapl/prices` (403), `https://finnhub.io/api/v1/quote` (401), `https://api.polygon.io/v2/aggs/ticker/AAPL/prev` (401), `https://api.massive.com/v2/aggs/ticker/AAPL/prev` (401), `https://api.marketstack.com/v2/eod` (401), `https://data.alpaca.markets/v2/stocks/AAPL/bars/latest` (401), `https://cloud.iexapis.com/stable/stock/aapl/quote` (no connection) | keyed vendors: demo payloads and "key required" confirmation (3.10) |
| `https://fred.stlouisfed.org/graph/fredgraph.csv?id=...`, `https://api.stlouisfed.org/fred/series/observations` (400 without key) | FRED CSV behaviour (3.11.1) |
| `https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/...`, `.../interest-rates/pages/xml?data=...`, `https://api.fiscaldata.treasury.gov/services/api/fiscal_service/{v2/accounting/od/avg_interest_rates,v1/accounting/od/auctions_query}` | Treasury rates (3.11.2, 3.11.4) |
| `https://markets.newyorkfed.org/api/rates/{secured/sofr,unsecured/effr}/last/5.json`, `/rates/all/latest.json`, `/rates/secured/sofr/search.json` | SOFR/EFFR (3.11.3) |
| `https://api.frankfurter.dev/v1/latest?base=USD`, `https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml` | FX reference rates (3.11.4) |
| `https://api.exchange.coinbase.com/products[...]`, `https://api.coinbase.com/v2/prices/BTC-USD/spot`, `https://api.coinbase.com/api/v3/brokerage/market/products`, `https://api.kraken.com/0/public/{OHLC,Ticker,AssetPairs,Time}`, `https://www.bitstamp.net/api/v2/{ohlc,ticker}/btcusd/`, `https://api.binance.com/api/v3/klines` (451), `https://data-api.binance.vision/api/v3/{klines,ticker/price}`, `https://api.binance.us/api/v3/klines`, `https://www.okx.com/api/v5/market/{candles,ticker}`, `https://api.bybit.com/v5/market/kline` (403), `https://api.gemini.com/v2/candles/btcusd/1hr`, `https://api-pub.bitfinex.com/v2/candles/trade:1h:tBTCUSD/hist`, `https://api.kucoin.com/api/v1/market/candles`, `https://api.coingecko.com/api/v3/ping` (429), `https://api.coinpaprika.com/v1/tickers/btc-bitcoin`, `https://min-api.cryptocompare.com/data/v2/histoday` (401) | crypto (3.12) |
| `https://news.google.com/rss/search?q=AAPL+stock&hl=en-US&gl=US&ceid=US:en`, `https://www.bing.com/news/search?q=AAPL+stock&format=rss`, `https://seekingalpha.com/api/sa/combined/AAPL.xml`, `https://feeds.content.dowjones.io/public/rss/mw_topstories`, `https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114` (403), `https://api.gdeltproject.org/api/v2/doc/doc` (429) | news (3.13) |
| `https://cdn.cboe.com/api/global/delayed_quotes/...` → `https://cdn-api.cboe.com/...` (403), `https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv`, `https://cdn-api.cboe.com/api/us/equities/market-statistics/cboe-listed-symbols/bzx/cboe-listed-symbols.csv`, `https://api.openfigi.com/v3/search` | Cboe reachability, OpenFIGI (3.14) |

**B. Documentation and terms pages**

| URL | Used for |
|---|---|
| `https://www.sec.gov/os/accessing-edgar-data`, `https://www.sec.gov/about/developer-resources` | SEC fair-access policy (declared User-Agent format, 10 requests/s), API descriptions, bulk files |
| `https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs` | symbol directory field definitions |
| `https://fred.stlouisfed.org/docs/api/terms_of_use.html` | FRED API terms and required notice |
| `https://docs.cdp.coinbase.com/exchange/rest-api/rate-limits`, `https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles` | Coinbase Exchange public limits, candle granularities, 300-row cap |
| `https://docs.kraken.com/api/docs/rest-api/get-ohlc-data`, `https://docs.kraken.com/api/docs/guides/spot-rest-ratelimits` | Kraken OHLC 720-row limit, intervals |
| `https://docs.coingecko.com/reference/common-errors-rate-limit` | CoinGecko keyless throttling |
| `https://www.alphavantage.co/support/#api-key` (and the Alpha Vantage documentation/premium pages) | free-key limit, premium functions |
| `https://twelvedata.com/pricing`, `https://www.tiingo.com/about/pricing`, `https://eodhd.com/pricing`, `https://marketstack.com/pricing` | free-tier limits and licence notes (3.10) |
| `https://massive.com/pricing`, `https://site.financialmodelingprep.com/developer/docs/pricing`, `https://finnhub.io/docs/api/rate-limit` | attempted; content not retrievable (JS-rendered or 403) → limits marked unverified |
| `https://help.yahoo.com/kb/finance` | Yahoo terms context |

**C. Registries and source code**

| URL | Used for |
|---|---|
| `https://pypi.org/pypi/<package>/json` (yfinance, akshare, pandas-datareader, exchange-calendars, pandas-market-calendars, curl-cffi, httpx, requests, pandas, numpy, ccxt, edgartools, massive, polygon-api-client, alpha-vantage, fredapi, tiingo, finnhub-python, yahooquery, tushare, baostock) | latest versions, release dates, dependencies |
| `https://github.com/ranaroussi/yfinance` (source of 1.8.0 installed from PyPI; issues #2128, #2297, #2404, #2422, #2456, #2480; discussion #2431; `CHANGELOG.rst`) | Yahoo endpoint inventory, cookie/crumb flow, 429 behaviour, rate-limit reports |
| `https://github.com/akfamily/akshare` (1.20.76 installed from PyPI) | function inventory and back-end hosts |
| `https://github.com/lexiforest/curl_cffi`, `https://pandas-datareader.readthedocs.io/en/latest/` | background on impersonation and reader back-ends |
| `exchange_calendars` 4.13.4 and `pandas_market_calendars` 5.7.1 installed in a scratch virtual environment | calendar coverage checks (section 4) |

**D. Third-party pages (only for claims marked [I])**

`https://apicostcalc.com/blog/polygon-massive-rebrand-api-pricing.html`, `https://apis.io/plans/polygon/polygon-plans-pricing/`,
`https://apis.io/rate-limits/polygon/polygon-rate-limits/`, `https://qveris.ai/guides/polygon-pricing-optimized/` —
Polygon.io → Massive rename and free-tier limits.

## 13. Unverified / open questions

1. **Yahoo Finance**: nothing could be verified live (HTTP 429 throughout). The endpoint inventory, response shape,
   adjustment semantics and intraday look-back windows come from the `yfinance` 1.8.0 source. Whether Yahoo works
   from the eventual production egress is unknown.
2. **Nasdaq API limits**: no documented rate limit; the real threshold, the maximum number of symbols per
   `watchlist` call (20 verified) and behaviour under sustained multi-hour polling are unknown.
3. **Nasdaq quirks not fully characterised**: the exact rule behind `historical` returning zero rows for past
   windows; whether the long-range `chart` failure for `BRK.B`/`BF.B` is permanent; content of `realtime-trades`
   later in the session; behaviour on early-close days and holidays; the time at which today's daily bar appears in
   `chart`/`historical` after the close (the test ended in the first half hour of the session).
4. **After-hours behaviour (16:00–20:00 ET)** of Nasdaq and Sina quotes was not observed; only the pre-market and
   the start of the regular session were. That of Tencent is described in section 3.6.1. In particular it is unknown
   whether the previous close of a quote stays that of the day before or becomes the close of the day itself; the
   market data service accepts both (`docs/design/02-market-data.md` §5).
5. **Sina/Tencent**: batch-size limits beyond 20 symbols; the Sina `hq` code for class shares (`gb_brk.b` is empty);
   `getMinK` types 15 and 30; Nasdaq-100 index codes; the volume basis of Tencent `qfq` bars; reachability and
   latency from non-US regions; long-term stability of the `Referer` rule.
6. **Dividends for NYSE-listed symbols**: Tencent kline annotations were checked only for AAPL (which matched
   Nasdaq); completeness and accuracy across the universe are unverified.
7. **Stooq**: unreachable (TLS reset), so its depth, adjustment and current download rules are unknown.
8. **Cboe**: blocked from this address; reachability from other networks unknown. No keyless intraday VIX/SPX source
   was found other than Sina/Tencent index quotes.
9. **Keyed vendors**: no real keys were used. Free-tier numbers for Massive are from third-party pages; Finnhub,
   Financial Modeling Prep and Alpaca free-tier limits are unverified; Alpha Vantage `outputsize=full` and the
   adjusted-daily function on free keys are unverified.
10. **FRED graph CSV**: an undocumented download endpoint — acceptable automated-use frequency and long-term
    stability are unknown; the exact years in which Treasury added the 2-month, 4-month and 1.5-month columns are
    from memory.
11. **Library licences** other than `yfinance` and `akshare` were not re-read from package metadata today.
12. **Tencent adjusted series**: the precise adjustment formula is unknown (0.7 % deviation from the multiplicative
    recipe over 14 years; negative prices for an A-share).
13. **OpenFIGI** mapping-endpoint limits and **Twelve Data** default adjustment were not verified.
14. **Regional licensing**: no legal review was performed; the statements on terms of use summarise what the pages
    and feeds themselves say.
15. **Synthetic generator**: the prototype uses a weekday calendar and no corporate actions; the statistical figures
    come from one seed.
