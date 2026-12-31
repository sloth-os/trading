# Stock Market Simulator

The simulator lets every user run any number of **paper accounts**. An account holds virtual cash and positions,
accepts orders, and is marked to market from public data. This document is the normative specification of its
rules; the implementation lives in `app.engine` (pure rules, no I/O) and `app.sim` (persistence, clocks,
scheduling).

Design principles:

* **One set of rules.** Order validation, matching, accounting and margin are pure functions in `app.engine`.
  The backtester, replay worlds and the live world all call them; only the source of prices differs.
* **Conservative by default.** Where a bar or a delayed quote cannot tell us what really happened, the rule that
  is worse for the trader applies, and the rule is written down here.
* **No look-ahead.** An order can only be filled by market data that the platform observed *after* the order
  was accepted.
* **Exact books.** Cash, quantities, fills and cost basis are `Decimal`; every cash movement is a ledger row.

## 1. Worlds and clocks

Every account lives in exactly one **world**. The world owns the clock and the price source.

| | Live world | Replay world |
|---|---|---|
| Count | one (id 1), shared by all users | many; each owned by a user or by a competition (§8) |
| Clock | wall clock | virtual clock = close of the last completed bar (`cursor_ts`) |
| Prices | latest quotes from the market-data service | historical or synthetic **daily bars**, one bar per step |
| Advances | continuously | on demand: *step*, *step N*, *play/pause* at a chosen speed, *run to date* |
| Orders fill | on quotes, during the instrument’s session | on the next bar |
| Typical use | day-to-day paper trading, the live leaderboard, scheduled agents | practising on history (“time machine”), fast agent and bot evaluation, offline use |

A replay world is created from a start date, an optional end date, a data mode (`market` = real history,
`synthetic` = generated market, see `02-market-data.md`) and a calendar. Preset scenarios (for example
*2008 financial crisis*, *2020 pandemic crash*, *2022 bear market*) are just named date ranges.

Everything a replay account, bot or agent can read is filtered by `as_of = world.now`. The market-data service
enforces this at the query level, so a chart, a screen, an indicator or an agent tool can never return a bar after the
world clock. Prices, volumes and dividends are per share of the moment the world was created (`02-market-data.md` §5,
*Prices as of a moment*): a split that takes effect in the real market later on changes nothing in the world.

### World step (replay)

`step(world)` advances the cursor from session *d* to the next session *d+1* under the world lock:

1. Load the *d+1* bars of every instrument that any account in the world holds or has a working order for.
2. For each account, inside its account guard and one write transaction:
   1. pay the dividends with ex-date *d+1* (§6);
   2. expire the orders whose days were over before the open, then match the others against the *d+1* bars (§3.2),
      sells before buys;
   3. accrue financing for the day (§5.3);
   4. evaluate margin (§5.2) — forced liquidations become market orders for *d+2*;
   5. expire `day` orders; write the end-of-day equity snapshot marked at the *d+1* closes.
3. Move `cursor_ts` to *d+1* and publish `world.advanced`.
4. Run automations at the *d+1* close: strategy bots synchronously; LLM agents asynchronously (the world is
   `settling` until they finish or time out). Their orders queue for *d+2*.

A step is therefore “the next day happens”: yesterday’s decisions execute at today’s open, and today’s close
becomes the new present. *Run to date* repeats steps through every session up to and including the chosen day. It ends when the next session
of the world's calendar lies after that day, and a day before the next session is refused. A world can catch up with the market: at real prices the last session can be played twenty minutes after
its close, when the closing prices are settled (02 §4), and not before the bars of everything held or ordered are there or their
sources have told that there is none; until then a step answers `at_present`. Auto-play repeats steps at the world’s speed and waits for settling. If the server stops
while the automations run, the next step first completes them on the bar they were working on. After a restart
playing worlds go on once all automations are registered.

### Live cycle

A scheduler loop (`live_tick`, default every 15 s, adaptive to provider pacing) does the following:

1. Build the set of *hot* symbols: what the accounts hold or have working orders for, then what open pages show. A tick asks
   for at most `SQ_MARKET_MAX_HOT_SYMBOLS` (100) of them itself. When there are more, the users take turns, each with the symbol
   that has waited longest, so nobody waits for the many symbols of somebody else. A new order
   comes before the other symbols of its owner. The symbols whose turn it is not meet the quotes that the poller has in memory.
2. Fetch quotes (batched and paced, `02-market-data.md`) and publish `quote` events.
3. When a session has closed: expire `day` orders, pay the next session’s dividends (splits: §6), accrue financing,
   evaluate margin and write end-of-day snapshots. The close maintenance runs on the XNYS calendar for every account,
   including accounts that hold round-the-clock instruments; `day` orders follow their own instrument's session.
   Sessions that ended while the server was off are closed first, in order (see below). An account is closed at the
   closing prices of its holdings, which are settled twenty minutes after the bell (`02-market-data.md`, *Closing prices*;
   at once in a generated market). Until then it goes on; a coin counts at its price at the time of the booking. An account
   without shares does not wait.
4. For each account with working orders on symbols whose quote changed: match (§3.1) inside the account guard. Market
   orders that waited for the open fill at the official open.
5. Every 5 minutes: write intraday equity snapshots and check margin for accounts with positions in an open market.

The automations are called once after each session close, and once after each UTC day for bots on round-the-clock
instruments (`04-quant.md` §7).

### Sessions missed while the server was off

The books do not change while the server is off, so the missed closes can be made up exactly. The first tick closes every
missed session of every account, oldest first, before anything is matched. Each close is one transaction that also
moves `accounts.last_bar_ts`: an interrupted catch-up goes on where it stopped, and nothing is booked twice.

* Splits that took effect in the meantime are booked first. Stored bars and dividend amounts are on the basis after
  the split, and position × price is the same on either basis.
* Each session is booked with the time of its close: `day` orders lapse, the dividends of the next session are paid and
  financing accrues up to the next session.
* The end-of-day snapshot uses the stored daily bar of that date, or, as long as the market has not traded again, the quote
  of a source that rests at the closing price. For a round-the-clock instrument the bar ends at 00:00 UTC. An instrument that
  did not trade keeps its last price.
* When the closing price of a holding is still missing 25 minutes after the bell, the account waits up to 15 more minutes
  and is not matched meanwhile. After that the close is booked without a snapshot: a gap in the curve, not an invented
  value. The time does not run while the sources are silent. Stored bars that end more than a week earlier mean that the
  instrument has stopped trading only when its sources answer and have no later price.
* Bars and dividends carry a split from midnight of its ex-date on, the books from the first trade on. An account that
  holds such an instrument is closed after that first trade.
