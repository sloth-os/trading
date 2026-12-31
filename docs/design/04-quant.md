# Quant Workbench

`app.quant` turns a **strategy specification** into decisions, and decisions into evidence: backtests,
optimizations. It is a pure package — no database, no network — so it can run in worker processes and be tested
exhaustively. `app.workbench` adds what needs a database: the strategy library, the backtest and optimization
jobs, the bots and the screener. Orders are executed by the same engine the simulator uses
(`app.engine`, see `03-simulator.md`).

## 1. Strategies are data

A strategy is a JSON document, never code. The reasons are safety (nothing a user or a model writes is ever
executed), reliability (a model can be constrained to a schema and its output can be validated and repaired),
and reuse (the same document drives backtests, replay worlds and live bots).

### 1.1 Strategy spec (schema version 1)

```json
{
  "schema_version": 1,
  "name": "Trend-filtered SMA crossover",
  "description": "Long when the fast average crosses above the slow one while the market is in an uptrend.",
  "mode": "signals",
  "timeframe": "1d",
  "universe": ["AAPL", "MSFT", "NVDA"],
  "params": {
    "fast": {"value": 20, "type": "int", "min": 5, "max": 50, "step": 5, "description": "fast SMA length"},
    "slow": {"value": 100, "type": "int", "min": 50, "max": 250, "step": 25, "description": "slow SMA length"}
  },
  "indicators": {
    "fast_ma": "sma(close, fast)",
    "slow_ma": "sma(close, slow)",
    "market_up": {"symbol": "SPY", "expr": "close > sma(close, 200)"}
  },
  "signals": {
    "long_entry": "crossover(fast_ma, slow_ma) and market_up",
    "long_exit": "crossunder(fast_ma, slow_ma)",
    "short_entry": null,
    "short_exit": null,
    "rank_by": "roc(close, 60)"
  },
  "sizing": {"method": "percent_equity", "value": 0.2, "max_positions": 5},
  "risk": {"stop_loss_pct": 0.08, "take_profit_pct": null, "trailing_stop_pct": null,
           "atr_stop_multiple": null, "atr_period": 14, "max_holding_bars": null,
           "max_drawdown_stop_pct": null},
  "plots": ["fast_ma", "slow_ma"]
}
```

| Block | Meaning |
|---|---|
| `mode` | `signals` — per-symbol entry/exit rules; `rebalance` — periodic portfolio construction (§1.3) |
| `timeframe` | `1d` in v1 (the field exists so intraday bars can be added without a schema change) |
| `universe` | default symbols (1–50). A backtest or a bot may override them |
| `params` | named numeric constants with optional search ranges for the optimizer; usable in any expression |
| `indicators` | named series. A string is evaluated on each traded symbol; the object form evaluates on one fixed symbol (market filters, inter-market signals) and is aligned by date. Indicators may reference earlier indicators |
| `signals` | boolean expressions evaluated at each bar close; `rank_by` orders simultaneous entry candidates (highest first) |
| `sizing` | `percent_equity` (fraction of equity per position), `fixed_notional`, `fixed_qty`, or `risk_based` (`risk_pct` of equity divided by the stop distance); `max_positions`; `max_position_pct` cap |
| `risk` | protective exits attached to each entry as bracket orders (fixed or ATR-based stop, take-profit, trailing stop, which replaces the fixed stop), a time stop, and a strategy-level drawdown stop that flattens and halts |
| `plots` | indicator names to draw over the price chart in results |

### 1.2 Signals mode semantics

At the close of each bar *t*, per symbol, using data up to and including *t*:

1. If the strategy is halted by its drawdown stop: nothing.
2. Position open and (`*_exit[t]` is true or the time stop is reached): submit a closing market order.
3. Flat and `long_entry[t]` (or `short_entry[t]`) is true, and the exit rule for that side is not true on the
   same bar: the symbol becomes an entry candidate.
4. Candidates are ordered by `rank_by` (descending; universe order when absent) and admitted while fewer than
   `max_positions` positions (open plus pending) exist. Each admitted entry becomes a market order sized by
   `sizing`, with bracket children from `risk`.

Orders execute at the **next bar’s open**. There is no pyramiding in v1: an entry signal for a symbol that
already has a position is ignored. Warm-up bars (where any referenced series is undefined) never signal.

### 1.3 Rebalance mode

