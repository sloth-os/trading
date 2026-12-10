# Track 3 — Simulator and Backtesting Engineering Reference

Status: WORK IN PROGRESS (skeleton + first verified findings; sections are being filled in incrementally).
Research date: 2026-12-10. Evidence labels used throughout: **[verified-live]** (fetched or computed in this
session), **[documented]** (taken from vendor/regulator documentation or literature, not re-fetched), **[inferred]**
(engineering judgement).

## Outline

1. Order lifecycle, order types and fill models
2. Accounts: cash, margin, shorts, fractional shares, settlement, PDT, corporate actions
3. Adjusted vs raw prices
4. Backtest engine design
5. Performance and risk formulas with test vectors
6. Technical indicators: definitions, seeding conventions, test vectors
7. Market calendars and sessions
8. Declarative strategy DSL (JSON spec + expression grammar)
9. Appendices (verification code), Sources, Unverified / open questions

## First verified findings (to be expanded in the sections below)

### Paper-broker fill simulation (Alpaca) [verified-live]

Source: https://docs.alpaca.markets/docs/paper-trading and https://docs.alpaca.markets/docs/orders-at-alpaca

- Paper orders are matched against the real-time NBBO; "orders are filled only when they become marketable".
- A non-marketable buy limit fills once its limit reaches the best ask; a sell limit once it reaches the best bid.
- Eligible orders "receive partial fills for a random size 10% of the time"; the remainder is re-evaluated.
- Order quantity is NOT checked against NBBO size (unlimited liquidity at the touch).
- NOT simulated: market impact, information leakage, latency slippage, queue position, price improvement,
  regulatory fees, dividends, borrow fees. Default starting balance USD 100,000.
- Order types: market, limit, stop, stop_limit, trailing_stop. TIF: day, gtc (auto-cancelled after 90 days),
  opg, cls, ioc, fok. Extended hours: limit orders only, TIF day or gtc, `extended_hours=true`.
- Price increments: >= USD 1.00 max 2 decimals; < USD 1.00 max 4 decimals (otherwise rejected).
- Stops elect on the consolidated last trade (sell stop: trade at or below stop; buy stop: at or above) and become
  market orders; stop-limit becomes a limit order.
- Bracket: exit legs only become active once the entry is completely filled; take-profit must be above the stop
  for a buy bracket; cancelling one leg cancels the others; partial fill of take-profit reduces the stop quantity.
- Trailing stop: `hwm` (high-water mark) tracked since submission; sell stop = hwm - trail_price or
  hwm * (1 - trail_percent/100); does not trigger outside regular hours.
- Buying-power check for opening shorts values the order at max(limit price, 1.03 * ask) * qty.

### Pattern day trader rule: REPLACED in 2026 [verified-live]

Source: FINRA Regulatory Notice 26-10 (https://www.finra.org/rules-guidance/notices/26-10)

- SEC approved SR-FINRA-2025-017 on 2026-04-14 (Exchange Act Release No. 105226, 91 FR 20731).
- Effective 2026-06-04; phase-in period ends 2027-10-20.
- The day-trading margin requirements of FINRA Rule 4210 are replaced "in their entirety", including the
  day-trade counting used to designate a "pattern day trader" and the USD 25,000 PDT minimum equity.
- New intraday margin standard (Rule 4210(d)(2)): an "intraday margin deficit" is the highest deficiency after an
  "IML-reducing transaction"; must be satisfied "as promptly as possible"; a 90-calendar-day restriction applies
  only to customers who make a practice of not satisfying deficits by the fifth business day; de-minimis
  exception: lesser of 5% of account equity or USD 1,000.
- Consequence for the simulator: do NOT implement the legacy 4-day-trades-in-5-days / USD 25k rule as default.

### Regulatory fees on sells [verified-live, partly open]

- SEC Section 31 fee: USD 20.60 per million of sale proceeds from 2026-04-04 (SEC Fee Rate Advisory 2026-2).
- FINRA TAF (covered equities): USD 0.000195 per share, max USD 9.79 per trade for 2026 (status of the proposed
  Q4-2026 pause, SR-FINRA-2026-021, still to be confirmed).

### NYSE calendar 2026-2027 [verified-live]

Source: https://www.nyse.com/markets/hours-calendars

- 2026 holidays: Jan 1, Jan 19, Feb 16, Apr 3, May 25, Jun 19, Jul 3 (observed), Sep 7, Nov 26, Dec 25.
  Early closes 13:00 ET: Nov 27, Dec 24.
- 2027 holidays: Jan 1, Jan 18, Feb 15, Mar 26, May 31, Jun 18 (observed), Jul 5 (observed), Sep 6, Nov 25,
  Dec 24 (observed). Early close 13:00 ET: Nov 26.
- Core session 09:30-16:00 ET; NYSE Arca early session 04:00-09:30, late session 16:00-20:00, overnight session
  21:00-04:00 ET.

### Tooling versions resolved live from PyPI (2026-12-10) [verified-live]

numpy 2.5.5, pandas 3.1.2, scipy 1.18.1, TA-Lib 0.8.4 (binary wheels, bundles the C library), pandas-ta
0.4.71b0 (beta, requires numba), pandas-ta-classic 0.9.0 (MIT fork), exchange-calendars 4.13.4,
pandas-market-calendars 5.7.1, backtesting 0.6.6 (AGPL-3.0), vectorbt 1.2.2, lark 1.3.1.

## Sections 1-8

(pending — being written)

## Sources

(pending)

## Unverified / open questions

(pending)