* A deposit or withdrawal made after the return, before the catch-up, belongs to the day on which it was made.
* Margin is evaluated once, at the present prices. A shortfall that came and went while the server was off is no margin
  call; one that is there at the return starts its hour of grace then.
* No order fills at a price of the past: orders that waited for an open which passed in the meantime meet the first quote
  after the return (§3.1).
* Intraday snapshots are not made up. A bot is evaluated on the latest completed bar only.

### The kind of prices

Real symbols can have real or generated prices (`02-market-data.md` §3). An account is only ever valued and traded at
one kind.

* **Binding.** The first accepted order for a real symbol binds the account: `accounts.price_kind` is `real` in `live` mode,
  `generated` in `synthetic` mode and `mixed` in `hybrid` mode. Orders for `SYN-…` instruments bind nothing. A reset
  removes the binding. If the mode changes while an order is under way, the order is refused (`409 prices_changed`, or
  `price_kind_mismatch` when the account is bound to the former kind). It is not judged at the new price first: no
  refusal for lack of buying power is shown or stored then, and a preview or the closing of a position ends the same way.
* **Accounts from before this rule** are bound by migration 0008 as well as it can be known, by their first accepted order for a
  real symbol. The reference price of that order is compared with the stored daily bars of the seven days before it (adjusted for later
  splits, with a margin of 2%): within their range it has the kind of these bars, outside of it the other kind. Without such bars the source of the
  stored quote or price series counts, and without these the mode of the first start of the server. When a server in `hybrid` mode
  starts for the first time with this rule, all bound accounts become `mixed`.
* **Standing still.** When the kind of an account differs from the kind of the mode, nothing happens on it: no
  order, cancellation, deposit or change of rules (`409 price_kind_mismatch`), no fill, dividend, interest, margin check or snapshot, no bot or agent,
  no place on the leaderboard. It is shown at `positions.last_price`, the prices of its latest valuation, with their time and the reason
  (`AccountOut.standstill`). Its owner can read it, stop its automation, close it, or reset it, which
  starts it again at the present kind. Splits come from real sources only and are booked on accounts with real prices all the time.
* **Going on.** When the kinds agree again, the catch-up above closes the sessions in between at the prices of the account's kind, and
  matching begins after that. A bot is evaluated from the next bar on, an agent whose run became due runs once.
* **Competitions.** The first order binds all accounts of a competition, and later members join at its kind. While
  it stands still nobody can join, its standings are the last ones at its own prices without a comparison to the benchmark, and its start and
  its settlement wait for prices of its kind, however late.
* **Trade proposals** stay pending while the account stands still, and lapse as always.
* **Replay worlds** over generated history have the same prices in every mode. A replay over real history shows
  generated stand-ins on a server in `synthetic` mode, so its accounts are bound like those of the live world, and a step is refused while one stands still.

**Silent sources** are something else: the mode is right, but nobody delivers prices. Working orders wait. An account that
holds a symbol without an answering source gets no intraday snapshot and no margin check, and its session close waits for the daily
bar without a time limit, because the last quote is not known to be the close. After the first answer the catch-up does the rest.

## 2. Orders

### 2.1 Order model

| Field | Values / rule |
|---|---|
| side | `buy`, `sell`. A sell beyond the held quantity is a short sale (margin accounts with shorting enabled only) |
| type | `market`, `limit`, `stop`, `stop_limit`, `trailing_stop` |
| quantity | `qty` > 0, or — market orders only — `notional` > 0 (the quantity is derived from the fill price, truncated to the quantity quantum) |
| time in force | `day` (the current session, or the next one when submitted outside a session), `gtc` (expires after 90 calendar days), `ioc`, `fok` (market and limit orders only) |
| prices | `limit_price` (limit, stop-limit), `stop_price` (stop, stop-limit), exactly one of `trail_amount` / `trail_percent` (trailing stop) |
| flags | `reduce_only` (may only shrink an existing position; quantity is clipped at fill time) |
| links | `parent_order_id` + `oco_group`: bracket children (take-profit limit and stop-loss) wait in status `held` until the parent fills; siblings in one OCO group cancel each other. A distance (`pct`) counts from the fill price of the parent: below 1, or up to 10 for the target of a purchase |
| idempotency | optional `client_order_id`, unique per account; a repeated submission returns the original order |
| provenance | `source` (`user`, `copilot`, `agent`, `bot`, `api`, `system`), `source_ref`, free-text `note` (agents store their rationale here) |

### 2.2 Lifecycle

```mermaid
stateDiagram-v2
  [*] --> rejected: validation fails
  [*] --> held: bracket child
  [*] --> new: accepted
  held --> new: parent filled
  held --> canceled: parent canceled / rejected / expired
  new --> partially_filled
  new --> filled
  partially_filled --> filled
  new --> canceled
  partially_filled --> canceled
  new --> expired
  partially_filled --> expired
  filled --> [*]
  canceled --> [*]
  expired --> [*]
  rejected --> [*]
```

Every transition appends an `order_events` row. `replace` (change quantity or prices of a working order) is
implemented as an atomic cancel-and-new that keeps the order id and records a `replaced` event; an order that
is already partially filled can only reduce its remaining quantity.

### 2.3 Validation (at submission)

Checks run in this order; the first failure rejects the order with a machine-readable `reject_reason`:

1. account is active; world is not finished; at most 200 working orders per account; no split of the instrument waits on the
   account (`split_pending`, §6: its books count the old shares, and the market deals in new ones);
2. instrument exists, is tradable, has market data in this world, and is quoted in the account currency;
3. field shape per order type; prices positive; quantity respects the quantum (whole shares unless the account
   and the instrument allow fractions);
4. liquidity guard (when enabled for the account, always for accounts on the public leaderboard and in live competitions): an order that
   opens or enlarges a position in shares needs a reference price ≥ 1.00, and the position that would result if this order and every working order on the
   same side were filled must be ≤ 10% of the 20-day average daily volume. Small orders one after another therefore reach no further than one
   large one, and an order that only reduces a position always passes. A changed order is judged like a new one;
5. **sells**: quantity beyond the available long position (held minus quantity reserved by other working sell
   orders) requires a margin account with shorting enabled and a shortable instrument;
6. **buying power** (§5.1): the estimated cost of the order plus existing reservations must fit. The estimate
   uses the limit price, or for market/stop orders the reference price plus a 2% buffer, plus commission;
7. `reduce_only` orders must have a position to reduce.