```json
"rebalance": {
  "schedule": "monthly",
  "filter": "close > sma(close, 200)",
  "rank_by": "roc(close, 126)",
  "rank_order": "desc",
  "top_n": 3,
  "weighting": "equal",
  "weights": null,
  "vol_window": 60,
  "max_weight": 0.5,
  "cash_buffer": 0.02,
  "drift_threshold": 0.0,
  "fallback_symbol": "SHY"
}
```

On each rebalance bar — the **first bar of a new period** (`daily`, `weekly`, `monthly`, `quarterly`) or every
`n` bars — at the close:

1. eligible symbols = universe members with data whose `filter` is true (all, when absent);
2. rank by `rank_by`, keep `top_n`;
3. weights: `equal`, `inverse_volatility` (1/σ of daily returns over `vol_window`), `score` (proportional to
   positive `rank_by` values) or `fixed` (the `weights` map, e.g. 60/40); cap at `max_weight`; scale to
   `1 − cash_buffer`; any unallocated weight goes to `fallback_symbol` when given;
4. target value per symbol = `equity × weight`; orders are the differences from the holdings at the close. A sale is
   an order over a quantity (`difference / close`), a purchase one over an amount of money. Nothing is traded when
   every weight is within `drift_threshold`, and a difference below 0.05% of equity is left alone.

Orders execute at the next open, sells before buys; the funds check at fill time (`03-simulator.md` §4.3)
absorbs opening gaps. Buys use at most 99.5% of buying power (room for commissions) and are scaled down together
when they exceed it. Rebalance mode is long-only in v1; an existing short position is left alone with a note.

### 1.4 Validation

`validate_spec(spec) → [issue]`, each issue with `level` (`error` | `warning`), a JSON path and a message
precise enough for a model to repair the spec. Limits of fractions are given in percent, as the form shows them; whoever writes
8 for 8% reads “less than 100% (got 800%)”:

* schema errors (unknown fields are rejected), unknown symbols, more than 50 symbols, more than 20 parameters,
  more than 40 indicators;
* every expression parses, type-checks (signals must be boolean series, `rank_by` numeric) and references only
  known names; no cycles among indicators;
* parameter values inside their ranges; window arguments are positive integers after substitution;
* warnings: no exit rule and no protective stop; lookback longer than a typical data window; `fast ≥ slow`
  style inconsistencies detected by a dry run that produces no signals on sample data.

## 2. Expression language

A small, side-effect-free language with Python’s expression syntax.

* **Parsing.** The text is parsed to a syntax tree with Python’s `ast` module in `eval` mode and immediately
  converted by a strict whitelist: numeric and boolean literals, names, calls to catalogue functions with
  positional arguments, unary `+ - not`, binary `+ - * / % **`, comparisons, `and` / `or`. Anything else —
  attributes, subscripts, strings, lambdas, comprehensions, starred or keyword arguments — is a validation
  error. The tree is never compiled or executed by Python. Limits: 500 characters, 200 nodes, depth 25.
* **Types.** `number` (scalar), `series` (float array aligned to the bars), `bool series`. Window and period
  arguments must be scalar integers known before evaluation (literals or parameters), which lets the validator
  compute each expression’s warm-up length statically.
* **Evaluation.** A tree-walking interpreter over NumPy arrays. Arithmetic propagates `NaN`; division by zero
  yields `NaN`; comparisons with `NaN` are false; common sub-expressions are cached per symbol.
* **Causality.** Every catalogue function is causal: its value at bar *t* depends only on bars ≤ *t*. There is
  no function that shifts data forward. A property test perturbs future bars for every function and asserts
  that past outputs do not change, so look-ahead cannot be expressed in the language.

### Function catalogue

