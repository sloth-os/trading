# Simulator and quant engine: rules and formulas checked against their sources

Section 1 was written before the platform was designed (December 2026) and is a proposal: how orders could work, after a survey of
other simulators. Sections 2 to 6 were written on 22 December 2026, after the platform was built. They compare its
rules and formulas with regulators, papers and documentation, and give test vectors. What the platform does is specified
in [`03-simulator.md`](../design/03-simulator.md) and [`04-quant.md`](../design/04-quant.md).

## Findings

1. **The formulas are right.** Every measure and indicator that was checked follows a published definition. The platform reproduces the
   printed example of the Deflated Sharpe Ratio paper (0.9004, 0.9505, 0.9505) and the two printed examples of the
   minimum backtest length.
2. **Two defects were found and fixed.** The benchmark in an account's report left out its dividends, although the account
   receives them, so an account that simply held the index seemed to beat it by the dividend yield every year (section 3.2). And an account's return was
   annualized after 30 days, which turns a good month into a spectacular year (section 3.3).
3. **The rule on pattern day trading is gone.** Since 4 June 2026 the 25,000 dollar minimum and the count of day trades no longer exist.
   An intraday margin requirement replaces them; brokers may phase it in until 20 October 2027. The documentation still named the old rule and was corrected.
4. **Some simplifications favour the trader and were not written down.** The important ones are the low margin on
   cheap short positions, the borrow fee on the plain market value and the missing regulatory fees on sales. They are now stated in the
   design document or the user guide. The missing settlement delay was already documented.
5. **The Deflated Sharpe Ratio is a strict test here, not a complete one.** It treats all parameter sets as independent, which makes it
   harder to pass. It counts the earlier tries of the same strategy, but not those of a similar idea under another name. The probability of backtest overfitting is not computed.

**How to read the marks.** [V]: read on the linked page. [D]: stated by a secondary source only. [I]: our own inference. Verdicts: *same*;
*simplified* (deliberate, with the place where it is documented); *defect* (with the fix). Line numbers are those of 22 December 2026 in
`backend/app`; `book.py` and `matching.py` are in `engine`, `metrics.py` and `optimize.py` in `quant`, `functions.py` in `quant/expr`, `snapshots.py` in `sim`.

## 1. Order lifecycle, order types and fill models

### 1.1 How mainstream simulators fill orders (survey)

| Simulator | Price source | Fill rule | Liquidity model | Explicitly not modelled | Evidence |
|---|---|---|---|---|---|
| Alpaca paper trading | Real-time NBBO (free paper-only accounts are entitled to IEX data only) | "Orders are filled only when they become marketable": buy at the ask, sell at the bid; a resting buy limit fills once the best ask reaches the limit | Order quantity "is not checked against the NBBO quantities"; a random-size partial fill is produced "10% of the time", the rest is re-evaluated | Market impact, information leakage, latency slippage, queue position, price improvement, regulatory fees, dividends, borrow fees (listed as "coming soon"). Default balance USD 100,000 | [verified-live] docs.alpaca.markets/docs/paper-trading |
| Interactive Brokers paper account | Live market data of the linked account | Simulated; IBKR states the paper account "is a simulator with no execution or clearing abilities" and that order execution "may vary" from live; margin, leverage and maintenance margin are simulated | Top-of-book only, stops and complex types always simulated by IB (from memory of the IBKR limitations FAQ) | Mutual funds unsupported; some exchange-directed order behaviour differs | [verified-live] for the quoted statements (search result of the IBKR FAQ); the top-of-book detail is [documented, not re-fetched] |
| TradingView Paper Trading | Chart feed (bid/ask when the feed has it) | Buys fill at ask, sells at bid; stop becomes market when the stop price is reached | Unlimited | Depth, queue, impact | [inferred from third-party summaries of TradingView help pages; official page not parsed in this session] |
| TradingView Strategy Tester ("broker emulator") | OHLC bars | Earliest fill is "the next available tick", i.e. the open of the following bar by default. Intrabar path: if the open is closer to the high than to the low the emulator assumes open -> high -> low -> close, otherwise open -> low -> high -> close. It assumes "no gaps exist inside each chart bar". Limit orders fill "at that value or a better price"; after a gap between bars the order fills "at the opening price of the bar following the gap" | Unlimited; Bar Magnifier replays lower-timeframe bars; slippage in ticks is added to market and stop fills; `backtest_fill_limits_assumption` requires price to exceed a limit by N ticks | Queue, impact | [verified-live] tradingview.com/pine-script-docs/concepts/strategies |
| freqtrade backtesting | OHLCV candles | Entries at the open; "All orders are filled at the requested price (no slippage) as long as the price is within the candle's high/low range"; "Stoploss exits happen exactly at stoploss price, even if low was lower"; "Low happens before high for stoploss, protecting capital first"; trailing stop: "High happens first - adjusting stoploss", then "Low uses the adjusted stoploss"; same-candle evaluation sequence: exit signal, stoploss, ROI, trailing stoploss | Unlimited | Slippage | [verified-live] freqtrade.io/en/stable/backtesting |
| Zipline (zipline-reloaded 3.2.1) | Bars | Market orders fill on the next bar; default equity slippage `FixedBasisPointsSlippage(basis_points=5, volume_limit=0.1)`; `VolumeShareSlippage(volume_limit=0.025, price_impact=0.1)` moves price by `price_impact * volume_share^2` | Volume-capped partial fills carried to later bars | Queue | [documented, from memory of the Zipline API reference; defaults not re-fetched] |
| backtesting.py 0.6.6 | Bars | Market orders fill at the next bar open (or the current close with `trade_on_close=True`); `spread` and `commission` parameters | Unlimited | Partial fills | [documented, from memory] |
| Investopedia Simulator | Delayed quotes | Orders are executed against delayed prices (about 15-20 minutes); orders placed while the market is closed queue for the next session; game creators can set minimum price, per-position concentration and daily-volume limits | Game-level caps | - | [documented, from memory; not re-verified] |

Lessons that drive the design below:

1. Every mainstream simulator fills market orders at the far touch (or next bar open) and ignores queue position. This is the accepted baseline; users will not expect more.
2. Unlimited liquidity is the norm and it is the main exploit in paper-trading contests (buying an illiquid stock at its last print). Liquidity caps are cheap and close that hole.
3. The better backtesters resolve intrabar ambiguity pessimistically (freqtrade) or with an explicit, documented heuristic (TradingView). Silent optimism is the classic bug.
4. Paper brokers typically skip dividends, borrow fees and regulatory fees. Modelling them is cheap once corporate actions are stored, and makes long-horizon paper accounts track reality.

### 1.2 Design decisions (summary)

- **One matching engine, two drivers.** Live paper trading and backtests/historical replay call the same pure function `match(order, price_event, config) -> list[Fill]`. A live quote is normalised to a degenerate bar (`open = high = low = close = last`). This guarantees backtest/paper parity and makes the fill model unit-testable with plain tuples.
- **Deterministic.** No randomness in the default model (Alpaca-style random partial fills are optional and, when enabled, must be seeded from the order id).
- **No look-back.** An order may only match price events whose source timestamp is later than the moment the order became working. A market order placed on bar *t* fills at the open of bar *t+1*.
- **Pessimistic on ambiguity.** When a single bar cannot tell which of two outcomes happened first, the outcome that is worse for the account is assumed (section 1.8).
- **Limit-or-better, stop-at-open-when-gapped.** Limits never fill worse than the limit; stops fill at the stop price unless the event opens beyond it, in which case they fill at the open.
- **Money is exact.** Cash, prices and fees are `Decimal` (persisted as integer micro-units or TEXT in SQLite, `NUMERIC` in Postgres); quantities are `Decimal` with 9 fractional digits. Vectorised backtests may use `float64` and round at the ledger boundary; analytics always use floats.

### 1.3 Order data model

