# Strategies, backtests and bots

A SlothQuant strategy is **data, not code**: a JSON document with rules written in a small expression language. The
same document runs in a backtest, in an optimization and as a bot, and none of them can execute anything else. Create one
under **Strategies** in the web client from a template, in the editor, or by describing it to the AI builder.

- [A first strategy](#a-first-strategy) · [A rotation strategy](#a-rotation-strategy) · [Every field](#every-field)
- [Expression language](#expression-language) · [Function catalogue](#function-catalogue)
- [Backtests](#backtests) · [Metrics](#metrics) · [Optimization](#optimization-and-overfitting) · [Bots](#bots) · [Screener](#screener)

## A first strategy

`signals` mode opens and closes positions when conditions become true. This one buys strength in an uptrend and protects each position with a stop:

```json
{
  "schema_version": 1,
  "name": "Trend with a volatility stop",
  "description": "Buys when the fast average crosses above the slow one while the long-term trend is up.",
  "mode": "signals",
  "timeframe": "1d",
  "universe": ["SYN-ALFA", "SYN-BYTE", "SYN-CHIP", "SYN-BANK", "SYN-FOOD"],
  "params": {
    "fast": {"value": 20, "type": "int", "min": 5, "max": 50, "step": 5},
    "slow": {"value": 60, "type": "int", "min": 30, "max": 120, "step": 10}
  },
  "indicators": {
    "fast_ma": "sma(close, fast)",
    "slow_ma": "sma(close, slow)",
    "trend": "sma(close, 200)"
  },
  "signals": {
    "long_entry": "crossover(fast_ma, slow_ma) and close > trend",
    "long_exit": "crossunder(fast_ma, slow_ma)",
    "rank_by": "roc(close, 60)"
  },
  "sizing": {"method": "risk_based", "risk_pct": 0.01, "max_positions": 4, "max_position_pct": 0.3},
  "risk": {"atr_stop_multiple": 3, "atr_period": 20, "max_holding_bars": 250},
  "plots": ["fast_ma", "slow_ma"]
}
```

At the close of every session, for each symbol:

1. an open position is closed when its exit rule is true or `max_holding_bars` is reached;
2. a symbol without a position becomes a candidate when its entry rule is true and its exit rule is not;
3. candidates are taken in the order of `rank_by` (highest first) until `max_positions` positions are open;
4. each entry becomes a market order sized by `sizing`, with the stop and target of `risk` attached.

**Orders decided at one close fill at the next open**, in a backtest and in a bot alike. A second entry signal for a
symbol that already has a position is ignored; positions are not pyramided.

## A rotation strategy

`rebalance` mode moves the portfolio to target weights on a schedule. It is long-only.

```json
{
  "schema_version": 1,
  "name": "Monthly momentum rotation",
  "description": "Holds the three strongest rising instruments; what is left over goes to a low-volatility fund.",
  "mode": "rebalance",
  "timeframe": "1d",
  "universe": ["SYN-ALFA", "SYN-BYTE", "SYN-CHIP", "SYN-BANK", "SYN-FOOD", "SYN-OILX"],
  "params": {"lookback": {"value": 126, "type": "int", "min": 63, "max": 252, "step": 21}},
  "indicators": {"momentum": "roc(close, lookback)"},
  "rebalance": {
    "schedule": "monthly",
    "filter": "momentum > 0",
    "rank_by": "momentum",
    "top_n": 3,
    "weighting": "inverse_volatility",
    "vol_window": 60,
    "max_weight": 0.5,
    "cash_buffer": 0.02,
    "drift_threshold": 0.01,
    "fallback_symbol": "SYN-LOWV"
  }
}
```

At the close of the first bar of each new period: keep the symbols whose `filter` is true, take the best `top_n` by
`rank_by`, weight them, cap each at `max_weight`, leave `cash_buffer` in cash, give what is left over to
`fallback_symbol`, and trade the differences at the next open, sells first. While every weight is closer to its target
than `drift_threshold`, nothing is traded at all; as soon as one is not, or a holding has lost its place, all weights
are brought back to their targets. Differences below 0.05% of the equity are always left alone.

## Every field

| Field | Meaning |
|---|---|
| `universe` | 1 to 50 symbols. Class shares are written with a dot (`BRK.B`), crypto as `BTC-USD` |
| `params` | up to 20 named numbers: `value`, `type` (`int` or `float`), optional `min`, `max`, `step`, `description`. A range makes a parameter searchable by the optimizer |
| `indicators` | up to 40 named expressions; later ones and the rules can use the names. `{"expr": "close", "symbol": "SYN-MKTX"}` evaluates on another instrument, for example for a market filter |
| `signals` | `long_entry`, `long_exit`, `short_entry`, `short_exit` (conditions) and `rank_by` (a number). Short rules need a margin account with shorting enabled |
| `sizing.method` | `percent_equity` (`value` = fraction of equity per position), `fixed_notional` (`value` = money), `fixed_qty` (`value` = units), `risk_based` (`risk_pct` of equity ÷ distance to the stop; needs a stop) |
| `sizing.max_positions`, `max_position_pct` | number of positions at a time; cap of one position as a fraction of equity |
| `risk.stop_loss_pct`, `take_profit_pct` | exits at a distance from the actual entry price; 0.05 = 5%. A target may be as far as 10 (1,000%), with short rules below 1 |
| `risk.atr_stop_multiple`, `atr_period` | a stop at a multiple of the average true range instead of a percentage |
| `risk.trailing_stop_pct` | a stop that follows the price; it replaces a fixed stop |
| `risk.max_holding_bars` | closes a position after this many bars |
| `risk.max_drawdown_stop_pct` | closes everything and halts the strategy when its equity falls this far below its peak |
| `rebalance.schedule` | `daily`, `weekly`, `monthly`, `quarterly` or `every_n_bars` (with `every_n_bars`) |
| `rebalance.weighting` | `equal`, `inverse_volatility` (over `vol_window` bars), `score` (proportional to positive `rank_by` values) or `fixed` (with a `weights` map such as `{"SPY": 0.6, "TLT": 0.4}`) |
| `rebalance.rank_order` | `desc` (default) or `asc` |
| `plots` | up to 12 indicator names to draw on the chart |

The timeframe is `1d`; strategies run on daily bars only. The editor validates while you type: unknown fields, unknown
names, wrong types and impossible windows are reported with the place of the error. **Every save creates a new
version**; backtests and bots refer to the version they were started with, so an edit never changes a running bot. A
new name in the form renames the strategy with the save. A strategy you make public appears in the gallery, where
others can read and fork it. When a newer version is saved elsewhere while the editor is open (another tab, the
copilot, the optimizer), the editor says so: load that version, or go on with yours, which is then saved as the next
one. When the strategy was deleted there, unsaved edits stay in the editor, and saving them creates a new strategy.
Whatever you load into the editor, a version or an AI draft, sets your unsaved edits aside, and you can take them
back.

## Expression language

- An expression uses Python expression syntax and is evaluated once per bar.
- Literals: numbers (20, 0.5, 1e-3), True, False.
- Names: price fields, strategy parameters and previously defined indicators.
- Operators: `+ - * / % **`, comparisons `< <= > >= == !=` (chains such as `30 < x < 70` are allowed), `and` / `or` / `not`.
- Arithmetic needs numbers or series; `and` / `or` / `not` need conditions. Convert a condition with `if(cond, 1, 0)`.
- Functions take positional arguments only. Window and period arguments must be whole numbers known before evaluation (literals, parameters or arithmetic over them), between their minimum and 5000.
- There are no strings, attributes, subscripts, lambdas, comprehensions or assignments. Use `lag(x, n)` to refer to earlier bars; later bars cannot be referenced.
- A series is undefined (NaN) during its warm-up; comparisons with an undefined value are false and a division by zero is undefined.

| Price field | Meaning |
|---|---|
| `open` | Opening price of the bar. |
| `high` | Highest price of the bar. |
| `low` | Lowest price of the bar. |
| `close` | Closing price of the bar. |
| `volume` | Traded volume of the bar. |
| `hl2` | (high + low) / 2. |
| `hlc3` | Typical price: (high + low + close) / 3. |
| `ohlc4` | (open + high + low + close) / 4. |

No function can look at a later bar, so an expression cannot use the future by accident. To compare with an earlier
value use `lag`: a breakout is `close > lag(donchian_high(55), 1)`, because `donchian_high(55)` includes today. An
expression has at most 500 characters.

## Function catalogue

Generated from the catalogue the server itself evaluates with; `GET /api/v1/quant/reference` returns the same list for
your version, and the editor completes the names.

<!-- begin: generated by backend/scripts/strategy_reference.py, do not edit by hand -->

**Averages**

| Function | Returns | Undefined for the first | Meaning |
|---|---|---|---|
| `sma(x, n)` | series | `n - 1` bars | Simple moving average of the last n values. |
| `ema(x, n)` | series | `n - 1` bars | Exponential moving average with smoothing 2 / (n + 1), seeded with the simple average of the first n values. |
| `wma(x, n)` | series | `n - 1` bars | Linearly weighted moving average: the newest value has weight n, the oldest weight 1. |
| `rma(x, n)` | series | `n - 1` bars | Wilder's moving average (smoothing 1 / n), seeded with the simple average of the first n values. |
| `vwma(x, n)` | series | `n - 1` bars | Volume-weighted moving average: sum(x * volume) / sum(volume) over the last n bars. |

**Momentum**

| Function | Returns | Undefined for the first | Meaning |
|---|---|---|---|
| `roc(x, n)` | series | `n` bars | Rate of change in percent: 100 * (x / x[n bars ago] - 1). |
| `mom(x, n)` | series | `n` bars | Momentum: x - x[n bars ago]. |
| `rsi(x, n)` | series | `n` bars | Relative strength index (0 to 100) with Wilder smoothing; undefined while x has never moved. |
| `macd(x, fast, slow)` | series | `max(fast, slow) - 1` bars | MACD line: ema(x, fast) - ema(x, slow). |
| `macd_signal(x, fast, slow, signal)` | series | `max(fast, slow) + signal - 2` bars | MACD signal line: ema(macd(x, fast, slow), signal). |
| `macd_hist(x, fast, slow, signal)` | series | `max(fast, slow) + signal - 2` bars | MACD histogram: the MACD line minus its signal line. |
| `stoch_k(n, smooth)` | series | `n + smooth - 2` bars | Stochastic %K (0 to 100): the position of the close in the n-bar high-low range, smoothed by an SMA. |
| `stoch_d(n, smooth, d)` | series | `n + smooth + d - 3` bars | Stochastic %D: sma(stoch_k(n, smooth), d). |
| `cci(n)` | series | `n - 1` bars | Commodity channel index of the typical price: (hlc3 - sma) / (0.015 * mean absolute deviation). |
| `willr(n)` | series | `n - 1` bars | Williams %R (-100 to 0): the distance of the close from the n-bar high, relative to the range. |
| `mfi(n)` | series | `n` bars | Money flow index (0 to 100): the share of volume-weighted typical-price gains over n bars. |

**Volatility & bands**

| Function | Returns | Undefined for the first | Meaning |
|---|---|---|---|
| `atr(n)` | series | `n - 1` bars | Average true range: Wilder's moving average of true_range(). |
| `natr(n)` | series | `n - 1` bars | Normalized ATR in percent of the close: 100 * atr(n) / close. |
| `true_range()` | series | — | True range: max(high - low, \|high - previous close\|, \|low - previous close\|); high - low on the first bar. |
| `stdev(x, n)` | series | `n - 1` bars | Population standard deviation of the last n values. |
| `bb_upper(x, n, k)` | series | `n - 1` bars | Upper Bollinger band: sma(x, n) + k * stdev(x, n). |
| `bb_lower(x, n, k)` | series | `n - 1` bars | Lower Bollinger band: sma(x, n) - k * stdev(x, n). |
| `bb_pctb(x, n, k)` | series | `n - 1` bars | Bollinger %B: (x - lower band) / (upper band - lower band); 0 at the lower band, 1 at the upper. |
| `bb_width(x, n, k)` | series | `n - 1` bars | Bollinger band width relative to the middle band: (upper - lower) / sma(x, n). |
| `keltner_upper(n, k)` | series | `n - 1` bars | Upper Keltner channel: ema(close, n) + k * atr(n). |
| `keltner_lower(n, k)` | series | `n - 1` bars | Lower Keltner channel: ema(close, n) - k * atr(n). |
| `donchian_high(n)` | series | `n - 1` bars | Highest high of the last n bars including the current one; compare the close with lag(donchian_high(n), 1) to detect a breakout. |
| `donchian_low(n)` | series | `n - 1` bars | Lowest low of the last n bars including the current one. |

**Trend**

| Function | Returns | Undefined for the first | Meaning |
|---|---|---|---|
| `adx(n)` | series | `2 * n - 1` bars | Average directional index (0 to 100, Wilder): trend strength regardless of direction. |
| `plus_di(n)` | series | `n` bars | Positive directional indicator +DI (0 to 100, Wilder). |
| `minus_di(n)` | series | `n` bars | Negative directional indicator -DI (0 to 100, Wilder). |
| `linreg_slope(x, n)` | series | `n - 1` bars | Slope per bar of the least-squares line through the last n values. |
| `supertrend_dir(n, k)` | series | `n - 1` bars | Supertrend direction: 1 in an uptrend, -1 in a downtrend (bands at hl2 +/- k * atr(n)); starts at 1. |

**Volume**

| Function | Returns | Undefined for the first | Meaning |
|---|---|---|---|
| `obv()` | series | — | On-balance volume: the running total of volume, added on up closes and subtracted on down closes, starting at 0. |
| `volume_ratio(n)` | series | `n - 1` bars | Volume relative to its n-bar average: volume / sma(volume, n). |

**Rolling statistics**

| Function | Returns | Undefined for the first | Meaning |
|---|---|---|---|
| `highest(x, n)` | series | `n - 1` bars | Highest of the last n values including the current one. |
| `lowest(x, n)` | series | `n - 1` bars | Lowest of the last n values including the current one. |
| `rolling_sum(x, n)` | series | `n - 1` bars | Sum of the last n values. |
| `zscore(x, n)` | series | `n - 1` bars | Standard score of x within its last n values: (x - sma(x, n)) / stdev(x, n). |
| `pct_rank(x, n)` | series | `n - 1` bars | Percentile rank (0 to 100) of x among the n - 1 values before it in the window: 100 at a new high, 0 at a new low; ties count half. |
| `corr(x, y, n)` | series | `n - 1` bars | Pearson correlation (-1 to 1) of x and y over the last n bars. |
| `returns(x, n)` | series | `n` bars | Simple return over n bars as a fraction: x / x[n bars ago] - 1. |
| `volatility(x, n)` | series | `n` bars | Annualized volatility: the sample standard deviation of the last n one-bar returns of x, times sqrt(252). |

**Shifts & events**

| Function | Returns | Undefined for the first | Meaning |
|---|---|---|---|
| `lag(x, n)` | same as its arguments | `n` bars | The value n bars ago; a lagged condition is false during the first n bars. |
| `change(x, n)` | series | `n` bars | Difference to the value n bars ago: x - x[n bars ago]. |
| `crossover(a, b)` | condition | 1 bar | True on the bar where a rises above b: a > b now and a <= b on the previous bar. |
| `crossunder(a, b)` | condition | 1 bar | True on the bar where a falls below b: a < b now and a >= b on the previous bar. |
| `rising(x, n)` | condition | `n` bars | True when x has increased on each of the last n bars. |
| `falling(x, n)` | condition | `n` bars | True when x has decreased on each of the last n bars. |
| `bars_since(cond)` | series | — | Bars since cond was last true (0 on the bar itself); undefined before its first occurrence. |
| `any_in(cond, n)` | condition | `n - 1` bars | True when cond was true on at least one of the last n bars including the current one. |
| `all_in(cond, n)` | condition | `n - 1` bars | True when cond was true on every one of the last n bars including the current one. |

**Math**

| Function | Returns | Undefined for the first | Meaning |
|---|---|---|---|
| `abs(x)` | number or series | — | Absolute value. |
| `sqrt(x)` | number or series | — | Square root; undefined for negative values. |
| `log(x)` | number or series | — | Natural logarithm; undefined for values <= 0. |
| `exp(x)` | number or series | — | e raised to the power x. |
| `min(a, b)` | number or series | — | The smaller of a and b, bar by bar. |
| `max(a, b)` | number or series | — | The larger of a and b, bar by bar. |
| `clip(x, lo, hi)` | number or series | — | x limited to the range lo to hi: min(max(x, lo), hi). |
| `if(cond, a, b)` | same as its arguments | — | a where cond is true, otherwise b; a and b are both numeric or both conditions. |
| `nz(x, default)` | number or series | — | x with undefined (NaN) values replaced by default. `default` may be left out (default 0). |

**Calendar**

| Function | Returns | Undefined for the first | Meaning |
|---|---|---|---|
| `day_of_week()` | series | — | Day of the week of the bar: 0 = Monday … 6 = Sunday. |
| `day_of_month()` | series | — | Day of the month of the bar: 1 to 31. |
| `month()` | series | — | Month of the bar: 1 = January … 12 = December. |

<!-- end: generated by backend/scripts/strategy_reference.py -->

The averages start like those of StockCharts and TA-Lib, so the values agree with charts once enough history is loaded. Known
differences: TradingView writes the Supertrend direction with the opposite sign, and other programs start it in a downtrend; the first bars can
therefore differ. TA-Lib gives an RSI of 50 where this one is undefined because the price has never moved.

## Backtests

Choose a period of up to 30 years, a starting capital, the account kind and the costs, and run. The simulation uses the
same matching engine as paper trading ([simulator guide](simulator.md)): the same order rules, commissions, slippage, margin
and dividends. Daily prices have no bid and ask: what a spread would cost belongs into the slippage. Bars before the start date are loaded to warm the indicators up. A strategy that sells short needs the
account kind *Margin* with short selling allowed. The form points it out; without it the short entries are refused, and the report says so.

A run is reproducible: the same version, configuration and data give the same result. The report shows the equity
curve against a benchmark (buy and hold with reinvested dividends), drawdowns, monthly returns, every trade with its
exit reason, results per symbol and warnings. The API also returns every order and fill behind it
(`GET /backtests/{id}/artifacts?parts=orders,fills`).

**Read the warnings.** The most important ones cannot be removed by better code:

- *Survivorship bias.* A list of instruments you know today leaves out the ones that failed.
- *Few trades.* A handful of trades says nothing about the next one.
- *Daily bars.* When a stop and a target lie inside the same bar, the order of events is unknown and the stop is
  assumed to have been hit first. Only a bar that opens beyond the target sells there: the open is known to come first.

### Metrics

![Report of a backtest with return, risk and trade statistics](../images/backtest.png)

`E` is equity per bar, `r` the simple return per bar, `A` the bars per year (252 for exchange-traded instruments, 365
for round-the-clock ones), `rf` the annual risk-free rate of the run (default 0). `std` is the sample standard deviation. A value
that is undefined, such as a Sharpe ratio without any variation, is shown as missing and not as zero.
Volatility and all ratios of daily returns (Sharpe, Sortino, Calmar, the comparison with the benchmark, the
probabilistic Sharpe ratio) appear from 20 daily returns on: over fewer days they are chance, however impressive the number. For the same reason win
rate, payoff ratio and profit factor appear from 20 closed trades on.

| Metric | Formula |
|---|---|
| Total return | `E_last / E_first − 1` |
| CAGR | `(E_last / E_first)^(365.25 / calendar days) − 1`; for less than a year a projection, and the report warns |
| Volatility | `std(r) · √A` |
| Sharpe ratio | `(mean(r) − rf/A) / std(r) · √A` |
| Sortino ratio | `(mean(r) − rf/A) / √mean(min(r − rf/A, 0)²) · √A` |
| Maximum drawdown | on daily closes: lowest value of `E / running maximum of E − 1`; its duration is the longest time between two equity highs, in calendar days |
| Calmar ratio | `CAGR / abs(maximum drawdown)`, both over the whole test (published ratios use the last 36 months) |
| Win rate | closed trades with a profit ÷ closed trades |
| Payoff ratio | average win ÷ absolute average loss |
| Profit factor | sum of profits ÷ absolute sum of losses |
| Expectancy | average profit or loss per closed trade, after costs |
| Exposure | average of gross position value ÷ equity |
| Turnover | traded notional ÷ average equity ÷ years. Purchases and sales both count; funds publish the smaller of the two, about half of it |
| Beta | `cov(r, b) / var(b)` with the benchmark return `b` |
| Alpha | `(mean(r) − rf/A − beta · (mean(b) − rf/A)) · A` |
| Tracking error, information ratio | `std(r − b) · √A`; `mean(r − b) / std(r − b) · √A` |
| Probabilistic Sharpe ratio | probability that the true Sharpe ratio is above zero: `Φ(SR · √(n−1) / √(1 − g3·SR + (g4−1)/4 · SR²))`, with the per-bar Sharpe ratio `SR`, `n` returns, skewness `g3` and kurtosis `g4` |

The annual figures multiply daily figures by `A` or `√A`. That is the usual convention and exact only when the returns of different days
are independent; smooth or trending returns make the Sharpe ratio look better than it is.

## Optimization and overfitting

An optimization tries the parameter combinations of your ranges: all of them (`grid`), or a random sample when you ask
for one or the grid exceeds the trial limit (200 by default, at most 1,000). It maximizes the Sharpe ratio by default;
Sortino, CAGR, Calmar, total return and profit factor are available. Combinations with fewer than 10 trades (adjustable)
do not qualify; for the profit factor it takes 20, because it is not given for fewer.

The best of many tries looks good **even when no rule has any merit**. The report is built around that problem:

- The last 30% of the period is **held out**. Parameters are chosen on the first part only, and the ten best are then
  measured on the part they have never seen. Look at that column first.
- The **Deflated Sharpe ratio** asks how likely the winner's Sharpe ratio is to be better than the best that luck alone
  would produce in as many tries. Below 0.95 the report says so. Every combination counts as a separate try although
  neighbours behave alike, which makes the test stricter. Earlier tries of the same strategy count too (see
  [Skill or luck](#skill-or-luck)).
- It warns when the out-of-sample Sharpe ratio is less than half the in-sample one, when the best value lies at the edge of its range,
  when neighboring values do much worse (a sharp peak), when there are fewer than 30 trades, and when many parameters
  were fitted to little data.

Each time you look at the held-out result and change something, it becomes a little less out-of-sample. Decide what
you test before you test it, prefer few parameters and broad plateaus, and let a bot run in a world the strategy has not
seen. Applying a parameter set creates a new version of the strategy; nothing is changed automatically. If you have changed the
strategy since the search, you choose whether the values go into its present rules or into the rules that were searched. The latter
leaves out what you have changed since, and the dialog lists it.

### Skill or luck

Every report of a backtest or an optimization has a card *Skill or luck?*. It says how often this strategy has been tried so far, and
which Sharpe ratio the best of that many **worthless** strategies would show by luck over the same number of days. If yours is not
higher, the result is no evidence of skill. If it is higher, it can still be luck, only less likely.

- **Counted** are the stored backtests of all versions of the strategy and every parameter set of its optimizations, in a
  walk-forward analysis once per window. Runs that failed or were canceled do not count.
- **Deleting a report does not lower the number.** You have seen the result, and that is what counts.
- **A fork begins at zero** and says from which strategy it was taken. The tries of the original are not added, so keep them in mind.
- **Not counted**: backtests that a model runs through its tool, for example when you ask the copilot. They are not stored and cannot be
  counted. The same holds for tries of a similar idea under another name, and for tests in other programs.
- The yardstick assumes independent tries. Similar ones, such as neighboring values of a parameter, count for less, so it is on the strict side.
- It also needs to know how far worthless tries lie apart. An optimization measures that among its parameter sets. A single backtest
  cannot, nor can an optimization whose combinations all give the same result; there the spread is used that chance alone gives a worthless strategy over that many days.

Reports from before this count was introduced were counted afterwards, as far as they still existed.

### Walk-forward analysis

One held-out period is one test, and one test can be luck. A walk-forward analysis repeats it. It searches the best
parameters on a **training part**, trades the sessions that follow (the **test part**) with them, moves on and searches
again, up to the end of the period. The test parts are joined to one account that never used a parameter chosen with
knowledge of its own future. That is how you would have traded had you optimized again every few months.

Choose **Walk-forward analysis** under *Check on unseen data* in the optimization form:

- **Training part**: how many sessions each search may see. 252 is a year of stock trading. It must be long enough for
  the minimum number of trades.
- **Test part**: how long the chosen parameters trade before the next search. A quarter to a third of the training part
  is common.
- **Rolling** training always uses the most recent sessions; **anchored** training always starts at the beginning of the
  period and grows.

The form shows the number of windows and backtests while you type. Aim for five windows or more.

![Report of a walk-forward analysis](../images/walk-forward.png)

Read the report in this order:

1. **Unseen data only**: the joined account against the benchmark. This is the result that counts.
2. **Walk-forward efficiency**: the yearly return on unseen data divided by the yearly return in training. Some loss is
   normal, because the training figures belong to the best of many tries. Above 50% much of it carried over; below, the
   search was probably fitting noise. A negative value means the account lost money on unseen data.
   Neither figure is given for fewer than 20 unseen sessions.
3. **Windows**: whether the return comes from many windows or from a single lucky one. *Kept* marks a window in which
   no combination made enough trades, so the parameters before it stayed; *In cash* means that none had been found yet.
4. **Path of each parameter**: a steady line suggests that the best value belongs to the strategy, a line that jumps
   from one end of the range to the other that it follows chance.

Open positions are carried from one test part to the next; the new parameters decide when to close them. The analysis
judges the *method* of searching again, not one combination. The button at the end applies the parameters of the last
window; to continue in the same way, search again after each test part. An analysis that you repeat with other settings until it
looks good has the same problem as any other search.

## Bots

A bot runs one strategy version on one paper account.

- In a **replay world** it decides after every bar as the world advances; in a world with the New York calendar that
  means once per session, also for crypto. In the **live world** it decides on the same daily bars as a backtest: a bot on stocks and funds once per session, after the close; a bot that trades crypto once per
  day, weekends and holidays included, after the day has ended at 00:00 UTC. A bot on stocks whose rules refer to a crypto symbol
  decides once per session as well, but only after 00:00 UTC. It waits until the final daily bar of every symbol has
  arrived, at real prices twenty minutes after the close at the earliest, and retries every five minutes for up to six hours. In the night before a stock split takes effect it also waits until
  your account holds the new number of shares.
- If a symbol has a price but no history, the bot skips the bar and says so in its runs, not in a notification. If that
  stays so, take the symbol out.
- After the server was off, a bot decides on the latest completed bar only; the decisions it missed are not made up.
- A bot that you start decides for the first time on the next bar to be completed. To have it decide at once on the
  last one, use *Run now*.
- It counts the value of the account at the closing prices of the bar, like a backtest. Deposits and withdrawals do not
  count as gains or losses, and a reset of the account also resets what the strategy remembers.
- An account has at most one automation at a time, a bot or an agent. Pausing or stopping the bot frees the account; it
  does not close positions, and you can start the bot again.
- Every run is recorded with the rules that fired, the orders and any refusal. Bot orders pass the same checks as yours.
- After three failed runs in a row the bot stops with the status `error` and you get a notification.

A bot started later than a backtest, or on an account with other money and other positions, will not repeat the backtest's numbers.

## Screener

**Markets → Screener** evaluates the same expressions on the last completed daily bar of up to 200 symbols: a condition to
filter, a number to rank by, and up to six columns. Try the filter `close > sma(close, 200) and rsi(close, 14) < 50`, ranked by `roc(close, 126)`.