| Group | Functions |
|---|---|
| Price fields | `open`, `high`, `low`, `close`, `volume`, `hl2`, `hlc3`, `ohlc4` |
| Averages | `sma(x, n)`, `ema(x, n)`, `wma(x, n)`, `rma(x, n)` (Wilder), `vwma(x, n)` |
| Momentum | `roc(x, n)`, `mom(x, n)`, `rsi(x, n)`, `macd(x, fast, slow)`, `macd_signal(x, fast, slow, signal)`, `macd_hist(x, fast, slow, signal)`, `stoch_k(n, smooth)`, `stoch_d(n, smooth, d)`, `cci(n)`, `willr(n)`, `mfi(n)` |
| Volatility & bands | `atr(n)`, `natr(n)`, `true_range()`, `stdev(x, n)`, `bb_upper(x, n, k)`, `bb_lower(x, n, k)`, `bb_pctb(x, n, k)`, `bb_width(x, n, k)`, `keltner_upper(n, k)`, `keltner_lower(n, k)`, `donchian_high(n)`, `donchian_low(n)` |
| Trend | `adx(n)`, `plus_di(n)`, `minus_di(n)`, `linreg_slope(x, n)`, `supertrend_dir(n, k)` |
| Volume | `obv()`, `volume_ratio(n)` (volume ÷ its `n`-bar average) |
| Rolling statistics | `highest(x, n)`, `lowest(x, n)`, `rolling_sum(x, n)`, `zscore(x, n)`, `pct_rank(x, n)`, `corr(x, y, n)`, `returns(x, n)`, `volatility(x, n)` (annualized) |
| Shifts & events | `lag(x, n)`, `change(x, n)`, `crossover(a, b)`, `crossunder(a, b)`, `rising(x, n)`, `falling(x, n)`, `bars_since(cond)`, `any_in(cond, n)`, `all_in(cond, n)` |
| Math | `abs`, `sqrt`, `log`, `exp`, `min(a, b)`, `max(a, b)`, `clip(x, lo, hi)`, `if(cond, a, b)`, `nz(x, default)` |
| Calendar | `day_of_week()` (0 = Monday), `day_of_month()`, `month()` |