Validation uses a *reference price* (the latest price visible in the world). It is stored on the order
(`ref_price`) for reservations and audit. Passing validation does not guarantee a fill: funds are checked again
at fill time (§4.3).

## 3. Matching

Prices used below: `P` = last trade price, `bid`/`ask` when the source provides a plausible pair, otherwise
`bid = ask = P`. `slip` = the account’s slippage in basis points (always adverse: buys pay more, sells receive
less). All fill prices are rounded to the instrument’s price tick, away from the trader.

### 3.1 Quote matching (live world)

An order can be matched only by a quote that the platform **observed** at or after the order’s acceptance, whose
price was made in the current session, and whose session state is *regular* (24×7 instruments are always in session). The trade must also have been
at most 5 minutes ago when the order fills, 20 with a source that is delayed by 15 (`offers.is_offer`): while a share is halted for news, or hardly
trades, the sources go on telling the last trade, at which nobody would deal any more. The order waits for the next one, and the preview says so. A `day` order that finds none
expires at the close. Coins are never halted, and their source tells the best bid and ask of the moment: with a plausible pair (within 5% of the last trade) they
can be dealt in between two trades as well.

| Type | Rule |
|---|---|
| market | fill at `ask × (1 + slip)` for buys, `bid × (1 − slip)` for sells |
| limit | buy: when `ask ≤ limit` fill at `ask` (price improvement), never above the limit; sell: mirror image |
| stop | buy: triggers when `P ≥ stop`; sell: when `P ≤ stop`; then fills as a market order on the same quote |
| stop-limit | triggers like a stop, then behaves as a limit order from that quote on |
| trailing stop | keeps a reference price (highest `P` since activation for sells, lowest for buys); the stop is `ref − trail` / `ref × (1 − trail %)` (mirror for buys); triggers like a stop |
| IOC / FOK | evaluated against the first eligible quote only; cancelled if not marketable |

Market orders accepted while the session is closed stay `new` and fill at the **official opening price** of the
next session (with slippage), if the first price of the session is seen within 10 minutes of the opening (25 with a source that is delayed by 15).
When it is seen later, because the server was off, the sources were silent or the account had to wait for a closing price, everybody can know by
then what the opening price was worth: the order meets the present price. Stops and limits accepted while closed are evaluated from the open: an order that
is already through its price at the open fills at the open (gap rule).

Because public quotes are polled, a price that touches a level between two polls is not seen. This makes limit
fills slightly pessimistic and stop triggers slightly late; both are documented limitations.

### 3.2 Bar matching (replay worlds and backtests)

An order accepted at the close of session *d* is first matched against bar *d+1* (`O`, `H`, `L`, `C`, `V`).

| Type | Buy | Sell |
|---|---|---|
| market | `O × (1 + slip)` | `O × (1 − slip)` |
| limit | if `O ≤ limit`: at `O`; else if `L ≤ limit`: at `limit` | if `O ≥ limit`: at `O`; else if `H ≥ limit`: at `limit` |
| stop | if `O ≥ stop`: at `O × (1 + slip)`; else if `H ≥ stop`: at `stop × (1 + slip)` | if `O ≤ stop`: at `O × (1 − slip)`; else if `L ≤ stop`: at `stop × (1 − slip)` |
| stop-limit | trigger as stop. Triggered at the open: limit rule on the same bar. Triggered inside the bar: fills at the stop price if that is within the limit, otherwise it becomes a plain limit order **from the next bar** | mirror image |
| trailing stop | first test the trigger with the stop derived from the reference *before* this bar (gap rule at the open, then `L`/`H`); only if it did not trigger, ratchet the reference with this bar’s `H` (sell) / `L` (buy) | mirror image |
| IOC / FOK | market: as above; limit: only if marketable at the open | |

Further bar rules:

* **Trailing stops** move at the end of the bar. When a bar runs up and closes below the moved stop, a real order would have
  been filled inside the bar; here it fills at the next open. The next open can be better or worse than the stop.
* **Strict-limit option.** With `limit_fill = "through"` a limit order needs the bar to trade *through* the
  limit (`L < limit` for buys), which is the conservative setting for backtests; the default is `touch`.
* **Volume participation (optional).** With `max_participation = p`, an order fills at most `p × V` per bar;
  the remainder stays working (IOC cancels it, FOK requires the full quantity). Off by default for paper
  accounts, available in backtest settings.
* **Bracket children on the entry bar.** A stop-loss child may trigger on the bar in which its parent filled
  when that bar’s adverse extreme reaches the stop. A take-profit child may fill on the entry bar only when the
  parent filled at the open.
* **Order of processing inside a bar**: corporate actions → sells and buy-to-covers → buys; children activated by a
  fill follow it at once. On each side the open comes first: market orders, then whatever the opening price has
  reached already (gap rule). After that stops go before limits, whichever was given first: when both a stop and a
  target lie inside the bar, the stop wins. The legs of an entry that fills beyond its target follow the same rule:
  they sell at once.
* A missing bar (halted or not yet listed instrument) or a bar without valid positive prices matches nothing;
  `day` orders still expire. Volume only matters when the account enables the participation cap.

## 4. Accounting

### 4.1 Position and cash updates

Each position stores a signed quantity `q` and the total opening cost `B ≥ 0` of that quantity. A fill of
quantity `f` at price `p` on side `s` with commission `c`:

* notional `n = f × p`, rounded to cents away from the trader (up for a buy, down for a sell), so that no
  number of tiny fractional orders gains from rounding;
* **cash**: buy `cash −= n + c`; sell `cash += n − c`. Short-sale proceeds are credited to cash and are locked
  by the margin requirement;
* **opening or adding** (fill direction equals the sign of `q`, or `q = 0`): `q ± f`, `B += n`;
* **reducing**: `closed = min(f, |q|)`, `removed = round(B × closed / |q|, 0.01)` (the whole remaining `B` when
  the position is closed completely); realized P&L `= closed × p − removed` for a long, `removed − closed × p`
  for a short (computed in money units on the closed notional); `B −= removed`;
* **crossing zero** is processed as a full close followed by an opening fill for the rest;
* commission is expensed (`fees_paid`, a `commission` ledger row); it is not capitalized into the cost basis. A cash
  account pays at most the cash it has after the trade, so a fee never creates a debt;
  Reported net P&L = realized + unrealized − fees + dividends − financing.

Average cost is derived (`B / |q|`), never stored. Every cash change writes one `cash_transactions` row with
the running balance, in the same transaction as the fill.

### 4.2 Valuation

`equity = cash + Σ q × mark`. The mark is the last price visible in the world (live: latest quote, falling back
to the last close; replay: the cursor bar’s close, or the last close of an instrument that has stopped trading). Unrealized P&L for a long is `q × mark − B`, for a short
`B − |q| × mark`.