| Field | Type | Notes |
|---|---|---|
| `id` | UUID | Server-generated |
| `client_order_id` | string <= 128, unique per account | Idempotency key: a repeated submit with the same key returns the existing order |
| `account_id`, `instrument_id`, `symbol` | | Positions and orders reference the stable `instrument_id`, never the ticker |
| `side` | `buy` / `sell` | The position effect (`buy_to_open`, `sell_to_close`, `sell_to_open`, `buy_to_cover`) is derived at validation time; one order has exactly one effect (no long-to-short flips in one order) |
| `qty` xor `notional` | Decimal | `notional` only for market DAY orders (fractional) |
| `type` | `market`, `limit`, `stop`, `stop_limit`, `trailing_stop` | |
| `limit_price`, `stop_price` | Decimal | Required by type |
| `trail_price` xor `trail_percent`, `hwm` | Decimal | Trailing stop: `hwm` is the high-water mark (low-water mark for buy trailing stops) since the order became working |
| `time_in_force` | `day`, `gtc`, `ioc`, `fok`, `opg`, `cls` | Section 1.6 |
| `extended_hours` | bool | Only limit + `day`/`gtc` |
| `order_class` | `simple`, `bracket`, `oco`, `oto` | `parent_id` links child legs |
| `status` | enum | Section 1.4 |
| `filled_qty`, `filled_avg_price` | Decimal | Volume-weighted over fills |
| `stop_triggered_at` | timestamp or null | Stop elected; status stays `new` |
| `created_at`, `working_at`, `filled_at`, `canceled_at`, `expired_at`, `expires_at` | timestamps (UTC) | |
| `replaces`, `replaced_by` | UUID or null | Cancel/replace chain |
| `reject_reason`, `cancel_reason` | machine code + message | |
| `source` | `manual`, `strategy:<id>`, `liquidation`, `corporate_action` | Audit trail |

Each execution is a `Fill` row: `id, order_id, ts, qty, price, reference_price, slippage_bps, commission, reg_fees, price_event_ref` (the quote timestamp or bar key that produced it). Position, cash and lot changes are derived from fills only (event sourcing: the ledger can be rebuilt from fills + cash events).

### 1.4 State machine