Conventions follow common charting practice: `ema` and `rma` are seeded with the simple average of the first
`n` values; `rsi`, `atr` and `adx` use Wilder smoothing. Where published implementations differ: `stdev`, the Bollinger bands
and `zscore` use the population deviation, `volatility` the sample deviation; the true range of the first bar is
`high − low`; `obv` starts at 0; `rsi` is undefined while the price has never moved; `pct_rank` compares with the
earlier values of the window only; `supertrend_dir` starts in an uptrend and is positive in one. Sources and test vectors:
[`docs/research/03`](../research/03-simulator-backtest-engineering.md) sections 4 and 6. Each function has a reference implementation written
as a plain loop in the tests. The catalogue (name, signature, description, warm-up) is a data structure:
the validator, the documentation page, the function tables of the [guide](../guide/strategies.md#function-catalogue)
(`backend/scripts/strategy_reference.py`), the editor’s autocomplete and the LLM prompt are generated from it.

## 3. Strategy runner

```text
runner   = StrategyRunner(spec, param_overrides)
prepared = runner.prepare(bars_by_symbol)          # evaluates all indicator and signal series (vectorized)
intents  = runner.decide(prepared, i, portfolio, state)   # decisions at bar index i → order intents, new state
```

`prepare` is pure array computation. `decide` reads only index `i` of the prepared series plus a read-only
portfolio view (equity, cash, positions, working orders) and a small JSON-serializable state (entry bars for
time stops, equity peak for the drawdown stop, last rebalance period). The backtester calls `decide` for every
bar; a bot calls it for the latest completed bar. Because every series is causal, both see identical values
for the same bar.

That holds only if the values do not depend on where the loaded history starts. Windowed functions need their
warm-up; the exponential averages and Wilder’s averages (`ema`, `rma`, `rsi`, `macd`, `atr`, `adx`, …) also need
time to forget the value they were seeded with. The catalogue therefore states a **settling** time next to the
warm-up (12 windows for `ema`, 24 for Wilder’s average: less than 1e-10 of the seed is left), the compiler adds
both up to the strategy’s `history_bars` (at most ten years beyond the warm-up), and backtests, quick backtests
and bots all load that many bars before their first decision. A backtest starts to trade after the warm-up even
when an instrument is too young for the settling time.

An **order intent** is `{symbol, side, qty | notional, reduce_only, bracket {stop_loss, take_profit,
trailing}, tag}`. Bracket levels may be relative to the parent’s fill price (percent or ATR multiples resolved
at entry), so protective exits are placed where the position was actually opened.

## 4. Backtester

Event-driven over the union of the symbols’ bar dates:

```text
for each bar date t:
    apply dividends with ex-date t
    match working orders against bar t           (engine: open → intrabar levels, sells before buys)
    mark to market at close t, accrue financing, check margin, record equity
    intents = runner.decide(prepared, t, portfolio, state)
    validate and queue the resulting orders       (they can fill from bar t+1)
```

* **No look-ahead by construction**: decisions at the close of *t* can only fill at *t+1*; the expression
  language cannot reference the future; bars carry no adjustment that depends on later dividends.
* **Costs and constraints** come from the same account settings the simulator uses: commission model, slippage,
  cash or margin account, shorting, fractional shares, optional volume participation and strict limit fills.
* **Data hygiene**: a symbol can be traded only on dates where it has a bar; marks carry the last close forward;
  indicators warm up on bars loaded before the start date. The result lists data warnings (late listings, gaps,
  short histories) and a standing note that a hand-picked universe of today’s listings carries survivorship
  bias.
* **Mixed calendars** (exchange-traded and 24×7 instruments in one universe): on a weekend or exchange holiday only
  the 24×7 instruments have a bar. Orders of the others wait for their next session (a `day` order does not expire
  on such a bar), and a rebalance is postponed to the next bar on which every market is open: a holding is never
  sold because its market is closed. The buys of a rebalance wait together with a sale whose market is closed,
  because the sale pays for them: a rotation decided on a Friday takes place on Monday. A holding whose own bar is
  missing on a rebalance date (a halt) keeps its place until the next one, and the others share the rest of the
  equity. Holding periods count the symbol’s own bars.
* **Inside a bar** market orders fill first, at the open, then the stops, limits and bracket legs which the opening
  price has reached already; the other levels are reached afterwards, stops before limits. An exit decided at the close
  of *t* is therefore filled at the open of *t+1* even when that bar later touches the position’s take-profit.
* **Financing** (margin interest, borrow fees) is charged for the nights a position is held, from the bar on which
  it was marked to the next one.
* **Settings** are checked like those of an account: a run with rules no account could have is refused.
* **Benchmark**: buy-and-hold of the benchmark symbol on a total-return basis (dividends reinvested), indexed
  to the same starting capital.

### Result

| Part | Content |
|---|---|
| `metrics` | see §5 |
| `equity` | per bar: equity, cash, gross exposure, drawdown, benchmark equity |
| `trades` | round trips: symbol, side, entry/exit time and price, quantity, P&L, return, bars held, exit reason (`signal`, `stop_loss`, `take_profit`, `trailing_stop`, `time_stop`, `rebalance`, `end_of_test`) |
| `orders` / `fills` | the raw order log with rejections and their reasons |
| `per_symbol` | P&L contribution and trade statistics per symbol |
| `monthly_returns` | year × month table |
| `series` | closes and plotted indicator values (at most 1,000 points per line) and trade markers per symbol |
| `warnings` | data and robustness warnings (§6), and how many orders were refused or did not fill, with the reasons in words |

The report draws the trades of a symbol on the daily bars of the test period, however many requests they take. When the stored bars
begin later than the test, it draws the closes in `series` instead, and a fill on a day without a bar gets its own price: a
marker never stands on another day.

Limits: 50 symbols, 30 years of daily bars, wall-time budget per run; two concurrent quant jobs per user.
Backtests run in the worker process pool; bars are loaded by the API process and passed in as arrays. A run whose
worker process is killed fails and says so; when the server itself is killed, the workers of a search end with it. Ctrl-C in
the terminal of the server is left to the server: it stops its workers, and the next start repeats the interrupted runs.

## 5. Metrics

Computed from daily equity returns `r` with `A` periods per year (252 for exchange-traded instruments, 365 for
24×7 instruments, inferred from the bar calendar) and an annual risk-free rate `rf` (default 0):

| Metric | Definition |
|---|---|
| total return, CAGR | `E_T / E_0 − 1`; `(E_T / E_0)^(365.25 / days) − 1`; a run of less than a year carries a warning that this is a projection |
| volatility | `std(r) × √A` |
| Sharpe | `(mean(r) − rf/A) / std(r) × √A` |
| Sortino | excess mean over downside deviation `√mean(min(r − rf/A, 0)²)`, annualized |
| max drawdown, duration | on daily closes: deepest peak-to-trough decline of equity; longest time under water |
| Calmar | CAGR ÷ \|max drawdown\|, over the whole run and not the last 36 months |
| trade statistics | count, win rate, average win/loss, payoff ratio, profit factor, expectancy, average bars held, best/worst trade |
| exposure, turnover | mean gross exposure ÷ equity; traded notional (purchases plus sales) ÷ average equity per year |
| versus benchmark | beta, annualized alpha, correlation, tracking error, information ratio, excess return |
| statistical confidence | Probabilistic Sharpe Ratio (probability that the true Sharpe exceeds 0 given length, skew and kurtosis); Deflated Sharpe Ratio after an optimization (corrected for all tries of the strategy so far, see §6). It is reported with the optimization and measures the in-sample Sharpe of the winner. Every try counts as independent, which overstates the hurdle when neighbouring parameters behave alike |

**Risk-free rate.** Paper accounts use the latest 3-month Treasury bill rate the server knows (of the present of the world
in a replay; 0 while none is known) for the whole history: the performance page, the leaderboard and the portfolio tool of the AI show one
and the same Sharpe ratio for one account over the same sessions. A backtest, a search and a walk-forward analysis use the rate of their
configuration, 0 unless one is entered. Agent trials show no Sharpe ratio.

**Short histories.** Volatility, Sharpe, Sortino, Calmar, the comparison with the benchmark (beta, alpha, correlation,
tracking error, information ratio) and the two confidence figures are given from 20 daily returns on
(`MIN_RATIO_RETURNS` in `app.quant.metrics`); below that they are `null`. Over a handful of days they are large numbers
without meaning. Returns, drawdown and counts are always given. The rule sits in the functions that compute the
figures, so it is the same for backtests, optimization trials, the windows of a walk-forward analysis, paper accounts, the
leaderboard and AI tools. A search whose objective is such a ratio finds no valid trial on a shorter sample. Reports
and AI tools state the reason; the web client shows a dash with it. Win rate, payoff ratio and profit factor follow the
same rule with closed trades: they are given from 20 on (`MIN_RATIO_TRADES`), per symbol as well, so a search for the
best profit factor finds no valid trial below that, whatever its minimum number of trades is. The web client applies
both rules to reports from before them, too.

## 6. Optimization and robustness

* **Search**: grid over the declared parameter ranges, or random sampling when the grid exceeds the trial cap
  (default 200). Objective: Sharpe (default), Sortino, CAGR, Calmar, total return or profit factor, with a
  minimum-trades constraint. Trials run in parallel in the process pool.
* **In-sample / out-of-sample**: the last *x* % of the window (default 30%) is held out. Parameters are chosen
  on the in-sample part only; the report shows both parts side by side for the top candidates.
* **Walk-forward analysis** (`walk_forward`: `train_bars`, `test_bars`, `anchored`) repeats the search in every
  window instead of once; see below. `oos_fraction` has no effect then.
* **Diagnostics and warnings**: fewer than 30 trades; out-of-sample Sharpe below half the in-sample value;
  best parameters on the edge of the search range; a sharp peak in the parameter surface (neighbours much
  worse than the optimum); Deflated Sharpe below 0.95; more than three optimized parameters on short data.
  A two-parameter heat map shows the objective surface.

### Counting the tries

Whoever tries often enough finds a rule that did well by chance. Every report therefore says how often the strategy
has been tried and what the best of that many worthless tries would show.

* **What is a try**: a stored backtest of any version of the strategy that ran to a result, and every parameter set of
  its searches that could be run, in a walk-forward analysis once per window. Runs that failed or were canceled do not count.
  A run that a crash of the server interrupts is repeated once from the beginning and counts once.
* **The count** is `strategies.tries`. It rises in the transaction that stores a report and never falls, so deleting a
  report does not lower it. A report keeps the number before it (`earlier_tries`) and its own; what it says does not
  change later. A fork begins at zero and names its origin. A report on a specification that belongs to no
  saved strategy has no earlier tries (`null`). Backtests that a model runs through its tool are not stored and cannot be counted.
* **The yardstick** is the Sharpe ratio expected from the best of N independent tries with a true ratio of zero:
  `√V × ((1 − γ) Φ⁻¹(1 − 1/N) + γ Φ⁻¹(1 − 1/(N e)))` with γ = 0.5772, times `√A`. N is the count up to and including the
  report. The formula was checked against the paper in `docs/research/03-simulator-backtest-engineering.md` §5.2.
* **V, the variance of the Sharpe ratio across tries**, is measured among the parameter sets of a search. A single backtest,
  a walk-forward account, a search with fewer than two usable sets and one whose sets all have the same ratio have nothing to
  measure; there V is the sampling variance of the ratio of a worthless strategy, `1 / (days − 1)`. The report names the
  source (`spread`: `search` or `sampling`). Sets that are nearly alike keep their small V, as in the published formula, so
  the yardstick of such a search is a lenient one, also for the tries before it; the page says how far apart they are assumed.
* **Assumption**: independent tries. Similar ones count for less, so the yardstick is stricter than it would have to be.
* **Deflated Sharpe Ratio** of a search: the threshold uses the same N, earlier tries included. With a single try there is nothing
  to correct and it is `null`. For the out-of-sample account of a walk-forward analysis only the yardstick is
  shown. That account was not chosen among its own windows, which makes the comparison a strict one, and the page says so.

### Walk-forward analysis

The question it answers: would searching the parameters again and again, each time on the past only, have paid off?

* **Windows** are counted in sessions of the run, that is dates on which at least one traded symbol has a bar. The
  first test part starts after `train_bars` sessions, and every test part starts where the one before ends. The
  training part of a window is the `train_bars` sessions before its test part (*rolling*) or everything from the
  start of the period (*anchored*). An incomplete last test part is used when it has at least half of `test_bars`;
  otherwise its sessions are left out and the result says so.
* **Search**: every window evaluates the same parameter sets (the grid, or the sample drawn with `seed`) with the
  same objective and `min_trades`, as independent backtests of its training part. Each starts with the initial capital
  and no positions.
* **No look-ahead**: indicators warm up on all bars before a part, also those of earlier windows. Bars after the end
  of a training part are removed before its trials run. Changing any bar after a window changes neither that window
  nor an earlier one (property test).
* **The out-of-sample account** is one continuous backtest over all test parts, not a chain of separate ones. It
  starts in cash at the close before the first test part. New parameters decide for the first time at the close of the
  last training session, so that their first orders fill on the first bar of the test part. **At a border** positions
  and working orders are carried over and the new rules take charge of them, as when a bot is moved to a new strategy
  version; nothing is sold only because a window ends. Different parameters restart the strategy’s own memory
  (drawdown stop, rebalance schedule); if the choice stays the same, nothing happens at the border.
  The figures of a window are measured from the close before its first test session, so the window returns multiply to
  the return of the whole curve. A trade counts in the window in which it is closed.
* **A window without a valid trial** (no parameter set with a defined objective and enough trades) keeps the
  parameters of the window before; until a first choice exists the account stays in cash.
* **Walk-forward efficiency** = CAGR of the out-of-sample account ÷ yearly growth in training. The latter chains the
  training returns of the winners: `(∏(1 + r_k))^(1 / Σ years_k) − 1`. It is undefined when the winners did not
  gain in training. It and the yearly return of the out-of-sample account are given from 20 unseen sessions on
  (`MIN_RATIO_RETURNS`); below that a warning states the reason.
* **Stability** of a parameter = 1 − mean distance between consecutive choices, in steps of its range ÷ the
  number of steps of the range: 1 means the same value every time, 0 a jump across the whole range every time. The
  figure of the analysis is the mean over its parameters.
* **Warnings**: fewer than five windows; fewer than 30 closed trades; windows without a valid trial; winners that lost
  money in training; efficiency below one half; a parameter that jumps from one end of its range to the other, or lies
  on an end in most windows; a shortened last window or unused sessions.
* **Result**: the key figures (`summary.walk_forward`), and per window the dates, parameters, in-sample and
  out-of-sample objective and statistics; the path of each parameter; metrics and daily curve with the benchmark.
  `best_params`, `trials` and the objective surface are those of the last window. No Deflated Sharpe Ratio is given:
  the out-of-sample account is not the best of its own tries.
* **Limits**: windows × parameter sets may not exceed `SQ_WALK_FORWARD_MAX_RUNS` (default 5,000). The number is
  computed from the trading calendar before the job starts (`422 walk_forward_too_large`, `walk_forward_too_short`).
  Instruments listed later than the start have fewer sessions, never more. All windows share one worker pool and the
  time budget of the run; progress names the window, and a cancellation ends the worker processes. Ten years of one symbol
  with 100 parameter sets and 8 rolling windows (three years of training) took 11 seconds with two workers and
  about 260 MB for all processes together; anchored windows took 18 seconds. The stored report was 67 kB.

The optimizer never writes back to the strategy automatically: the user applies a parameter set, which creates a new strategy
version. By default it has the rules that were searched (`strategy_version` of the report); with `base: "current"` it has those of the
strategy's current version, which must still declare the parameters. The page asks when the two differ and lists the differences.

## 7. Bots (deployments)

A deployment binds one strategy version, a symbol list and parameter values to one paper account.

* **Replay worlds**: the bot runs inside every world step, right after the new bar is processed.
* **Live world**: the bot decides on the bars of the backtester's master calendar (§4), one run per bar:

  | Symbols | Decision bars | Evaluated |
  |---|---|---|
  | only exchange-traded | every session | after the close of the exchange |
  | a 24×7 instrument is traded | every UTC day, weekends and holidays included | after 00:00 UTC |
  | exchange-traded, with a 24×7 instrument as reference | every session | after 00:00 UTC of the following day, when the reference's bar is complete |

  The run waits for the final daily bar of every symbol the strategy trades or refers to (at real prices it comes twenty minutes
  after the close at the earliest, see `02-market-data.md`, *Closing prices*; retrying for up to six hours, also
  after a restart; a symbol without a bar for more than a week has stopped trading and is not
  waited for, unless its sources do not answer or have a later price, for which they are asked). It waits in the same way while the bars of a traded
  symbol carry a split that the account does not carry yet: between midnight of the ex-date and the first trading on the
  new basis (`03-simulator.md` §6), or while the split cannot be booked. A run started by hand in that time is recorded as
  skipped and leaves the bar to the scheduled run. A split that the action history lists and that the live cycle has not
  been told of is handed to it at that moment. A holding without any bar is not sold by a rebalance; its value counts
  as invested and the other symbols share the rest. The bots
  of all users are evaluated independently, so a slow one does not cost the others their bar. After a longer
  downtime only the latest completed bar is evaluated: older decisions could not be executed any more. That bar is always
  evaluated or recorded as skipped, however long the server was off, unless a later one has been completed.
  A bar that was complete before the bot was started (`deployments.active_since`) is not decided on; a
  change of the symbols or rules that moves an active bot to other hours of the table counts as a start.
* **Valuation.** The live bot counts equity as the backtest does: positions at the closes of the decision bar, whatever
  the quotes are when it runs, and without the dividends of the next session, which the close of a session books in
  advance (`03-simulator.md`) and which are still part of that close. This includes holdings that the strategy does not
  read (bought by hand, or left from other symbols of the bot). No run waits for them: while the bar of such a holding is
  late, or carries a split that the account does not carry yet, its latest price counts instead.
* **History.** A live or replay bot loads the bars that its indicators need and, if there are more of them, those that
  `max_holding_bars` and `every_n_bars` count since the position was opened or since the last rebalance. Of a symbol
  that trades rarely or has stopped they lie further back: a rule that refers to it goes on with its last value, as in a
  backtest.
* **State.** What a strategy remembers from bar to bar (the bar of its last rebalance, its highest equity) belongs
  to the money it was reached with: resetting the account clears it, and a deposit or withdrawal scales the
  highest equity in proportion, so that a drawdown stop reacts to losses only.
* **Difference in execution.** The decisions are those of the backtest; execution differs in one point. In a backtest the buys of a rebalance wait together
  with a sale whose market is closed (§4). Live, a purchase of a 24×7 instrument that the account can already afford is
  made at once.
* Orders are idempotent per bot, bar and symbol: a run that is repeated after an interruption places exactly the
  orders that are still missing. Pausing, stopping or deleting a bot waits for a run in progress.
* Each run stores what was evaluated (`deployment_runs`: bar time, signal values that fired, intents, resulting
  order ids, rejections with their code and the reason in words), so every bot order can be traced to the rule that produced it.
* The list of a user's bots begins with the active ones and ends with the stopped ones, page by page.
* Orders go through normal validation with `source = bot`. A bot never bypasses buying-power or margin rules.
* The buys of one decision may count on the expected proceeds of its sells, valued at the decision bar’s close,
  exactly as in the backtester: a fully invested cash account rotates at one open, sells first, and the funds
  check at fill time (`03-simulator.md` §4.3) still applies. In the live world quotes arrive symbol by symbol, so a
  buy could come up before the sale that pays for it: there the buy is refused and the rebalance is repeated on
  the next bar, when the sales have filled.
* A deployment that fails three consecutive runs is set to `error` and the owner is notified.

## 8. Templates

Shipped strategy templates double as documentation and as few-shot examples for the strategy builder:
SMA crossover, RSI mean reversion, Bollinger band reversion, Donchian breakout with ATR stop, MACD trend,
dual momentum rotation with a bond fallback, 60/40 fixed-weight rebalance, low-volatility rotation.