Account performance is time-weighted so that deposits and withdrawals do not distort it: over consecutive snapshots
`r_t = (E_t − F_t) / E_{t−1} − 1`, where `F_t` is the net external flow since the previous one. The formula is exact
only for a flow at the end of the interval, so the account is also valued right after every deposit and withdrawal
(snapshot kind `flow`), and the return of a day is the product over its intervals. A deposit just before a gain
therefore cannot multiply the return. These values are not rounded to cents, or an account of a cent would double by
it. In the live world the closing prices are settled some time after the bell ([live cycle](#live-cycle)). An account
whose holdings all rest is then valued as of the bell, without the money moved since. An account that holds or has
traded coins since is valued as it is at the booking, and that value is dated right after the last movement. In either
case the points of the movements are restated: shares had their closing prices all that time, coins the price of the
moment. Interest is due on the balance at the bell, the fee for borrowed coins on the position at the booking. A
dividend that its source tells only on its ex-date or later (§6) is added to every value since the shares went ex: to
the closes, to the valuations within the day, and to each movement, but not to a value whose price of the share still
contained it, because the share had not traded since (`equity_snapshots.priced_at` notes when prices were made: of all
shares for a movement, otherwise of those that are older than the session of the value). Money that came or went in
between would otherwise thin the dividend out or multiply it (`snapshots.restate`). A return is never below −100%:
whoever owes money at the end of an interval has lost everything, and no later gain makes up for it.

Return, CAGR, volatility, Sharpe, Sortino, maximum drawdown, and the benchmark comparison are
computed from these daily returns. The benchmark counts with its dividends reinvested, because the account's equity
contains the dividends it received, and from the moment in which the account was opened or reset: where it stood then is noted in
`accounts.settings` (`benchmark_start`, a session and the movement since its close, as in competitions, §8). Without a note, or with one at
another kind of prices, it counts from the last close before that moment. A history of less than a year is not annualized: CAGR is then undefined.
Volatility, Sharpe, Sortino, beta and correlation need 20 daily returns, the rule of
[04 section 5](04-quant.md#5-metrics) for every place that shows them.
Trade statistics (win rate, profit factor, average holding time) come from
round trips reconstructed from fills; win rate and profit factor are given from 20 closed ones on.
A trade held across a split stays one round trip, on the new basis.

### 4.3 Funds check at fill time

The price at which an order fills can differ from the reference price used at validation (gaps). Immediately
before a buy fill, the engine recomputes what the account can afford (cash for cash accounts, initial margin
for margin accounts). If the full quantity is not affordable, the fill is reduced to the affordable quantity
and the remainder is cancelled with reason `insufficient_funds`. A notional order derives its quantity from
the actual fill price, so it never overspends.

### 4.4 Costs

| Model | Parameters | Default |
|---|---|---|
| commission | `none` · `per_share` (rate, minimum, cap as % of notional) · `percent` (fraction of notional: 0.001 = 0.1%, minimum) · `flat` (per order) | `none` |
| slippage | basis points on every market/stop fill | 1 bp (equities), 5 bp (crypto) |
| spread | used only when the source has no bid/ask: half-spread in bps added to market fills | 0 |
| financing | margin interest (APR on negative cash) and stock-borrow fee (APR on short market value), accrued daily on an actual/360 basis | 8% / 1% |

## 5. Buying power and margin

### 5.1 Buying power

* **Cash account**: `buying_power = cash − reserved`, where `reserved` is the estimated cost of working buy
  orders. Cash can never go negative; short selling is not available.
* Orders without a limit price are reserved at the reference price plus 2%.
* **Margin account**: with long market value `LMV`, short market value `SMV`, initial margin rate `im`
  (default 0.5, i.e. 2× leverage): `excess = equity − im × (LMV + SMV) − im × reserved_notional` and
  `buying_power = max(0, excess / im)`.

Simplifications against the United States rules, checked at the source in
[`docs/research/03`](../research/03-simulator-backtest-engineering.md) section 2 (the first is stated in the UI):

* No settlement delay: proceeds are available immediately. Real trades settle one business day later, and selling shares
  before they were paid for can freeze a real cash account for 90 days.
* No intraday margin rule. Margin is checked on marks at the evaluation points of §5.2, not after every trade. (The former
  pattern-day-trader rule ended on 4 June 2026; brokers may phase in its successor, an intraday margin
  requirement, until 20 October 2027.)
* The initial margin applies to the whole account at every opening trade. Regulation T asks for margin on the new trade only,
  and lets earlier gains be kept as credit; an account whose equity has fallen below 50% can therefore buy less here.
* No minimum equity of 2,000 dollars for a margin account.

### 5.2 Maintenance and liquidation

`maintenance = 0.25 × LMV + 0.30 × SMV`. The rates are those of FINRA Rule 4210 without its floors for cheap shorts
(at least 5 dollars a share, and below a price of 5 dollars the larger of 2.50 dollars a share and 100%): a short position in
a stock below about 17 dollars needs less margin here than at a broker. When `equity < maintenance`:

1. the account is flagged (`margin_call_since_ts`), a notification is published, and only risk-reducing orders are
   accepted. They become `reduce_only`, so they cannot open the opposite position when a forced sale fills first;
2. if the deficit persists at the next evaluation point (live: the next session open or 60 minutes, whichever
   comes first; replay: the next bar), the system cancels all open orders that are not reduce-only and submits `system`
   market orders that reduce positions pro rata until `equity ≥ 1.1 × maintenance`. The owner cannot cancel or
   change these orders (closing a position leaves them in place), but may close positions or deposit cash (after taking the account off the
   leaderboard, §8); they are cancelled (`margin_restored`) when the margin call ends;
3. if cash is still negative once every position is closed, it is set to zero with an `adjustment` ledger entry and the
   account is marked as *blown up* in its statistics. It stays usable, but its return is −100% from then on.

### 5.3 Financing

At each session close: interest `= max(0, −cash) × rate / 360` and borrow fee `= SMV × borrow_rate / 360`
(multiplied by the number of calendar days to the next session), posted as `interest` and `borrow_fee` ledger
rows. Interest is charged on the net cash balance: proceeds of short sales reduce it, and a positive balance earns nothing.
The borrow fee uses the market value; brokers commonly use 102% of the price rounded up to a whole dollar, which
costs clearly more only for low-priced shares. Both run from the trade, not from its settlement.

## 6. Corporate actions

Stored bars are **split-adjusted and not dividend-adjusted** (`02-market-data.md`), so historical prices are
continuous across splits and dividends appear as explicit cash events.

* **Cash dividend, ex-date *x***: before the open of *x*, each account receives `q × dividend` for a long position (a
  `dividend` ledger row) or pays it for a short. Companies pay weeks later; here the money moves with the ex-date, so
  equity does not dip in between. Total-return analytics therefore include dividends without distorting the price
  chart. In the live world it is the close before *x* that books the money, and prices contain the dividend until the
  share trades without it, from 4:00 in New York on *x* at the earliest. Until there is such a price, the account is
  valued without the dividend everywhere: in the value of the day, on the pages, in standings, at payments, for margin
  and buying power, and at the end of a competition. The close notes for it what it has booked ahead and from when on
  (`paid_ahead` in `accounts.settings`, `mapping.ex_dividend`), and a position tells its amount (`dividend_ahead`).
  The note stays until the share has traded without the dividend: past the closes of days on which it does not trade,
  and also for a dividend that became known late, because a price from before *x* contains it either way. A price that
  contains several dividends has a note for each of them, so that every one ends with the first trade without it.
  Replay worlds and backtests have no such note: a share without a trade on *x* counts there at its last price, which
  contains the dividend, until it trades again. Orders refer to the price of the market all the same: the present
  price of an order, a trailing stop and the liquidity guard follow the quotes. In the live world some sources publish
  a dividend only on or after its ex-date: each session close asks again, looks back at least 10 days and pays every
  dividend once (ledger reference `dividend`, `SYMBOL:ex-date`) on the quantity held before the shares went ex. The
  amount is per share of the ex-date: when a split takes effect on the same day, the shares held before count after
  the split. A dividend that the books have paid on the old number of shares, because its split (of the same day or of
  one before) was not known yet, is made right when the split is booked: `ledger` in the note of the split names the
  newest row of the ledger when it was told, and a second `dividend` row on the difference follows. When a split is
  told while the accounts are being closed one after the other, the pass stops: the accounts that are left are closed
  by the next tick, which knows the split. A fraction of a share that a split turns into cash gets each dividend once,
  too. The price at which it is settled contains all dividends since the day of that price: what has been booked of
  them is deducted, and none is paid on the fraction later. The ledger row of the split names that day. A dividend
  that is put off or given up before its ex-date is never paid (`02-market-data.md` §5).
* **Split, ex-date *x*** — relevant in the live world only, because backtests use split-adjusted history and a replay
  world keeps the prices it was created with (§1): when trading on *x* begins (its pre-market, or its open where there
  is none; never earlier, because quotes are on the old basis until then), position quantities are multiplied by the
  ratio (cost basis unchanged, fractional remainders paid out in cash at the previous close when the account does not
  allow fractions), and the quantities and prices of working orders are adjusted. Announced splits wait in the live
  world's settings and are confirmed before they are booked: one that was put off is dropped, one whose ratio has
  changed is booked with the new ratio (`02-market-data.md` §5). A split noticed late adjusts only shares bought and
  orders accepted before *x*. That holds also when they were all sold since: the shares the split added come back,
  their cost having been charged to that sale. Before a reverse split was known more may have been closed than there
  was, at a price per new share: what was got or paid for that is taken back at the average price of these trades,
  together with a debt that was written off because of it, and no position is left. Orders accepted on *x* before the
  split was known count as orders for old shares, too, as long as there was no price of that day: whoever gave them
  could see only the old one (`ordered_before` of the engine). Stored bars are refreshed with the new adjustment. A
  quote whose price was made before *x* (the previous close, until the first trade) is restated for valuation wherever
  the books already carry the split. While the split cannot be booked on an account, its orders on the symbol are not
  matched, no order on it is accepted or changed (`split_pending`; canceling is possible), and the account is not
  valued by the live cycle. The same holds for all accounts in the seconds between the first price on the new basis
  (or the start of a server that was off then) and the pass of the live cycle that books an announced split
  (`WorldView.due`): prices count per old share until then, at payments too. An order or payment that has read its
  prices before the split is booked on the account, and comes after it, reads them again (`access.mutation`).
* **The books hear of a split before they see its first price.** When a day begins in New York the live cycle looks up the stored splits of the last ten
  days that are not on all books (`MarketData.splits_between`): one may have become known after the last close, or concern a share that nobody held then
  and somebody has ordered since. After a start the simulator does so before the server answers its first request. A split that comes to light on *x* itself,
  or after a server was off on *x*, is told to the simulator before any price on the new basis is given out (`02-market-data.md` §5), and
  the simulator notes it at once: `splits_due` in the settings of the live world names the `accounts` whose books lack it, and the moment (`orders`) before
  which orders were given for old shares. From then on the rules above hold until the next pass of the live cycle books it. Whoever has read
  the shares of an account and then waits for their prices compares `MarketData.splits_told` and reads both again when it has changed. A pass of the live
  cycle collects all its prices before it looks at the splits.
* **One basis for everything that is shown next to the books.** The live world's settings keep the latest splits that
  the books follow (`split_bases`), and every price that comes from the market data is restated for them when it was
  made before (`quote_of_books`): quotes and their stream, the order ticket, movers, minute bars, and what tools and
  agents of the AI features read. Before trading on the new basis begins, bars count per new share already (from
  midnight in New York on), quotes and books per old one; the decisions of bots wait for that time to pass.
* **While a price is held back** because a split may be behind it (`02-market-data.md` §5), pages show the last price
  before it. The sessions of an account that holds the share are closed when the matter is settled, from that day on,
  and so are competitions, however long it takes. A bot compares the splits on the books before it reads the bars with
  those after it has read its last price, and starts again when they differ.
* **Fractions, and several splits.** A fraction of a share is settled at the last price before *x*, whenever the split
  is booked. While that price is not known (silent sources, a server on generated prices) the split waits on the
  accounts that need it, on which the new prices count per old share until then (`WorldView.on_books`), and the later
  splits of the symbol with it: several splits of a symbol are booked in the order of their ex-dates, and one that
  nobody announced, or that was forgotten when the process ended, is looked up before a later one is booked. When the
  sources answer without a bar of that day, the present price is taken. The ledger row of the split names the
  fraction, the cash and the day of the price, and a session before *x* that is closed later is valued with the
  fraction as a share. A split leaves no row on an account that held nothing when it came; the sessions and dividends
  before it count the earlier shares on the present basis all the same.
* Symbol changes, mergers, spin-offs and delistings are not automated. An instrument that stops receiving
  data matches nothing and stays valued at its last close. (A staleness mark and an administrator action that
  retires an instrument are deferred.)

## 7. Automation on an account

At most one automation may be active on an account at a time:

* a **strategy bot** (`deployment`): the strategy spec is evaluated on each completed bar; resulting order
  intents pass normal validation; orders are tagged `source = bot`;
* an **LLM agent**: see `06-ai-features.md`; orders are tagged `source = agent` and pass the agent risk limits
  first.

The account owner can always trade manually on the same account and can pause the automation, which cancels
its working orders on request.

## 8. Leaderboard and competitions

### Leaderboard

* **Global leaderboard**: live-world accounts whose owner opted in (`public = true`). Ranked by time-weighted
  return over 1 month, 3 months, year-to-date and since the record began, from a record of at least 5 sessions on.
  Accounts that stand still (§1) are left out. Maximum drawdown, Sharpe and the number of attempts are displayed next to the return;
  Sharpe from 20 sessions inside the period on, over the same risk-free rate as the account's own report
  ([04 section 5](04-quant.md#5-metrics)).
* **The record** of an account that was opened in public begins with its opening. That of an account that is made public later begins with the
  first close after that (`public_since` in `accounts.settings`) by which everything it holds has traded again: news from a trading halt that goes on over
  the close is known at the publication, and not yet in the price. A daily bar does not tell when the last trade of its session was, so a close that comes
  from one counts only when the whole session came after the publication; coins are traded until the end of their day. What has not traded for 16 days, longer than exchanges ever rest and than the SEC suspends
  a share, is not waited for (`leaderboard_rules.record_waits`). A record that had to wait begins with the first close from `record_from` on. The record starts over when the account is made private and public again: whoever
  opens many accounts could otherwise show the best of them afterwards. Accounts that were public before this rule was introduced count in full.
* **The least base.** No return is measured from less than 500, neither that of the record nor that of a period: with a fee of the owner's own choice nearly
  all of the least equity can be burnt, before the record begins or a month before today, and on the few dollars that are left the rounding of cents makes a return.
* A reset erases the track record: the account must complete five sessions again before it is ranked.
* **Attempts.** Whoever begins many records has a good one among them by chance, so the ranking tells how many the trader has begun: with every opening in
  public, publication and reset of a public account, over all accounts of the live world, closed and private ones included (`public_records` in
  `accounts.settings`; for accounts from before the count migration 0013 enters one). Accounts of competitions and replay worlds do not count.
* **What may be there** (`leaderboard_rules`). An account begins with an equity of at least 1,000 (`422 leaderboard_equity`): amounts are rounded to
  cents, which on a few dollars makes a return of its own. The liquidity guard (§2.3) always applies; an account with positions or open orders that it
  would refuse, or that have no present price, cannot be published (`409 not_for_leaderboard`). Beside real prices there is no trade in generated instruments
  (`leaderboard_symbol_not_allowed`), because whoever knows the configuration of the server can compute their coming prices. Orders that only reduce what is held of
  them already are accepted.
* **Payments.** A public account takes no deposits and withdrawals (`409 public_account`). The time-weighted return neutralizes them only by the prices known
  here, and these follow the real ones by seconds to minutes, or by a night: money paid in for that time would thin out a loss, and money taken out
  would concentrate a gain, a thousand times a day if need be. Whoever wants to pay, for example to end a margin call, makes the account private first; back on the
  leaderboard, its record begins anew.

### Competitions

A competition is a game among users of one installation: everybody starts with the same simulated cash in the same market
and is ranked by the return on it, or by its difference to the benchmark. `app.sim.competitions` is the service, `app.sim.competition_rules` the rules,
`app.sim.competition_clock` the start and the end, `app.sim.standings` the ranking.

**Markets.**

| | `live` | `history` | `generated` |
|---|---|---|---|
| World | the live world | a replay world of real history that is created with the competition | a replay world whose prices are generated for this competition only |
| Clock | the wall clock | the organizer's | the organizer's |
| Window | `start_at` to `end_at`: starts at most 90 days ahead, lasts between one hour and 366 days | first to last session, at most five years | the same, from 2020-01-03 on |
| Can a member look ahead? | no | **yes**: history is public, and a world of one's own can play the same days. The page says so | no |

* The world of a replay belongs to the competition and not to the organizer. Only the organizer and administrators step, play, pause
  and run it; nobody can rename it, extend it or delete it separately, and nobody can open another account in it.
  Members read the market as of its clock and trade in their own account.
* A generated market has a random seed of 128 bits, drawn when the competition is created. Its prices are computed when they are read
  and are never stored in the shared bar tables. No route, log line, error or AI tool returns the seed, and no private world, backtest or
  other competition can be created with it. Generated markets of all seeds agree on the price of one anchor day (2020-01-02), so these
  competitions start after it.
* `SYN-` instruments also exist outside such a market, with prices that follow from the server's configuration. In a `live` or `history`
  competition they are refused unless the organizer lists them.

**Window.** Orders are accepted from the start until the end, and the clock alone decides; no stored status is asked. A live
competition compares the wall time with `start_at` (inclusive) and `end_at` (exclusive). A replay stands at the session *before* the first one
when it is created; the first step of the organizer completes the first session and starts the competition. It has ended when its clock
reaches the last session. Outside the window every order is refused with `competition_not_started` or `competition_ended`, whatever its
source.

**Rules.** Fixed at creation, equal for all: starting cash, account type, account settings (costs, shorting, margin, limits),
an optional list of at most 50 symbols, whether bots may trade, whether AI agents may trade, whether one can join after the start,
and four optional rules on positions and ranking (below). All of them can be read before joining, with their exact values and the calendar of a
replay: on the page of a public competition, and with the join code for a private one. A setting without an effect in the market of the competition is listed
as what holds there: no spread on daily bars; live, no limit to the share of the volume, and limit orders that fill when the price touches the limit. The module `competition_rules` is the only place that applies them to orders. Submission, preview, replacement and closing a position ask it, for
orders by hand, approved proposals of the copilot, bots, agents and API tokens. An order sent with an API token counts as a bot's order, and so does changing an
order or approving a proposal with one; a proposal that the user approves in the browser counts as the user's own. A bot or agent whose kind is not allowed cannot be attached to the account either. The liquidity guard
is always on in live competitions. Competition accounts take no deposits, withdrawals or resets, their settings are fixed,
they are not on the global leaderboard, and they are closed by leaving or by the end, not by hand.

**Largest position and lowest price.** `competition_rules.order_limit` judges an order inside the account guard, on the state it is
going to change, so that two orders at the same moment cannot pass together.

* *Largest position* (5 to 100% of the equity). Counted is the absolute value of the position that would result if this order and every working
  order on the same side were filled, each at the highest price at which it can be expected to fill. An order beyond that is refused with
  `competition_position_too_large` and the largest quantity that is still possible; it is not cut, whoever sends it. The preview names this
  quantity before the order is sent (`position_limit`). A position that has grown beyond the limit through its price is not cut either, but
  cannot be enlarged.
* An order that only reduces the position is always accepted. If it could open a position beyond the limit because a working stop or target closes the
  position first, it is accepted as a *reduce-only* order. Only if other working sales already amount to more than the position and the limit
  together is a reduce-only order refused as well; canceling one of them helps.
* An order that crosses zero is judged by the position on the other side.
* *Lowest share price* (up to 10,000). Below it no position can be opened or enlarged (`competition_price_too_low`), but any can be closed. That holds for the present price and for
  the price an order names: a purchase with a lower limit and a short sale with a lower stop are refused, too. Coins are exempt, because
  the price of one coin says nothing about its liquidity.
* Replacing an order is judged like a new one, without the order that is replaced. Splits, liquidations and the exits of a bracket are not orders of a member and are not judged.

**Joining.** Public competitions are listed for every user. A private one is invisible (404) to everybody but its members, its
organizer and administrators, and needs a join code: 16 characters, 79 random bits, shown once to the organizer, stored as a SHA-256 hash
only, renewable (the old one stops working at once), entered without regard to case, spaces and dashes, limited to 10 attempts and then one a minute per user, whether they read the rules or join.
A wrong code always gets the same answer (`invalid_join_code`), whatever competitions exist. The code is looked up by its hash, so
the time of the answer says nothing about how much of a guess was right. A member has one account in it. The organizer does not
take part automatically; they join like others, without a code.

**Leaving.** Before the start the membership and the account are deleted. Later the working orders are canceled, automation stops, the
account is closed and the member is listed as withdrawn, without a rank, with the value at that moment. Such a member can still follow the
competition, but not join it again.

**Limits.** Five competitions that have not ended per organizer (`SQ_MAX_COMPETITIONS_PER_USER`) and 100 members each
(`SQ_MAX_COMPETITION_MEMBERS`). Competition accounts and worlds do not count against the user's limits for private ones.

**Standings.** Rank, display name, equity, return on the starting cash, the difference to the benchmark, maximum drawdown on the points of
the equity line (session closes; in live competitions of up to two weeks also the valuations every five minutes), and the number of the member's orders that were executed at least in part; the platform's own orders, the sales of a margin call,
do not count. Equal results share a rank. With a *minimum number of trades* (up to 100 such
orders), members below it are listed after all others, without a rank and with the number they miss; the notice of the end tells them why. Members, the organizer and administrators see them; nobody sees the
positions, orders or accounts of others. The five leaders' equity lines and the reader's own are part
of the answer. Standings are computed at most once in ten seconds per competition, or when its clock has moved or a user was deleted.

**Difference to the benchmark.** The member's return less the return of the world's benchmark (dividends reinvested) since the member's own start: the
start of the competition, or the moment of joining for those who came later. The organizer can rank by it, but only where joining after the start is
allowed: otherwise all members have the same start, and the order is that of the return. A member who has withdrawn has no such figure.

* In a replay the starts are session closes and follow from the first snapshots. In a live competition the start, later joiners and the end are
  noted as a session and the movement since its close (`app.sim.benchmark_since`, stored in the `rules` document under `benchmark`), so that a
  later split or restated history does not falsify them.
* A start in a live competition is noted with the first price of a session that is asked for after it, as an order that waits would fill at. Until then the
  benchmark has not moved for the member: at night, on weekends, while its source is silent or the server is off. If the last close counted instead, whoever
  joins in the evening would get the gap of the next opening, which everybody can foresee by then, as a difference without a trade.
* A start that was noted at generated prices is never compared with real ones, nor the other way round: the next price is noted instead.
* While no price of the benchmark is to be had at all, the standings rank by return and say so; the final standings wait for its closing price as they do
  for the others. Who has no rank (withdrawn, or too few trades) does not count here.
* Competitions created before these rules existed have none of them.

**The end.** From the end on no order is accepted, and bots and agents of the accounts are no longer called, and
stopped by the settlement. In this order, each step one transaction: the closing prices are determined and stored;
every account's working orders are canceled (`competition_ended`), its last value is recorded and it is closed; the
final standings are stored together with the status `finished`. They never change again. In a replay the closing
prices are the closes of the last session, and orders placed after it do not exist. In a live competition that ends
within a session they are the latest prices, as long as the session goes on. If it ends at the bell or later, or the
session is over when the server handles the end, be it by seconds, they are the closes of the session of the end, on
the split basis the positions had then: the latest price may be from the trades after hours. Real closing prices are
settled twenty minutes after the bell, that of the benchmark too, which is waited for in every competition that has a
price of it. What trades on meanwhile, coins for example, counts at the first price after the end: it is stored with
the competition at once (`at_end` in the `rules` document, with the latest split that was known then), and from then
on the standings, the pages of the accounts and the books use it. When a split before the end comes to light later,
the price is noted anew: the first one may be that of an old share. For a share that has not traded in the session of
the end, the price as it was told and its time are noted as well (`at_end_untraded`): a dividend that the sources tell
only afterwards is still taken out of it. While closing prices are missing or a session of an account has not been
closed yet, the settlement waits and tries again with every tick, for at most 45 minutes (without a limit while the
sources are silent, or while a price is held back because a split may be behind it); after that it goes on with the
last known prices and says so in the log. It waits without a limit as long as a split is missing on the books of a
member (§6). A dividend of the session of the end that became known on its ex-date only, after the last close of the
accounts, is booked when they are closed. Some sources tell a split, too, on that day only. After the end they are
therefore asked again for whatever the members hold or have traded within the last ten days
(`MarketData.refresh_actions`), in the background: at their pace it takes minutes for many shares, and the live cycle
goes on after the settlement only. Those that do not answer are waited for like prices. A split that comes to light is
booked by the next pass of the live cycle, before the settlement goes on. What no source can tell any more counts at
the price of its last valuation. A share that has not traded since the ex-date of a dividend that the books have
counts without this dividend at the end, too (§6). The value of an account is the same on its page, in the list of
accounts and in the standings, whether it goes on, has been left, stands still (§1) or is settled: a settled account
keeps its final prices for good, whatever kind of prices the server offers later. Nothing that happens in the market
after the end touches the accounts. A split after it is not applied: sessions closed later use the closing prices and
dividends as they were on the old shares. In particular a dividend counts only if its ex-date is a session that began
before the end: the closing prices before it still contain the dividend. An interruption at any point, also a stop of
the server, is made up at the next start: what was stored is found and not done twice. Until the final standings are
stored the state is `settling`.

**People.** The game does not depend on the organizer. When they delete their account, or it is disabled, the competition, its world and the
accounts stay, and an administrator can do what the organizer could. The organizer can delete a competition before it starts, and later only
while nobody else has taken part; an administrator can always. A member who deletes their account disappears from a running
competition with the account; in final standings the result stays and the name is replaced by *Deleted user*.

**Notices.** Members are told when the competition starts, ends (with their own place) or is deleted. A notice is sent after the
change is stored, once and without a guarantee: when the server stops in between, it is lost, the change is not.

## 9. Remarks and habits

In one experiment with students, short messages at the moment of a decision taught more than the game alone; other work found that game elements lead to more
and more random trading ([prior art](../research/02-prior-art.md#does-a-simulator-teach-anything)). The platform therefore states facts and
has no badges, points or praise. Remarks and habits belong to the user's own accounts; nobody else sees them, not in a competition either.

### Remarks in the preview of an order

`app.sim.remarks` is pure over the account state after the accepted order, the prices visible in the world, and the newest executions. In a replay
world it therefore knows nothing later than the clock. It returns typed facts with their figures, the most relevant first; the client writes the
sentence. A remark never refuses, delays or changes an order. Only the preview for the user asks for them, not the tools of the models or bots, and an order that would be refused
gets none.

| Order | Remark | Shown when | Why this threshold |
|---:|---|---|---|
| 1 | the order would make one symbol X% of the account | the order enlarges the position, and with the working orders of its side it is worth more than 20% of the equity (single share or coin, leveraged or inverse fund) or 40% (other fund) | 20 to 25% is what organizers of learning games set as the largest position. A sector or bond fund spreads the risk of a single issuer, but not that of its theme |
| 2 | the order enlarges a position at a loss | the price is at least 5% on the wrong side of the average cost | less is the noise of a few days |
| 3 | a winner is sold while a loser has been held much longer | the position is reduced at a gain of at least 5%, and another one at a loss of at least 5% has been held for at least 28 days and three times as long | both must be clear, or the remark would come at every sale |
| 4 | many round trips and their cost | at least 10 round trips closed and 20 executions in the last 20 sessions, and costs above zero | one round trip every second session; the percentage then rests on at least 20 executions |

* **Whole-market funds are never remarked by size.** Holding one of them is what diversification means. They are a fixed list in the module (total-market,
  large-index and broad bond funds such as `VTI`, `SPY`, `VT`, `BND`, and `SYN-MKTX`): the data sources do not say what a fund holds. A fund that is not in the list
  counts as an ordinary fund. Leveraged and inverse funds are recognized by their name.
* Costs are commissions and the configured slippage of all orders but limit orders, relative to the present equity.
* The database does a bounded amount of work: one indexed row tells whether there were 20 executions in the 20 sessions; only then are the newest executions read, at
  most 1,000. If there were more, the figures are lower bounds and say *at least*.
* The client shows one remark: the most relevant one that was not shown for this symbol and account on the same calendar day (of the user's clock; the fourth kind once a day
  per account). It remembers that in the browser. The remark stays while the same order is being changed.
* Preference `order_remarks` in the user's settings, on by default. It can be switched off in the remark itself and in the settings; then the server computes none.

### Habits on the performance page

`app.sim.habits` measures the newest 5,000 executions of an account: the largest position now, the value bought and sold, commissions and slippage, turnover (value traded relative to the average
equity at session closes), the median holding time of winners and of losers, and the share of winners and of losers that was closed
(closed out of closed and open ones). A winner is a round trip with a gain after commissions, or an open position above its cost.

* Counts and sums are always given. Everything else needs 20 closed round trips, and a share also 20 winners or losers respectively; the
  page shows a dash with the reason.
* Round trips are rebuilt from the executions as in the list of round trips: partial fills belong to one trip, splits are applied, an execution that crosses zero ends one trip and begins
  another. If the history is cut at 5,000, a trip that began before the cut is left out instead of being counted with half of its fills.

## 10. Concurrency and failure behaviour

* Every account mutation runs inside the account guard (in-process lock + one short write transaction).
  Matching never performs I/O: quotes or bars are loaded first, then the guard is taken. `app.sim.guard` lists all locks and
  the order in which they are taken.
* Order submission is all-or-nothing: the order row, its event, and (for an immediate fill) the fill, position,
  cash and ledger rows commit together.
* The live loop is idempotent: a quote can only fill an order that is still working when the guard re-reads it,
  so a crash between quote fetch and commit loses nothing and duplicates nothing.
* A session close that fails for one account is repeated for that account by the following ticks, also after a restart.
  Until then the account is neither matched nor valued. The exception is a due split that cannot be booked: only orders on that
  symbol rest (§6). If the account trades before a missed close is made up, that session gets no snapshot.
* Sessions missed while the application was down are closed one by one at the next start (§1).
* A replay step is atomic per account and records the cursor last; after a crash the step is repeated only for
  accounts that have not yet processed that bar (`accounts.last_bar_ts`).

## 11. Known limitations

* Quotes from public sources can be delayed and usually lack real bid/ask sizes; the simulator assumes
  unlimited liquidity at the quoted price unless participation limits are enabled.
* Daily-bar matching cannot know the intraday path; the conservative conventions above replace it.
* Competitions: whoever organizes a replay competition and takes part in it decides when the clock moves, which the others cannot
  see coming. On an installation that runs on generated data only, the live market and "real history" are generated from the server's
  configuration: whoever knows it can compute coming prices, so only the generated market of a competition is safe there. Backtests use the
  installation's data and never a competition's generated market.
* A whole-market fund that is missing in the list of §9 is remarked like a sector fund. The largest position of a competition is measured per symbol: two funds on the same index are two positions.
* Not modelled: options and futures, extended-hours trading, settlement cycles, intraday margin rules, regulatory fees on sales, hard-
  to-borrow lists, limit-up/limit-down bands and the auction after a trading halt (orders wait for the first trade that is seen, §3.1), taxes, mergers
  and spin-offs.
* A share that trades less than once in five minutes fills late: its orders wait for the next trade, although in a real market somebody may be offering in between.
  What the sources tell as bid and ask of a share cannot be told from what they told before a halt.
* The public ranking reads at most 2,000 accounts, the oldest ones first.
* A dividend that its source moves or withdraws in the night between the close that has booked it and its ex-date stays booked.