States (a subset of Alpaca's, which has 16; the asynchronous `pending_*`, `done_for_day`, `stopped`, `suspended`, `calculated` states are unnecessary in a synchronous simulator):

| State | Meaning | Terminal |
|---|---|---|
| `accepted` | Validated and stored, not yet working (market closed, or waiting for the opening/closing auction) | no |
| `held` | Child leg of a bracket/OTO waiting for its parent to fill | no |
| `new` | Working: eligible for matching | no |
| `partially_filled` | Working with `0 < filled_qty < qty` | no |
| `filled` | Completely filled | yes |
| `canceled` | Cancelled by the user or by the system (`cancel_reason`) | yes |
| `expired` | Time-in-force elapsed | yes |
| `rejected` | Failed validation at submission (never used after acceptance) | yes |
| `replaced` | Superseded by `replaced_by` | yes |

| From | Event | To |
|---|---|---|
| (submit) | validation error | `rejected` |
| (submit) | valid, session not open for this order | `accepted` |
| (submit) | valid, session open | `new` |
| (submit of a bracket/OTO) | child legs | `held` |
| `accepted` | eligible session opens | `new` |
| `held` | parent `filled` | `new` (or `accepted` when the market is closed) |
| `held` | parent `canceled` / `expired` / `rejected` | `canceled` (`parent_closed`) |
| `new`, `partially_filled` | partial execution | `partially_filled` |
| `new`, `partially_filled` | remaining quantity executed | `filled` |
| `accepted`, `held`, `new`, `partially_filled` | user cancel | `canceled` (`user`) |
| `accepted`, `held`, `new`, `partially_filled` | user replace accepted | `replaced` (new order inherits `filled_qty`) |
| `new`, `partially_filled` | DAY at session close; GTC at `expires_at`; OPG/CLS after its auction | `expired` |
| `new`, `partially_filled` | IOC remainder; FOK not fully fillable | `canceled` (`ioc_remainder`, `fok_unfillable`) |
| `new` (OCO/bracket exit leg) | sibling leg `filled` | `canceled` (`oco`) |
| `new`, `partially_filled` | insufficient buying power at fill time | fill affordable quantity, then `canceled` (`insufficient_buying_power`) |
| any non-terminal | reverse split, delisting, instrument halted permanently | `canceled` (`corporate_action`) |
| any non-terminal | forward split or stock dividend | unchanged state; quantity and prices adjusted in place, an `order_adjusted` audit event is written |
| any non-terminal | forced liquidation of the account | `canceled` (`liquidation`) |

Invariants: `filled_qty <= qty`; terminal states never change; `rejected` implies no fills; `filled_avg_price` is null iff `filled_qty == 0`.

### 1.5 Validation at submission

| Rule | Error code |
|---|---|
| Instrument exists, is active and tradable; not halted/delisted | `instrument_not_tradable` |
| Exactly one of `qty` / `notional`; value > 0; `qty` has <= 9 decimals; `notional` >= 1.00 | `invalid_quantity` |
| Fractional or notional orders: `market` + `day` only in v1 (Alpaca allows market/limit/stop/stop-limit with DAY) | `fractional_not_supported_for_order_type` |
| Required prices present for the type; all prices > 0 | `missing_price` |
| Tick size: price >= 1.00 has at most 2 decimals, price < 1.00 at most 4 (Alpaca rejects otherwise) [verified-live] | `invalid_price_increment` |
| `stop_limit`: buy requires `limit_price >= stop_price`, sell requires `limit_price <= stop_price` | `invalid_stop_limit_prices` |
| Stop direction: buy stop must be above, sell stop below the current reference price | `stop_would_trigger_immediately` |
| Trailing stop: exactly one of `trail_price` / `trail_percent`, > 0; `trail_percent` < 100; TIF `day` or `gtc`; not a bracket leg | `invalid_trail` |
| TIF compatibility: `ioc`/`fok` only market/limit; `opg`/`cls` only market/limit and whole auction rules; `extended_hours` only limit with `day`/`gtc` | `invalid_time_in_force` |
| `opg` not accepted 09:28-19:00 ET, `cls` not accepted 15:50-19:00 ET (Alpaca cut-offs) [verified-live] | `auction_cutoff_passed` |
| Bracket: buy entry requires `take_profit.limit_price > stop_loss.stop_price`, and the stop at least 0.01 below the base price (entry limit or current price); mirrored for sells | `invalid_bracket_prices` |
| Sell: quantity <= long position minus quantity reserved by other open sell orders; otherwise it is a short sale (next rule) | `insufficient_position` |
| Short sale: margin account, equity >= 2,000, instrument shortable, whole shares only, no position flip in one order | `short_not_allowed` |
| Buying power: order cost at the reservation price <= available buying power | `insufficient_buying_power` |
| Liquidity guard: cumulative quantity today in this symbol <= `max_adv_fraction` x 20-day average daily volume (default 10 %) | `exceeds_liquidity_limit` |
| Wash-trade guard (optional): no opposite-side open order of the same account that the new order could cross | `potential_wash_trade` |
| Account state: not in `liquidation`, not `restricted` for opening trades | `account_restricted` |

Reservation price for the buying-power check: limit orders use the limit price; market buys use `last x (1 + collar)` and opening short sales use `max(limit, last x (1 + collar))` with `collar = 0.03` (Alpaca values opening shorts at `MAX(limit price, 3% above current ask) x quantity` [verified-live]; reusing 3 % for market buys is [inferred]). Open buy and short orders reserve buying power; closing orders release it only when they fill.

### 1.6 Time in force

| TIF | Semantics in the simulator | Reference behaviour |
|---|---|---|
| `day` | Working during the regular session of the submission day (or the next session if submitted after the close). Expires at the close (16:00 ET, or the early close). With `extended_hours` it is also working 04:00-09:30 and 16:00-20:00 ET and expires at 20:00 | Alpaca [verified-live] |
| `gtc` | Carries across sessions; `expires_at = created_at + 90 calendar days` | Alpaca cancels GTC orders 90 days after creation, job at 16:15 ET [verified-live] |
| `ioc` | Evaluated once against the first eligible price event; any unfilled remainder is cancelled | |
| `fok` | Evaluated once; fills only if the whole quantity can fill (liquidity cap included), otherwise cancelled | |
| `opg` | Fills only at the official opening price of the next regular session (daily bar open in bar mode); limit-on-open fills if the open is at or better than the limit; otherwise expires | Alpaca MOO/LOO [verified-live] |
| `cls` | Fills only at the official closing price (daily bar close in bar mode); limit-on-close analogous | Alpaca MOC/LOC [verified-live] |

Crypto instruments: only `gtc` and `ioc` (Alpaca) and the session never closes.

### 1.7 Matching rules

#### 1.7.1 The price event

```text
PriceEvent {
  instrument_id, ts_start, ts_end,          # source (exchange) timestamps, UTC
  open, high, low, close, volume | null,
  bid | null, ask | null,                   # only for quote-type events
  kind: "quote" | "bar",                    # a quote has open = high = low = close = last
  session: "regular" | "pre" | "post",
  is_session_first: bool                    # first regular-session event of the day for this instrument
}
```

Reference prices when no bid/ask is available: `ask_est = last x (1 + h)`, `bid_est = last x (1 - h)` where `h` is the assumed half-spread (section 1.10). Stops are elected on trade prices (`last`, bar `high`/`low`), never on bid/ask, mirroring exchange practice (Alpaca: a sell stop elects on a consolidated print at or below the stop price).

Live polling refinement: if the quote source exposes the running day high/low, the poller must synthesise `high`/`low` of the interval since the previous poll (`high = max(last, day_high if it increased)`), otherwise touches between polls are missed. When 1-minute bars are available they supersede polled quotes for matching.

#### 1.7.2 Fill price table (prices before slippage; `O,H,L,C` are the event's prices)

| Order (side) | Condition, evaluated in this order | Reference fill price |
|---|---|---|
| Market (buy / sell) | first eligible event | quote: `ask` / `bid` (or the estimates); bar: `O` |
| Limit buy at `P`, marketable on arrival (quote mode, `ask <= P`) | immediately | `ask` (price improvement versus the limit) |
| Limit buy at `P`, resting | 1. `is_session_first` and `O <= P` | `O` (opening gap in the buyer's favour) |
| | 2. `L <= P` (rule `touch`) or `L < P` (rule `through`) | `P` |
| Limit sell at `P`, resting | 1. `is_session_first` and `O >= P` | `O` |
| | 2. `H >= P` (`touch`) or `H > P` (`through`) | `P` |
| Stop sell at `S` | 1. `O <= S` (any event: gap through the stop) | `O` |
| | 2. `L <= S` | `S` |
| Stop buy at `S` | 1. `O >= S` | `O` |
| | 2. `H >= S` | `S` |
| Stop-limit sell (`S`, limit `P <= S`) | 1. `O <= S` and `O >= P` | `O` |
| | 2. `O <= S` and `O < P`: triggered, becomes a resting limit sell; fills in the same event iff `H >= P` | `P` |
| | 3. `L <= S < O` (triggered intrabar; marketable at the trigger because `S >= P`) | `S` |
| Stop-limit buy (`S`, limit `P >= S`) | mirror image of the sell rules | |
| Trailing stop sell | see 1.7.3 | |
| OPG / CLS | regular-session open / close print | official open / close |

Rules of interpretation:

- Limit orders never fill at a price worse than the limit, including after slippage (slippage is not applied to limit fills; it is applied to market fills and to stop fills, and for stop-limit orders the slipped price is clamped at the limit).
- The gap rule for stops applies to every event (pessimistic). The gap rule for limits applies only to the first event of a session, because price improvement between two intraday polls or bars cannot be demonstrated; in daily-bar backtests every bar is a session-first event.
- `limit_fill_rule` defaults to `touch` (the Alpaca paper behaviour); `through` is the conservative option for backtests of limit-heavy strategies (equivalent to TradingView's `backtest_fill_limits_assumption = 1`).
- A stop that has triggered but not filled (stop-limit) stays triggered; triggering is never undone.
- Events from the `pre`/`post` sessions are ignored for all orders except limit orders with `extended_hours = true`.

#### 1.7.3 Trailing stops

For a sell trailing stop let `stop(h) = h - trail_price` or `h x (1 - trail_percent / 100)`; `hwm` starts at the reference price when the order becomes working.

```text
on event (O, H, L, C):
  s_old = stop(hwm)
  if O <= s_old:                 fill at O                    # gapped through the stop
  hwm = max(hwm, O); s = stop(hwm)
  if L <= s:                     fill at s                    # low first: stop from the open
  hwm = max(hwm, H); s_new = stop(hwm)
  if L <= s_new:                 fill at s_new                # high first, then low (pessimistic default)
  else:                          no fill; hwm persists
```

The third test implements the worst-case ordering also used by freqtrade ("High happens first - adjusting stoploss", "Low uses the adjusted stoploss"). With `intrabar_path = "ohlc_heuristic"` the third test is applied only when the open is closer to the high than to the low; in every mode a close at or below `s_new` (`C <= s_new`) is a certain trigger because the close is the last price of the bar. Buy trailing stops mirror the logic with a low-water mark. Trailing stops are evaluated on regular-session events only (Alpaca: they "do not trigger outside regular market hours").

### 1.8 Intrabar ambiguity (stop and target inside one bar)

A bar gives four prices but not their order. `intrabar_path` selects the policy:

| Policy | Rule | Use |
|---|---|---|
| `pessimistic` (default) | For each position, assume the adverse extreme was reached first: stop-loss before take-profit | Backtests and replay; never overstates results on the bar |
| `ohlc_heuristic` | If `abs(O - H) < abs(O - L)` assume `O -> H -> L -> C`, else `O -> L -> H -> C` (TradingView broker emulator) | Parity with TradingView results |
| `lower_timeframe` | Re-run the bar with finer bars (for example 1-minute bars inside a daily bar) when the data exists, falling back to `pessimistic` | Best accuracy; requires intraday history |

Pessimistic evaluation for a long position with stop `S` and target `T` (`S < T`), on one bar:

1. Position existed before the bar opened:
   - `O <= S`: stop fills at `O`. Else if `O >= T` and the bar is session-first: target fills at `O` (not session-first: at `T`).
   - else if `L <= S`: stop fills at `S` (even if `H >= T`: stop first).
   - else if `H >= T`: target fills at `T`.
2. Position opened at this bar's open (market order from the previous bar): same as case 1 without the gap tests, because the open is the first price of the bar.
3. Position opened intrabar by a limit order (entry price `E < O`): the high may have occurred before the entry.
   - `L <= S`: stop fills at `S` (price passed `E` on its way down to `S`, so this ordering is certain).
   - else the target fills at `T` only if `C >= T` (close-confirmed); otherwise nothing happens on the entry bar.
4. Position opened intrabar by a stop order (entry price `E > O`):
   - `L <= S`: assume stop-out at `S` (the low may have followed the entry; pessimistic).
   - else if `H >= T`: target fills at `T` (price crossed `E` before it could reach `T`, so the ordering is certain).

Short positions mirror every inequality. The same four cases apply to OCO pairs. Engines that simply forbid exits on the entry bar are optimistic about stops and must not be copied.

### 1.9 Liquidity: participation caps and partial fills

- **Bar mode:** `max_fill = floor(participation_rate x bar_volume)` per instrument and account per bar (default `participation_rate = 0.10` for backtests, configurable; `null` means unlimited). The unfilled remainder stays working (`partially_filled`) and competes for the next bar's volume; IOC cancels the remainder; FOK is cancelled when `qty > max_fill`. Bars with zero or missing volume fill nothing when a cap is active.
- **Quote mode:** fills are all-or-nothing against unlimited liquidity, protected by the submission-time guard `cumulative daily quantity <= max_adv_fraction x ADV20` (default 10 %) and optionally a minimum price (`min_price`, default none; contests should use 1.00 or 5.00).
- Fractional orders are exempt from the cap arithmetic only in the rounding step (`floor` to 9 decimals instead of whole shares).
- Optional Alpaca-style random partial fills (probability 0.10) are off by default; if enabled the RNG is seeded with a hash of the order id so replays are reproducible.

### 1.10 Slippage models

`side_sign = +1` for buys and `-1` for sells; `p_ref` is the reference price from 1.7.2.

| Model | Formula | Defaults / remarks |
|---|---|---|
| `none` | `p = p_ref` | Tests |
| `fixed_bps` | `p = p_ref x (1 + side_sign x b / 10^4)` | Default for backtests: `b = 5` for US equities and ETFs, `b = 10` for crypto [inferred defaults; 5 bps matches Zipline's default] |
| `half_spread` | quote with bid/ask: buy at `ask`, sell at `bid`. Last-only: `p = last x (1 + side_sign x h)` | Default for live paper trading. `h` by tier [inferred]: price >= 5 and ADV >= USD 50 m: 1 bp; ADV USD 5-50 m: 5 bps; otherwise 25 bps; price < 1: 100 bps; extended hours: x 3 |
| `volume_share` | `p = p_ref x (1 + side_sign x k x (q / V_bar)^2)`, `q <= limit x V_bar` | Zipline `VolumeShareSlippage`: `k = 0.1`, `limit = 0.025` |
| `sqrt_impact` | `p = p_ref x (1 + side_sign x (h + Y x sigma_d x sqrt(q / ADV)))` | Square-root law of market impact; `sigma_d` = 20-day standard deviation of daily returns, `ADV` = 20-day average daily volume, `Y` in [0.5, 1.0], default 1.0 [documented: Almgren et al. 2005; Toth et al. 2011] |

Worked numbers: `p_ref = 100`, buy. `fixed_bps` 5 -> 100.05. `sqrt_impact` with `h = 2 bps`, `sigma_d = 0.02`, `q = 10,000`, `ADV = 1,000,000`, `Y = 1`: impact = `0.02 x sqrt(0.01) = 0.002` -> fill `100 x (1 + 0.0002 + 0.002) = 100.22`. `volume_share` with `q / V_bar = 0.025`: `0.1 x 0.000625 = 0.0000625` -> 100.00625.

Rounding: the slipped price is rounded to the instrument tick (0.01 for prices >= 1, 0.0001 below) against the trader (buys up, sells down). Slippage never moves a limit fill beyond its limit and never moves a price outside the bar's `[L, H]` range in bar mode (clamp), except for gap fills at the open where `O` already is the bar extreme candidate.

### 1.11 Commissions and regulatory fees

| Model | Formula | Typical parameters |
|---|---|---|
| `zero` | 0 | US retail equities (default) |
| `per_share` | `min(max(qty x c, min_per_order), max_pct x notional)` | IBKR Pro Fixed-like: `c = 0.005`, `min_per_order = 1.00`, `max_pct = 0.01` [documented, from memory] |
| `percent` | `notional x rate` | Crypto: 0.10 %-0.25 % taker [inferred default 0.15 %]; non-US equities |
| `per_order` | flat fee | Legacy brokers |

Regulatory fees apply to **sells** of US equities/ETFs only (including short sales) and are computed per fill, each rounded **up** to the cent:

```text
sec_fee = ceil_cent(notional x sec_rate_per_million / 1_000_000)
taf     = min(ceil_cent(shares x taf_per_share), taf_cap)
```

| Fee | Rate | Effective | Evidence |
|---|---|---|---|
| SEC Section 31 | USD 27.80 per million | 2024-05-22 to 2025-05-13 | [documented, from memory] |
| SEC Section 31 | USD 0.00 per million | 2025-05-14 to 2026-04-03 | End date [verified-live] (SEC Fee Rate Advisory 2026-2: 0.00 "through April 3, 2026"); start date from memory |
| SEC Section 31 | USD 20.60 per million | from 2026-04-04 until 60 days after the FY2027 appropriation is enacted | [verified-live] |
| FINRA TAF (covered equities) | USD 0.000166 per share, cap 8.30 | 2024-2025 | [verified-live] as the rate text on FINRA Schedule A page; years from memory |
| FINRA TAF | USD 0.000195 per share, cap 9.79 | 2026, and per the current FINRA schedule also 2027 and 2028 (0.000232 / 11.61 from 2029) | [verified-live] FINRA fee adjustment schedule |
| FINRA TAF | Proposed pause for transactions 2026-10-01 to 2026-12-31 (SR-FINRA-2026-021) | Status not confirmed | [open] |

Because these rates change roughly yearly, store them in a dated `fee_schedule` table (`fee_code, value, cap, valid_from, valid_to`) instead of constants; backtests select the row by fill date. Worked example at 2026 rates: sell 1,000 shares at 50.00 -> `sec_fee = 50,000 x 20.60 / 10^6 = 1.03`, `taf = ceil_cent(0.195) = 0.20`. Sell 100,000 shares at 10.00 -> `sec_fee = 20.60`, `taf = min(19.50, 9.79) = 9.79`.

### 1.12 Extended hours and orders placed while the market is closed

- Default: all orders work in the regular session only (09:30-16:00 ET; early closes at 13:00).
- `extended_hours = true` is accepted only for limit orders with `day`/`gtc` (Alpaca rule [verified-live]). Such orders match `pre` (04:00-09:30) and `post` (16:00-20:00) events if the data source provides them; stops and trailing stops never trigger outside the regular session. The half-spread assumption is multiplied by 3 in extended hours [inferred]. The overnight session (20:00-04:00 ET) is out of scope for v1.
- Orders submitted while the market is closed are stored as `accepted` and released at the next session open in submission order. Market orders then fill at the opening price (bar mode: the daily or first intraday bar open; quote mode: the first regular-session quote whose source timestamp is at or after 09:30:00 ET). Limit and stop orders are evaluated with the session-first gap rules.
- Buying power is reserved at submission and re-checked at fill time with the actual price. If the cost exceeds what is available, the affordable quantity is filled (`floor`, whole shares unless fractional) and the remainder is cancelled with `insufficient_buying_power`.
- Delayed data: when the feed is delayed (for example 15 minutes) two policies exist. `fill_timing = "immediate"` fills against the latest known (stale) price and is the usability default; `fill_timing = "wait_for_fresh_quote"` defers the fill until a price with source timestamp >= the order's working time arrives (Investopedia-style) and is required for leaderboards or any setting where users could exploit a real-time feed elsewhere. Every fill stores the source timestamp of the price it used.

### 1.13 Cancel, replace, brackets and OCO

- **Cancel:** allowed in `accepted`, `held`, `new`, `partially_filled`; synchronous; fills already booked are kept.
- **Replace:** atomic cancel-and-new. Mutable: `qty` (must stay >= `filled_qty`), `limit_price`, `stop_price`, `trail`, `time_in_force`. Immutable: instrument, side, type, order class. The old order becomes `replaced`, the new order inherits `filled_qty`, the buying-power reservation is recomputed and the replace is rejected (old order untouched) if the new reservation fails. Notional orders cannot be replaced (Alpaca rule). A triggered stop-limit can only change its limit price.
- **Bracket (`entry` + `take_profit` + `stop_loss`):** child legs are `held` until the entry is completely filled (Alpaca); if the entry is cancelled after a partial fill the children are activated for the filled quantity. The two exit legs form an OCO group of type *reduce*: a partial fill of one leg reduces the other leg's quantity by the same amount; a complete fill cancels the sibling. Cancelling one exit leg cancels the other (Alpaca). Exit legs are GTC by default and are not price-adjusted for cash dividends.
- **OCO:** two exit orders for an existing position; same reduce semantics. **OTO:** entry plus a single exit leg.
- **Same-event conflict:** if both legs are eligible on the same event, section 1.8 decides; never fill both.

### 1.14 Processing order inside one event (determinism)

For each price event, per account:

1. Apply corporate actions effective at this session open (splits, dividends, symbol changes), adjusting or cancelling open orders.
2. Release `accepted` orders whose session has started; expire orders whose TIF has elapsed.
3. Evaluate orders eligible at the open (market, OPG, gapped stops and limits) in `working_at`, then `id` order.
4. Evaluate intrabar candidates: protective stops first, then other stops, then limits (pessimistic ordering), each group in `working_at` order; after each fill update cash, positions, reservations and OCO siblings before evaluating the next order.
5. At the event end: CLS orders at the close; mark-to-market; margin checks (section 2); end-of-day jobs after the last event of the session (expiry, interest and borrow accruals, snapshots).

Strategy-generated rebalances submit sells before buys; when sells and buys execute at the same open in a backtest, buys are sized from the cash actually available after the sells and scaled down pro rata if needed.

### 1.15 What was built differently from this section

| Proposal above | What the platform does |
|---|---|
| Nine order states, `opg` and `cls` orders, extended hours (1.4, 1.6, 1.12) | Seven states; no auction orders and no extended hours |
| Trailing stop tested three times inside a bar, also against the moved stop (1.7.3) | Tested against the old stop only, then moved. A bar that rises and closes below the moved stop fills at the next open (vector F24) |
| Exit legs evaluated from the close of the entry bar (1.8, case 3) | A target never fills on the entry bar when the entry filled inside it; a stop can |
| Regulatory fees on sales (1.11) | Not modelled: 1.03 dollars SEC fee and 0.20 dollars trading activity fee on a sale of 1,000 shares at 50 dollars |
| Slippage of 5 basis points, half-spread by liquidity, impact models (1.10) | One slippage rate per account (1 basis point; 5 for crypto) and an optional half-spread |
| At most 10 % of a bar's volume (1.9) | Optional, off by default |

The test vectors for fills are in section 6.1.

## 2. Accounting and margin

### 2.1 The rules in plain words

A **cash account** pays the whole price. A **margin account** borrows part of it from the broker. Two rules limit the loan. When a
position is opened, the *initial* requirement of Regulation T applies, a rule of the Federal Reserve. Afterwards the lower *maintenance* requirement
applies, set by FINRA. A broker may ask for more than both.

**Pattern day trading, as of December 2026.** Until June 2026 a customer who made a certain number of day trades was designated a "pattern day trader" and needed at
least 25,000 dollars. FINRA replaced these rules "in their entirety" ([Regulatory Notice 26-10](https://www.finra.org/sites/default/files/2026-04/Regulatory-Notice-26-10.pdf), 20 April
2026) [V]. The new standard has these parts [V, same notice]:

- It took effect on 4 June 2026. Brokers that need more time have until 20 October 2027, so in December 2026 the practice of a given broker can still be the old one.
- The number of day trades and the 25,000 dollars no longer matter. What counts is the *intraday margin deficit*: the largest shortfall of maintenance margin after
  a trade that adds risk, on any day.
- The customer must cover a deficit as promptly as possible. Someone who makes a practice of not doing so, and leaves one open after five business days, may
  not add shorts or debt for 90 days. Deficits up to the smaller of 5 % of equity and 1,000 dollars do not count towards that.
- The ordinary maintenance requirements did not change.

**Settlement and free-riding.** Shares and money change hands one business day after the trade ("T+1", [17 CFR 240.15c6-1](https://www.law.cornell.edu/cfr/text/17/240.15c6-1)) [V]; the
[SEC release](https://www.govinfo.gov/content/pkg/FR-2023-03-06/pdf/2023-03566.pdf) of March 2023 introduced it [V], from 28 May 2024 ([FINRA Notice 24-04](https://www.finra.org/rules-guidance/notices/24-04)) [V]. Free-riding means buying shares in a cash account and
selling them before they were paid for. The broker must then demand payment on the trade date for 90 days, unless full payment arrives within the payment
period and the proceeds stay in the account until then ([12 CFR 220.8(c)](https://www.law.cornell.edu/cfr/text/12/220.8)) [V].

### 2.2 Comparison

| Rule | What the source says | What the code does | Verdict |
|---|---|---|---|
| Initial margin, purchase | 50 % of the market value ([12 CFR 220.12(a)](https://www.law.cornell.edu/cfr/text/12/220.12)) [V] | `initial_margin` 0.5 on long value (`book.py:123`) | same |
| Initial margin, short sale | 150 % of the market value ([12 CFR 220.12(c)](https://www.law.cornell.edu/cfr/text/12/220.12)) [V]. The proceeds are 100 of the 150 [I] | 0.5 on short value; the proceeds are in cash (`book.py:123`) | same (vector A1) |
| When it is demanded | Only when a day's trades create or increase a deficiency, for that amount ([12 CFR 220.4(c)](https://www.law.cornell.edu/cfr/text/12/220.4)) [V]; excess margin can be credited to a special memorandum account ([220.5](https://www.law.cornell.edu/cfr/text/12/220.5)) [V] | An opening trade must leave the whole account above 50 % (`book.py:638`) | simplified, stricter; design 03 §5.1 |
| Minimum equity of a margin account | 2,000 dollars ([FINRA Rule 4210(b)](https://www.finra.org/rules-guidance/rulebooks/finra-rules/4210)) [V] | none | simplified; design 03 §5.1, guide |
| Maintenance, long | 25 % ([Rule 4210(c)(1)](https://www.finra.org/rules-guidance/rulebooks/finra-rules/4210)) [V] | 0.25 (`book.py:124`) | same (A2) |
| Maintenance, short at 5 dollars or more | the larger of 5 dollars a share and 30 % (Rule 4210(c)(3)) [V] | 0.30, no floor (`book.py:124`) | simplified, too lenient below 16.67 dollars; design 03 §5.2, guide |
| Maintenance, short below 5 dollars | the larger of 2.50 dollars a share and 100 % (Rule 4210(c)(2)) [V] | 0.30 (`book.py:124`) | simplified, much too lenient; same places (A4) |
| Intraday margin | see 2.1 | margin is tested at the evaluation points, not per trade (`book.py:1128`) | simplified; design 03 §5.1, guide |
| Forced sale | the rules set deadlines for deposits; the broker decides what it sells [I] | next bar, or 60 minutes / next open; proportional, up to 110 % of the requirement (`book.py:1161-1182`) | platform rule; design 03 §5.2 |
| Settlement | T+1, 90-day freeze after free-riding (2.1) | proceeds can be used at once (`book.py:131`) | simplified; user interface, design 03 §5.1, guide |
| Margin interest | average daily debit × rate ÷ 360 × days ([a broker's help page](https://www.webull.com/help/faq/11019)) [V] | negative cash × rate × calendar days ÷ 360, posted at each close (`book.py:1095`) | same (A5). Posting it daily adds interest on interest: 0.34 percentage points a year at 8 % [I] |
| What the interest is charged on | proceeds of short sales are normally held as collateral and do not reduce the loan [I] | the net cash balance, proceeds included (`book.py:1094`) | simplified; design 03 §5.3, guide |
| Borrow fee | market value × rate ÷ 360 as the general formula of the first broker; for shares that are hard to borrow, 102 % of the price rounded up to a whole dollar × shares × rate ÷ 360, on calendar days, from settlement to settlement ([first broker](https://www.webull.com/help/faq/11019), [second broker](https://www.moomoo.com/my/support/topic9_126)) [V] | market value × rate × calendar days ÷ 360, from the trade date (`book.py:1099-1105`) | simplified; design 03 §5.3. 2.17 instead of 2.33, and 1.55 instead of 1.58 in the two printed examples (A6) |
| Entitlement to a dividend | the ex-date is the record date, for dividends under 25 % of the price ([FINRA Notice 24-04](https://www.finra.org/rules-guidance/notices/24-04)) [V] | the position before the open of the ex-date | same |
| When a dividend is paid | on the payment date, weeks after the ex-date [I] | cash on the ex-date (`book.py:974`) | simplified; design 03 §6, guide |
| Dividend on a short position | the short seller pays the lender a "payment in lieu" ([IRS Publication 550](https://www.irs.gov/pub/irs-pdf/p550.pdf), short sales) [V] | charged on the ex-date (`book.py:992`) | same (A7) |
| Split, cash in lieu | a whole-share account gets cash for the fraction; its cost is part of the old shares' cost [I] | fraction × previous close ÷ ratio, cost removed in proportion (`book.py:1037-1047`) | same (A8) |

**Reading the table.** For a long-only stock account the simulation is close to a real margin account. The differences that flatter results
concern short sellers of cheap shares: a real broker would ask for about four times the margin at 2 dollars a share, and would probably
charge a much higher borrow rate than the default of 1 %. Anyone who tests such strategies should raise both settings.

## 3. Performance measures

### 3.1 Two kinds of return

The **time-weighted** return links the returns between cash movements, so it measures the decisions and not the size of deposits. The **money-weighted** return is the
single rate at which all deposits would have grown to the final value, so it measures the investor's experience. Example: 1,000 dollars gain
10 %, then 1,100 are deposited, then 2,200 lose 10 %. Time-weighted: 1.10 × 0.90 − 1 = −1.0 %. Money-weighted: −3.9 % per period, because more money
was present in the bad period (vector M7). The platform shows the time-weighted return only, which is right for comparing strategies and
for the leaderboard.

### 3.2 Defect: the benchmark had no dividends (fixed)

The performance report of an account compared its return, which contains dividends, with the *price* return of the benchmark. An account that only held the index fund
"beat" it by the dividends. The backtester never had this error; it reinvests the benchmark's dividends. Reproduced by
`backend/tests/integration/sim/test_benchmark_dividends.py`: price 100 falls to 98 on the ex-date of a dividend of 2, the account ends unchanged, and the report showed a
benchmark of −2 % and an advantage of 2 percentage points. Both now use one function (`marketdata/returns.py:12`).

### 3.3 Defect: short histories were annualized (fixed)

The Global Investment Performance Standards say: "Returns for periods of less than one year must not be annualized." ([GIPS 2020](https://www.gipsstandards.org/wp-content/uploads/2021/03/2020_gips_standards_firms.pdf),
provision 2.A.12) [V]. The account report annualized from 30 days on. It now waits for a full year (`snapshots.py:62`). A backtest still computes
CAGR for a shorter period, because an optimization may rank by it, and carries a warning that it is a projection.

### 3.4 Comparison

| Measure | What the source says | What the code does | Verdict |
|---|---|---|---|
| Time-weighted return | value the portfolio at every large cash flow and link the sub-periods geometrically (GIPS 2.A.23 and 2.A.24) [V] | a snapshot at every deposit and withdrawal, products of the sub-periods (`snapshots.py:225`) | same (M7) |
| Money-weighted return | annualized since inception, from daily cash flows (GIPS 2.A.29) [V] | not offered | stated in the guide |
| Sharpe ratio | average excess return ÷ its standard deviation, computed as a sample, T − 1 ([Sharpe 1994](https://web.stanford.edu/~wfsharpe/art/sr/sr.htm)) [V] | the same with a constant risk-free rate (`metrics.py:92`) | same (M2) |
| Annualization | multiply by √periods; exact only without serial correlation. Lo found a hedge fund's ratio overstated "by as much as 65 percent" ([Lo 2002](https://traders.studentorg.berkeley.edu/papers/The-Statistics-of-Sharpe-Ratios.pdf)) [V] | × √252, or √365 for round-the-clock instruments (`metrics.py:100`) | usual convention; its limit is now in the guide |
| Standard deviation | GIPS prefers n and allows n − 1 ([GIPS handbook](https://www.gipsstandards.org/wp-content/uploads/2021/04/gips-standards-handbook-firms.pdf)) [V] | n − 1 (`metrics.py:89`) | same as Sharpe |
| Sortino ratio | (mean − target) ÷ downside deviation; dividing by the losing periods only instead of by all is called a common mistake ([Kidd, CFA Institute 2012](https://rpc.cfainstitute.org/-/media/documents/code/gips/the-sortino-ratio.pdf)) [V] | divided by all periods, target = risk-free rate (`metrics.py:109`) | same (M3). The article also objects to annualizing it by √time; the platform does so like most software |
| CAGR | see 3.3 | calendar days ÷ 365.25 (`metrics.py:70`) | same after the fix (M4) |
| Maximum drawdown | worst loss from a peak to a later low; duration is the time between two highs ([overview](https://en.wikipedia.org/wiki/Drawdown_(economics))) [D] | on daily closes (`metrics.py:125`) | same; "daily closes" is now stated. Lows inside a day are not seen |
| Calmar ratio | annual return ÷ maximum drawdown over the last 36 months; the same over the whole life is called MAR ([overview](https://en.wikipedia.org/wiki/Calmar_ratio)) [D] | over the whole run (`metrics.py:148`) | simplified; design 04 §5, guide |
| Beta and alpha | regression of excess returns; Jensen's alpha [I: textbook definition, no page opened] | covariance ÷ variance; mean difference × 252 (`metrics.py:282`) | same (M5) |
| Information ratio | mean active return ÷ its standard deviation, the tracking error ([overview](https://en.wikipedia.org/wiki/Information_ratio)) [D]; Sharpe treats it as the general form of his ratio [V] | arithmetic daily differences × √252 (`metrics.py:307`) | same (M5) |
| Win rate, profit factor | profitable trades ÷ all trades; gross profit ÷ gross loss ([MetaTrader 5 manual](https://www.metatrader5.com/en/terminal/help/algotrading/testing_report)) [V] | closed trades after costs; a trade that ends at exactly zero counts, but not as a win (`metrics.py:244`) | same (M6) |
| Turnover | the *smaller* of purchases and sales ÷ average net assets ([AllianceBernstein glossary](https://www.alliancebernstein.com/us/en-us/investments/glossary/turnover-rate.html)) [V] | purchases plus sales ÷ average equity ÷ years (`metrics.py:430`) | different convention, about twice as high; now stated in the metric's help text, design 04 §5 and the guide |
| Exposure | no standard found | mean of gross position value ÷ equity (`metrics.py:470`) | platform definition; guide |

**Conventions that change the number.** A Sharpe ratio is comparable only when both sides use the same return interval, risk-free rate and
denominator. A backtest uses a risk-free rate of 0 unless one is entered; the account report subtracts the treasury bill rate of the world's date.
The same strategy can therefore show a lower ratio in an account than in a backtest.

## 4. Indicators of the strategy language

### 4.1 Why the same indicator differs between programs

Three choices explain nearly all differences. **The start:** a recursive average needs a first value. The usual one is the simple average of the first n values; some programs
take the first price. **The deviation:** population (÷ n) or sample (÷ n − 1). **The empty case:** what to return when a denominator is
zero. The effect of the start fades. StockCharts says it needs at least 250 data points for its RSI and about 150 periods for its ADX
([RSI](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/relative-strength-index-rsi), [ADX](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/average-directional-index-adx)) [V].
The platform goes further: it loads 12 windows for an EMA and 24 for a Wilder average before the first decision, after which less
than 1e-10 of the start is left (design 04 §3).

### 4.2 Comparison

"SC" is the StockCharts ChartSchool page of the indicator, "TA" the TA-Lib page. All are [V] unless marked. Lines are in `functions.py`.

| Indicator | What the source says | What the code does | Verdict |
|---|---|---|---|
| `ema` | smoothing 2 ÷ (n + 1), first value = simple average ([SC](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/moving-averages-simple-and-exponential), [TA](https://ta-lib.org/functions/ema.html); TA offers the first price as an option) | the same (:226) | same (I1) |
| `rsi` | first average = simple mean of n gains or losses, then Wilder's (n − 1)/n smoothing; 100 when there was no loss ([SC](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/relative-strength-index-rsi), [TA](https://ta-lib.org/functions/rsi.html)) | the same (:290) | same (I2) |
| `rsi` without any movement | TA returns 50, and returned 0 before version 0.8.1 | undefined, so no rule fires (:294) | deliberate; guide, design 04 §2 |
| `true_range`, `atr` | first true range = high − low; first ATR = mean of n true ranges; then Wilder ([SC](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/average-true-range-atr-and-average-true-range-percent-atrp), [TA](https://ta-lib.org/functions/atr.html)) | the same (:355, :364) | same (I3) |
| `plus_di`, `minus_di` | the larger of the two moves counts, if positive; sums over n, then Wilder ([SC](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/average-directional-index-adx)) | averages instead of sums, which gives the same ratio (:438). Two equal moves count as none | same (I4) |
| `adx` | mean of the first n DX values, then Wilder ([SC](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/average-directional-index-adx), [TA](https://ta-lib.org/functions/adx.html)) | the same; a DX of 0 when neither side moved (:462) | same (I4) |
| `macd` | EMA difference, and an EMA of it as signal ([SC](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/macd-moving-average-convergence-divergence-oscillator), [TA](https://ta-lib.org/functions/macd.html)). TA swaps the periods when fast is longer than slow | each average starts with its own simple mean (:297-307); periods are not swapped | same (I5); swapped periods give the negative line here |
| `stoch_k`, `stoch_d` | (close − lowest low) ÷ (highest high − lowest low); "fast", "slow" and "full" differ in smoothing ([SC](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/stochastic-oscillator-fast-slow-and-full)) | the "full" form; `smooth = 1` is fast, `smooth = 3` slow (:310) | same (I6), also with the printed example 80 and 30 |
| Bollinger bands, `stdev` | population deviation ([overview](https://en.wikipedia.org/wiki/Bollinger_Bands) [D], [TA](https://ta-lib.org/functions/stddev.html)) | population (:372-398) | same (I7) |
| `zscore` | no single definition [I] | same mean and population deviation as the bands (:562) | platform definition; design 04 §2 |
| `obv` | adds or subtracts the volume by the direction of the close; starts with the first volume ([TA](https://ta-lib.org/functions/obv.html)). Its level is "not relevant" ([SC](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/on-balance-volume-obv)) | starts at 0 (:521) | same shape, shifted by a constant; guide. Compare OBV only with itself |
| `pct_rank` | four variants ([SciPy](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.percentileofscore.html)); "mean" counts ties half | "mean", among the n − 1 *earlier* values, without the current one (:570) | platform definition, 0 to 100 at the extremes; guide (I8) |
| `supertrend_dir` | bands at the middle price ± k × ATR; a band follows the price in its own direction only and is released when the previous close lies beyond it; +1 up, −1 down; starts up, where other programs may start down; TradingView uses the opposite signs ([TA](https://ta-lib.org/functions/supertrend.html)) | the same as TA (:477) | same (I9); start and sign are now in the guide |
| `volatility` | × √252, no agreed deviation [I] | sample deviation of n returns (:602) | platform definition; guide. For round-the-clock instruments √365 would be right |

**Two practical consequences.** First, a strategy copied from a TradingView script must reverse the sign of the Supertrend direction. Second,
`volatility` always assumes 252 bars a year. For crypto it is about 17 % lower than with 365. Ranking and comparing are unaffected;
a fixed threshold, such as "below 0.4", is not.

## 5. Overfitting

### 5.1 The problem in two numbers

Try enough rules without any merit, and one of them will look good. The expected best annual Sharpe ratio of 45 independent useless rules over 5 years is
about 1; seven rules are enough for that on 2 years ([Bailey, Borwein, López de Prado and Zhu 2014](https://carmamaths.org/jon/backtest.pdf)) [V]. The platform's own formula
gives 1.00 and 0.98 for these two cases (vector O2). An optimization with the default limit of 200 tries on 10 years of data would expect a best value of about 0.87 from
luck alone [I: same formula].

### 5.2 Comparison

| Formula or method | What the source says | What the code does | Verdict |
|---|---|---|---|
| Probabilistic Sharpe ratio | Φ((SR − SR\*) √(T − 1) ÷ √(1 − γ₃ SR + (γ₄ − 1)/4 × SR²)), with the Sharpe ratio per observation, skewness γ₃ and kurtosis γ₄ (3 for a normal distribution) ([Bailey and López de Prado 2014](https://www.davidhbailey.com/dhbpapers/deflated-sharpe.pdf), equation 2) [V] | the same, threshold 0 for a single backtest (`metrics.py:201`) | same (O1) |
| Expected best of N tries | √V × ((1 − γ) Φ⁻¹(1 − 1/N) + γ Φ⁻¹(1 − 1/(N e))), γ = 0.5772, V = variance of the tries' Sharpe ratios (same paper, equation 1) [V] | the same (`metrics.py:210`) | same (O1, O2) |
| Deflated Sharpe ratio | the probabilistic ratio with that value as threshold; accept above 0.95 in the paper's example [V] | the same, warning below 0.95 (`optimize.py:512`) | same (O1) |
| Number of tries N | *independent* tries. Using all M dependent tries "will overstate" the threshold; the appendix estimates N from their average correlation [V] | all valid parameter sets of the search plus all earlier tries of the strategy (`tries.py`) | simplified, stricter than the paper; design 04 §6, guide |
| Hold-out period | applying it many times makes a false success likely; it does not count the tries [V, same paper] | the last 30 % by default; the ten best sets are measured on it (`optimize.py:321`) | usual method; the guide warns that every look uses it up |
| Probability of backtest overfitting (PBO) | split the history into S blocks, choose the best rule on every half, and count how often it falls below the median on the other half ([Bailey, Borwein, López de Prado and Zhu 2015](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf)) [V] | not computed | not offered; see 5.4 |
| Walk-forward analysis | optimize on one window, test on the next, move on; attributed to Pardo 1992 ([overview](https://en.wikipedia.org/wiki/Walk_forward_optimization)) [D] | the same idea: rolling or anchored windows, one continuous out-of-sample account, warning when the efficiency is low (`walk_forward.py:361-368`) | same; limits in 5.3 |

### 5.3 What walk-forward analysis can and cannot show

It answers a better question than a single hold-out: would the habit of re-optimizing every few months have worked? Each result comes from data that was not used
to choose the parameters, and almost the whole history is tested. One vendor's rule of thumb asks for a *walk-forward efficiency* (annual return out of sample ÷ in sample)
of at least 50 % ([TradeStation](https://help.tradestation.com/09_01/tswfo/topics/walk-forward_summary_out-of-sample.htm)) [V]. That is a convention and not a test.

Its limits:

- It gives one path. "A single walk-forward path … gives exactly one out-of-sample (OOS) performance estimate", so nothing shows how much depended on where the windows began
  ([documentation of a research library](https://fynance.readthedocs.io/en/latest/generated/fynance.data.combinatorial_purged_cv.html)) [D].
- The window lengths and the strategy itself are choices too. Whoever tries several and keeps the best walk-forward result has overfitted again [I].
- Early windows are short and contain few trades, so their winners are mostly noise [I].

### 5.4 What a user should take from this

1. Look at the out-of-sample column first and at the Deflated Sharpe Ratio second. Both must hold.
2. Count all tries, including last week's. The platform counts those of the same strategy and shows the number in every report; tries under another name are yours to remember.
3. Prefer more history to more parameters. Two parameters with ten values each are already 100 tries.

**Why there is no PBO.** It needs the daily returns of *every* try, which are not kept, and it judges the selection procedure, not the chosen rule. The Deflated Sharpe
Ratio needs only a few figures per try. With at most 1,000 tries the memory would be manageable [I], so PBO is a possible addition, not an omission by mistake.

## 6. Test vectors

Each number below was computed without the platform's code: by hand, with a separate script in exact fractions, or it is printed in the linked source.
The same numbers are data in `backend/tests/unit/vectors/` (one file per area) and run with the backend tests. Anyone who writes another simulator can check it against them.

### 6.1 Fills

The rules come from design 03 §3 and are the platform's own. Three bars are used (open, high, low, close): *quiet* 100, 104, 96, 101;
*gap down* 94, 97, 92, 96; *gap up* 106, 108, 103, 104. Slippage is in basis points (bp). File: `test_vectors_fills.py`.

| No. | Order | Bar | Slippage | Fill |
|---|---|---|---|---|
| F1, F2 | buy at market | quiet | 0; 5 bp | 100; 100.05 |
| F3 | sell at market | quiet | 5 bp | 99.95 |
| F4 | buy, limit 98 | quiet | 5 bp | 98 (a limit order pays no slippage) |
| F5 | buy, limit 98 | gap down | 5 bp | 94 (the better open) |
| F6 | buy, limit 95 | quiet | 0 | none |
| F7, F8 | sell, limit 103 | quiet; gap up | 0 | 103; 106 |
| F9, F10 | sell, stop 97 | quiet; gap down | 0 | 97; 94 (the worse open) |
| F11 | sell, stop 97 | quiet | 10 bp | 96.903 |
| F12, F13 | buy, stop 103 | quiet; gap up | 0 | 103; 106 |
| F14 | buy, stop 105 | quiet | 0 | none |
| F15 | sell, stop 97, limit 96.50 | quiet | 0 | 97 |
| F16 | sell, stop 97, limit 96.95 | quiet | 10 bp | 96.95 (slippage stops at the limit) |
| F17, F18 | sell, stop 97, limit 96; limit 98 | gap down | 0 | 96; none (the high is 97) |
| F19 | sell, trailing by 3 from 100 | quiet | 0 | 97 |
| F20 | sell, trailing by 5 % from 100 | gap down | 0 | 94 |
| F21 | buy, trailing by 3 from 100 | quiet | 0 | 103 |
| F22 | buy, limit 96, equal to the low | quiet | 0 | 96; none with the strict limit rule |
| F23 | buy, limit 98, immediate-or-cancel | quiet | 0 | cancelled, because the open is above 98 |
| F24 | sell, trailing by 5 from 100; bars 100, 110, 100, 102 and 101, 103, 99, 102 | two bars | 0 | 101, the open of the second bar |

On a quote with last price 100.00, bid 99.98 and ask 100.02: a market purchase fills at 100.02 and a sale at 99.98 (Q1, Q2); a purchase with limit 100.05 at 100.02, with
limit 100.00 not at all (Q3, Q4); a sell stop at 100.00 fills at 99.98, at 99.99 not at all, because the last price triggers it (Q5, Q6). A stop and a target
inside one bar, where the stop wins, were already covered by `backend/tests/unit/test_engine_rules.py`.

### 6.2 Accounting

File: `test_vectors_accounting.py`. All amounts in dollars.

| No. | Situation | Expected | Origin |
|---|---|---|---|
| A1 | margin account with 10,000 in cash | buying power 20,000 | 50 % rule |
| A1 | 100 shares short at 100, 15,000 in cash | buying power 0 | 150 % rule |
| A2 | 100 shares long, 5,000 borrowed | no margin call at 66.67, call at 66.66 | 5,000 ÷ (100 × 0.75) |
| A3 | 100 shares short, 15,000 in cash | no margin call at 115.38, call at 115.39 | 15,000 ÷ (100 × 1.30) |
| A4 | 1,000 shares short at 2 | requirement 600; FINRA: 2,500 | documented simplification |
| A5 | 10,000 borrowed at 8.74 % for 30 days | 72.83 | printed by [Webull](https://www.webull.com/help/faq/11019) |
| A6 | 1,000 shares short at 13.00, 6 % for one day | 2.17; printed: 2.33 | same page; its price is rounded up to 14 |
| A6 | 300 shares short at 184.10, 1.01 % for one day | 1.55; printed: 1.58 | [moomoo](https://www.moomoo.com/my/support/topic9_126); rounded up to 188 |
| A7 | dividend of 0.25 on 100 shares, long; short | +25.00; −25.00 | multiplication |
| A8 | 3-for-2 split of 101 whole shares that cost 10,100, last price 100 | 151 shares, cost 10,066.67, cash 33.33 | 0.5 × 100 ÷ 1.5 |
| A9 | 0.005 a share, minimum 1.00, at most 1 %: 100 × 50; 1,000 × 50; 100 × 0.50 | 1.00; 5.00; 0.50 | multiplication |

### 6.3 Performance measures

File: `test_vectors_metrics.py`. Equity 100, 110, 99, 108.9, 130.68, so the returns are +10 %, −10 %, +10 %, +20 %. Benchmark returns +5 %, −5 %, +10 %, +10 %. 252 periods a year.

| No. | Measure | Expected |
|---|---|---|
| M1 | total return | 30.68 % |
| M2 | volatility; Sharpe ratio (mean 3/40, variance 19/1200) | 1.997498; 9.461835 |
| M3 | Sortino ratio; the wrong version, divided by the one loss only | 23.811762; 11.905881 |
| M4 | CAGR over 730.5 days; over 91 days | 14.315353 %; 192.70678 % |
| M4 | maximum drawdown; Calmar ratio over 730.5 days | −10 %; 1.431535 |
| M5 | beta; Jensen's alpha; correlation | 5/3; −2.1; 0.936586 |
| M5 | tracking error; information ratio | 1.024695; 6.148170 |
| M6 | trades +100, −50, 0, +30: win rate; profit factor; expectancy | 50 %; 2.6; 20 |
| M6 | 10,000 bought and sold in a year on 10,000 of equity: turnover | 2.0; by the funds' definition 1.0 |
| M7 | the deposit of section 3.1: time-weighted; money-weighted (not offered) | −1.0 %; −3.920551 % |

### 6.4 Indicators

File: `test_vectors_indicators.py`. Ten bars, short windows. A dash means "not defined yet".

| Bar | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---|---|---|---|---|---|---|---|---|---|
| high | 10 | 11 | 12 | 12 | 13 | 12 | 11 | 12 | 14 | 15 |
| low | 8 | 9 | 10 | 10 | 11 | 10 | 9 | 9 | 11 | 13 |
| close | 9 | 10 | 11 | 10 | 12 | 11 | 9 | 11 | 14 | 14 |
| volume | 100 | 120 | 90 | 110 | 150 | 130 | 170 | 140 | 200 | 160 |
| I1 `ema(close, 3)` | – | – | 10 | 10 | 11 | 11 | 10 | 10.5 | 12.25 | 13.125 |
| I1 `rma(close, 3)` | – | – | 10 | 10 | 10.6667 | 10.7778 | 10.1852 | 10.4568 | 11.6379 | 12.4252 |
| I2 `rsi(close, 3)` | – | – | – | 66.6667 | 83.3333 | 60.6061 | 33.3333 | 60.1990 | 79.1259 | 79.1259 |
| I3 `atr(3)` | – | – | 2 | 2 | 2.3333 | 2.2222 | 2.1481 | 2.4321 | 2.6214 | 2.4143 |
| I4 `plus_di(3)` | – | – | – | 33.3333 | 33.3333 | 23.3333 | 16.0920 | 23.1810 | 39.7697 | 42.5947 |
| I4 `minus_di(3)` | – | – | – | 0 | 0 | 15 | 25.8621 | 15.2284 | 9.4192 | 6.8182 |
| I4 `adx(3)` | – | – | – | – | – | 73.9130 | 57.0379 | 44.9269 | 50.5186 | 57.8135 |
| I5 `macd(close, 2, 3)` | – | – | 0.5 | 0.1667 | 0.3889 | 0.1296 | −0.2901 | 0.0700 | 0.6067 | 0.4939 |
| I5 `macd_signal(close, 2, 3, 2)` | – | – | – | 0.3333 | 0.3704 | 0.2099 | −0.1235 | 0.0055 | 0.4063 | 0.4647 |
| I6 `stoch_k(3, 1)` | – | – | 75 | 33.3333 | 66.6667 | 33.3333 | 0 | 66.6667 | 100 | 83.3333 |
| I6 `stoch_k(3, 3)` | – | – | – | – | 58.3333 | 44.4444 | 33.3333 | 33.3333 | 55.5556 | 83.3333 |
| I7 `bb_upper(close, 4, 2)` | – | – | – | 11.4142 | 12.4083 | 12.4142 | 12.7361 | 12.9294 | 14.8207 | 16.2426 |
| I7 `zscore(close, 4)` | – | – | – | 0 | 1.5076 | 0 | −1.3416 | 0.2294 | 1.5403 | 0.9428 |
| I8 `pct_rank(close, 5)` | – | – | – | – | 100 | 62.5 | 0 | 62.5 | 100 | 87.5 |
| I9 `obv()` | 0 | 120 | 210 | 100 | 250 | 120 | −50 | 90 | 290 | 290 |
| I9 `supertrend_dir(3, 1)` | – | – | 1 | 1 | 1 | 1 | −1 | −1 | 1 | 1 |

Printed in a source: with a range from 100 to 110, the stochastic %K is 80 at a close of 108 and 30 at a close of 103
([StockCharts](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/stochastic-oscillator-fast-slow-and-full)) [V].

### 6.5 Overfitting

File: `test_vectors_overfitting.py`. O1 is the worked example of the [Deflated Sharpe Ratio paper](https://www.davidhbailey.com/dhbpapers/deflated-sharpe.pdf): annual Sharpe ratio 2.5 on 1,250 daily returns, 250 days a year,
variance of the tries' annual ratios 0.5. O2 is from the [paper on the minimum backtest length](https://carmamaths.org/jon/backtest.pdf).

| No. | Case | Printed in the source | Platform |
|---|---|---|---|
| O1 | 100 tries: threshold per day | 0.1132 | 0.11317 |
| O1 | 100 tries, skewness −3, kurtosis 10 | 0.9004 | 0.90040 |
| O1 | 46 tries, skewness −3, kurtosis 10 | 0.9505 | 0.95050 |
| O1 | 88 tries, normal returns | 0.9505 | 0.95049 |
| O2 | expected best annual ratio, 45 tries, 5 years | 1 | 0.9998 |
| O2 | expected best annual ratio, 7 tries, 2 years | 1 | 0.9806 |

## 7. Limits of this check

- The turnover definition of the SEC's Form N-1A could not be opened; a fund company's glossary was used instead.
- Calmar ratio, information ratio, drawdown and the history of walk-forward analysis rest on encyclopedia articles, and Jensen's alpha on textbook knowledge.
- Broker practice was read at two brokers. Others may charge differently, and may still apply the old day-trading rule until October 2027.
- Only the indicators of section 4.2 were compared with sources. The other functions of the language have unit tests, but no outside reference here.
- The comparison covers rules and formulas. Whether fills are realistic can only be shown by comparing them with real executions.
