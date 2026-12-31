# The simulator

SlothQuant simulates an exchange and a broker. **No order ever leaves the server, and no broker can be connected.** This page
describes how the simulation behaves; the full specification is
[`docs/design/03-simulator.md`](../design/03-simulator.md).

- [Worlds](#worlds) · [Accounts](#accounts) · [Orders](#orders) · [How orders fill](#how-orders-fill) · [Costs](#costs)
- [Margin and short selling](#margin-and-short-selling) · [When the server was off](#when-the-server-was-off) · [When an account stands still](#when-an-account-stands-still) · [Dividends and splits](#dividends-and-splits) · [Performance](#performance) · [Leaderboard](#leaderboard) · [Competitions](#competitions) · [What is not modelled](#what-is-not-modelled)

## Worlds

A world is a market with a clock. Accounts, orders and automations live in exactly one world.

| | Live market | Replay world |
|---|---|---|
| Clock | the real one | starts on a date you choose and advances when you step, play or run to a date |
| Prices | the newest public quotes, or the generated market | daily bars, real or generated |
| Who sees it | everyone on the server | you |
| Good for | practising in real time, the leaderboard | testing decisions quickly, bots and agents |

Preset scenarios start replay worlds at well-known moments: the dot-com bust, the 2008 financial crisis, the 2020 pandemic
crash, the 2022 bear market and the 2017 bull run. Start dates reach back to 1990, as far as the data
source covers the instrument: of the real sources only Nasdaq has prices before March 2007. While it does not answer, a world that starts
earlier has nothing to trade; the synthetic market covers every date.

![Price chart in a replay world, as of the simulated date](../images/symbol.png)

Indices such as `^SPX` have charts and quotes but cannot be traded; use a fund that follows them (`SPY`, `DIA`, `QQQ`).

When a symbol is opened for the first time, its chart shows the newest bars after a few seconds. As long as it says
*Preliminary: splits are still being checked*, prices from before a split may be too high; a moment later the checked bars take
their place, and the older history follows within about 20 seconds. Indicators appear with the complete history. Orders,
valuations, backtests and the AI features never use preliminary bars.
While Nasdaq does not answer, symbol pages of the live world have no sector, description, annual statements or headlines
and say so. Everything else on them comes from a second source.

The page plays a session every two seconds up to ten sessions per second (the API takes 0.1 to 50 per second); one
step command advances at most 260 sessions. *Run to date* plays every session up to that day and none after it, so on
a weekend it ends with the Friday before. The clock never moves backwards. The notice at the top gives the time in New
York and, if your clock shows another time, yours as well; the pages below use yours. If you want another try, create
another world: with the same start the same prices come back. Deleting a world deletes everything in it: its accounts,
the closed ones as well, with their orders, bots and agents.

**Nothing in a replay world can see the future.** The server filters every bar, quote, screen and AI tool by the
world's clock. News later than the clock is left out, and present-day key figures are withheld because they would give the
ending away.

## Accounts

An account is `cash` or `margin` and starts with between $1 and $1 billion of simulated money. If you leave the field
empty, it gets the default of the server, which the form names: $100,000, unless the administrator has chosen another
amount. Its rules can be edited later: under *Simulator > Accounts*, *Settings and rules* in the menu at the end of
its row. Every page works with the world and the account that are selected at the top. Each browser tab has its own
selection, so you can trade two accounts side by side.

| Rule | Default |
|---|---|
| Commission | none |
| Slippage | 1 basis point; 5 for crypto |
| Half-spread when the source has no bid and ask | 0 |
| Fractional quantities | allowed |
| Short selling | off; margin accounts only |
| Initial margin | 50% |
| Maintenance margin | 25% of long and 30% of short positions |
| Interest on borrowed cash, fee for borrowed shares | 8% and 1% per year |
| On daily bars, limit orders fill when the price | touches the limit; or must trade *through* it |
| Share of a bar's volume an order may take | unlimited |
| Open orders at a time, bracket exits included | 200 |
| Liquidity guard | off; always on for public accounts |

The slippage for crypto, the share of a bar's volume, the number of open orders and the cap on a commission per share are set
[through the API](api.md), in the `settings` of the account. The form keeps them as they are.

You can deposit and withdraw simulated cash, reset an account to a fresh start, or close it. A reset deletes its orders,
executions and performance history. Closing keeps them: it cancels the open orders and freezes the books, but does not
sell the positions. At most one automation, a bot or an agent, runs on an account at a time. You can always trade by
hand beside it.

When a deposit or a withdrawal gets no answer, the cash may have been moved all the same. The form then shows the balance from before and the
one of now: compare them before you send it again.

## Orders

![Order ticket and positions of a paper account](../images/trade.png)

| Type | Behaviour |
|---|---|
| Market | fills at the next eligible price |
| Limit | fills at the limit or better |
| Stop | becomes a market order when the price reaches the stop |
| Stop-limit | becomes a limit order when the price reaches the stop |
| Trailing stop | a stop that follows the best price by an amount or a percentage |

| Time in force | Meaning |
|---|---|
| `day` | the current session, or the next one when submitted while the market is closed |
| `gtc` | until canceled, at most 90 days |
| `ioc`, `fok` | the first eligible price only; `fok` fills completely or not at all |

A market order can be given as an amount of money instead of a quantity. A **bracket** attaches a protective stop, a
target, or both to an entry: they wait until the entry fills, and when one of them fills the other is canceled. A
percentage is measured from the price at which the entry filled; the target of a purchase can be up to 1,000% above
it. A **reduce-only** order can shrink a position and never open or reverse one.

*Close* in the table of positions sends a market order for the whole position. All other open orders for that symbol
are canceled with it, also purchases that still wait and orders of a bot or an agent.

The ticket shows a preview before you send the order: the expected price, the value, the commission and what is left of the buying power. A
limit or stop-limit order counts at its limit, a stop order at its stop, a trailing stop at the level it has now. When the stop is
already reached, the preview says so: a stop or trailing stop then executes at the next price, and the estimate uses the present one.

An order that cannot be accepted is refused with its reason and stored as *rejected*. The most common ones:

| Reason | What to do |
|---|---|
| `insufficient_buying_power` | reduce the size. Orders without a limit price are estimated 2% above the current price, and open buy orders reserve money |
| `insufficient_position` | you are selling more than you hold, or other sell orders already cover the shares. Selling short takes a margin account with short selling enabled |
| `not_shortable` | the instrument cannot be sold short; choose another one |
| `fractional_not_allowed` | use a whole quantity |
| `invalid_price` | a price is missing, or an exit of the bracket is on the wrong side of the entry price: the target belongs where the trade gains, the protective stop where it loses |
| `nothing_to_reduce` | there is no position that a reduce-only order could shrink; turn off *Reduce only* to open one |
| `liquidity_guard` | the price of the share is below $1, or the position, with this order and those that still wait, would exceed 10% of the average daily volume of 20 days. Orders that only reduce a position always pass |
| `leaderboard_symbol_not_allowed` | a [public account](#leaderboard) does not trade generated instruments beside real prices. What it holds of them can be sold |
| `split_pending` | the instrument was split, and the account still shows the number of shares from before. Usually it takes seconds; try again when the split is booked |
| `margin_call_reduce_only` | the account is in a margin call; only orders that reduce risk are accepted |
| `competition_not_started`, `competition_ended`, `competition_symbol_not_allowed`, `competition_automation_not_allowed`, `competition_position_too_large`, `competition_price_too_low` | the account belongs to a [competition](#competitions), whose rules decide |
| `not_tradable`, `no_market_data` | the instrument is an index, or has no price in this world |

A closed market is not a reason: the order waits for the open.

When the ticket says that it got no answer, the order may have been placed. Look at the order list, or submit the same ticket again in the
same browser tab: an order that had arrived is shown to you and is not placed a second time.

### Remarks

Below the preview the ticket can state a fact about your account that bears on the order, with your own figures:

- the order would make one symbol a large part of your account: more than 20% for a share, a coin or a leveraged fund, more than 40% for other funds. Funds
  that hold a whole market, such as `SPY`, `VTI` or `SYN-MKTX`, are not remarked;
- you are buying more of a position that is at a loss of 5% or more;
- you are selling a winner while you have held a loser much longer;
- you have bought and sold again ten times or more in the last 20 sessions, and what that has cost.

There is at most one remark at a time, and the same one for the same symbol comes once a day. It never holds an order back and is not advice: there can be good
reasons for each of these orders. *Do not show such remarks* turns them off, *Settings > Appearance* on again.
Nobody else sees them, in a competition neither.

The idea comes from an [experiment at the University of Mainz](https://download.uni-mainz.de/RePEc/pdf/Discussion_Paper_2603.pdf) with 704 students, of whom
488 finished: a trading game raised their financial knowledge by 0.25 to 0.30 standard deviations, the same game with short messages like these by about
0.5. It is a single working paper of May 2026 that has not been peer-reviewed, and it measured knowledge, not returns. The authors also cite work in which badges
and similar game elements led to more, and more random, trading. There are none here.

## How orders fill

**Live.** Quotes are polled about every 15 seconds, and the values of your account follow them on the open page. An order can fill only on a quote observed after you submitted it, made during
regular hours. Buys use the ask and sells the bid when the source has a plausible pair, otherwise the last price, plus
slippage for market and stop orders. Orders waiting for the open fill at the official opening price, if the first price of the session is seen within ten
minutes of the opening (25 with a delayed source), otherwise at the price of the moment. A price that is touched between two polls is not seen.
The trade behind a quote must be at most five minutes old, or twenty when the source is delayed by fifteen. While a share is halted, or nobody trades it,
the source goes on showing the last trade, but your order waits for the next one. The ticket says so, and a `day` order that finds none expires at the close.
A coin that rarely changes hands fills at the bid or ask of the moment, which its source always tells.

**Replay and backtests.** An order accepted at one close is matched with the next daily bar:

| Order | Buy fills | Sell fills |
|---|---|---|
| Market | at the open | at the open |
| Limit | at the open if it is at or below the limit; otherwise at the limit if the low reaches it | mirrored |
| Stop | at the open if it is at or above the stop; otherwise at the stop if the high reaches it | mirrored |

A daily bar does not tell what happened first, so the doubtful cases are decided **against you**:

- if a bar reaches a stop and a target, the stop is hit, unless the bar opens beyond the target: the open comes first;
- on the bar of the entry a stop can trigger, but a target counts only if the entry filled at the open;
- a stop-limit order that triggers inside the bar and cannot fill at the stop waits for the next bar;
- a trailing stop is tested before it is moved, so after a bar that rises and falls back it can fill one day late, at the next open.

Funds are checked again when a buy fills. If the price jumped and the money is not enough, the affordable part fills
and the rest is canceled.

## Costs

Commission models: none; per share with a minimum and an optional cap; a percentage with a minimum; or a flat amount per
order. In the API a percentage is a fraction: `0.001` is 0.1%. Slippage always works against you. Interest and borrow fees are posted at every session close for
the calendar days until the next one, on a year of 360 days. Interest is due on negative cash only; the proceeds of short sales
count as cash, and positive cash earns nothing.

Every change of cash is a line in the ledger with the running balance, and the lines always add up to the balance.

## Margin and short selling

A margin account can hold positions worth up to twice its equity at the default initial margin of 50%. Its equity must stay above 25% of the
long positions plus 30% of the short positions. (Real brokers ask for more on cheap shorts: at least 5 dollars a share, and at least
2.50 dollars a share or 100% of the value when the price is below 5 dollars.) When it does not:

1. the account is in a **margin call**: you are notified and only orders that reduce risk are accepted;
2. if it is not resolved by the next evaluation, open orders are canceled and positions are sold down proportionally until equity is
   110% of the requirement. In a replay world that is the next bar, in the live world after 60 minutes or at the next open;
3. if debt remains when every position is gone, it is written off, and the account carries the mark *blown up*.

The live world evaluates margin about every five minutes and at the session close.

## When the server was off

The live world needs a running server. After a pause it first closes the sessions it missed, one after the other, from the stored
daily prices: day orders lapse, dividends, interest and fees are booked with the date they belong to, and the equity curve
gets the end-of-day value of every session. If a closing price cannot be found, that day stays empty. A dividend that no source
reports within ten days of its ex-date is not paid any more.

Orders that were waiting fill at the prices after the return, never at a price from the pause; that includes an opening price of
more than ten minutes ago. Margin is judged at the present prices, and a margin call found at the return gives you the
usual hour.

## When an account stands still

An account is only valued and traded at the kind of prices it was opened with, real or generated. If the server runs on the other kind, the
account stands still: no order is accepted or filled, bots and agents rest, and it is not ranked. Its pages show the last values with
their time and say why. You can wait, close the account, or reset it, which starts it again at the prices of now. When the prices are of its kind
again it goes on, and the sessions in between are closed as after a pause of the server. Accounts that only hold generated instruments (`SYN-…`) are never
concerned. A competition stands still as a whole: its standings stay, and it is settled when its prices are back.

It is something else when no source answers for a while. One sentence at the top of every page says so then: prices keep their last value, orders wait, and everything goes on by itself.

## Dividends and splits

Prices are adjusted for splits and **not for dividends**. A dividend arrives as cash before the open of its ex-date (a
company pays it weeks later) and is charged to short positions. In the live world it is in your cash from the evening
before, while quotes contain it until the share trades without it. Your position is then shown and valued without the
dividend, so its price can be below the quote; your equity does not change by it. Some dividends become known here
only on their ex-date or a few days later: your equity dips until then, and your curve and your return are put right
afterwards. In the live world a split changes quantities and the prices of open orders, and an account that holds
whole shares only is paid a remaining fraction at the closing price before the split. That includes orders which you
give on the morning of a split that nobody has announced: until it is known, you see the old price. Backtests use
history that is adjusted already. So do replay worlds, and they keep the prices they were created with: when a share
splits in the real market afterwards, nothing changes in your world, but its prices are no longer those of the live
market. Mergers, symbol changes and delistings are not automated: a position in an instrument without new data keeps
its last price.

## Performance

Returns are time-weighted, so a deposit is not a gain and a withdrawal is not a loss. They judge the decisions, not the timing of your
deposits; a money-weighted return is not shown. The report shows return, volatility,
Sharpe, Sortino, drawdown, trade statistics and a comparison with the benchmark (`SPY`, or its stand-in in a generated market) from the
moment on in which you opened or reset the account. Its dividends count as reinvested. The annualized return appears once the history covers a year;
volatility, Sharpe, Sortino, beta and correlation after 20 sessions, because over fewer days they are chance. Formulas are in the
[strategy guide](strategies.md#metrics). Sharpe and Sortino measure the return above the present 3-month Treasury bill rate, here and on
the leaderboard. A backtest uses the rate you enter for it, 0 by default, so enter the bill rate before you compare the two.

**Habits** at the end of the page are facts measured from your fills: your largest position, what you bought and sold and what it cost, how long you hold winners and
losers, and which share of each you have closed. A common pattern is to close winners soon and to keep losers; here you can see whether it is yours.
Until 20 round trips are closed only counts and sums are given, because figures from fewer say little. Only you see this.

## Leaderboard

Opt in per account with *Show on the public leaderboard*. Only accounts of the live world qualify. The record begins with the first close after
you have opted in, or later if one of your shares has not traded since: what the account did before does not count, and to opt out and in again starts a new record. After five more sessions the account
is ranked by its time-weighted return over one month, three months, the year to date or since the record began. Drawdown, Sharpe
ratio (from 20 sessions in the period on) and the number of your attempts are shown next to the return. Other users see your
display name, the account name and these figures, never your positions or orders.

So that the ranking compares trading and nothing else, a public account

- begins with at least $1,000. A record, or a period, that would begin with less than $500 is not ranked;
- takes no deposits and withdrawals. To pay money in, for example after a margin call, take it off the leaderboard first; its record starts over when you put it back;
- always has the liquidity guard on: no position above 10% of the usual daily volume, no purchase or short sale of shares below $1. An account that already has such positions
  or orders cannot be made public;
- trades no generated instruments, unless the whole server runs on generated prices.

*Attempts* counts the records you have begun: each time you open an account in public, make one public or reset a public one, over all your accounts and
also those you have closed since. With many attempts, chance alone makes a good one.

## Competitions

In a competition everybody starts with the same simulated cash in the same market, and the return decides, or on request the return beyond that of the market. Any user can organize one under
*Simulator > Competitions*. Its accounts are separate from your others and are marked with a cup in the account menu.

### Choose the market

| | Generated market | Real history | Live |
|---|---|---|---|
| Prices | made up for this competition alone | what really happened from a date on | the present market |
| Who moves time | the organizer | the organizer | nobody: it is the real clock |
| Lasts | as long as you like: ten sessions can take ten minutes | the same | an hour to a year |
| Fair? | nobody can look ahead, not even the organizer. Only somebody with access to the server's database could | **members can look up what came next**, or play the same days in a world of their own first | nobody can look ahead |

### Organize one

1. *New competition*: choose the market, the window, the starting cash and the rules. **The rules cannot be changed later.** You can limit the
   instruments, and forbid bots (which includes everything a script does with an API token: sending or changing orders, approving proposals) or AI agents. Four more rules are optional:
   - **Largest position**, for example 25%: no order may make one instrument a larger part of the account. Without it one lucky bet can win.
   - **Lowest share price**, for example 5 dollars: cheaper shares cannot be bought or sold short, also not with a limit or stop below it.
     The rule is checked when the order is placed: a trailing stop, or a price that jumps, can still fill lower.
   - **Trades needed for a rank**: whoever has fewer filled orders is listed after all others, without a rank.
   - **Ranked by the difference to the benchmark** instead of the return. It is offered when members can join after the start, and compares each of
     them with the market since they joined. In a live competition that begins with the next price of a session: whoever joins at night starts at the opening.
2. Private competitions get a **join code**. Copy it: it is shown only once. *Manage > New join code* makes another one, and the old one
   stops working.
3. You do not take part automatically. Press *Join* if you want to play. Bear in mind that you then also decide when
   the clock moves. A competition takes up to 100 members, unless the operator of the server has set another number.
4. In a generated or historic market, wait until everybody has joined, then press *Step 1 day*. That starts the competition. Tell the others
   before you move on: orders fill on the next step, and whoever has not placed theirs by then misses the day.

If the whole server runs on generated prices, choose the generated market: there the other two follow from the server's configuration, and
whoever knows it can compute coming prices. A backtest never uses the generated market of a competition, but the data of the server.

Name and description can be changed until the end, the window of a live competition until its start. You can delete a competition before it starts, and later only
while nobody else has played.

### With a class

1. An administrator makes **one invitation for the whole class** under *Admin > Invites* (*For how many accounts?*) and hands out the link. Everybody
   registers with it, also at the same moment. See [Inviting people](operations.md#inviting-people).
2. You make a private competition on a **generated market**: nobody can look prices up, and ten sessions fit into one lesson. Rules that suit a class: a
   *largest position* of 25% and a few *trades needed for a rank* (sales forced by a margin call do not count). Bots and AI agents can be forbidden.
3. Hand out the **join code**. Everybody enters it under *Simulator > Competitions > Join with a code* and sees the rules before joining.
4. When all of them are in the standings, move the clock with *Step 1 day*, and tell the class before every step.
5. After the last session the standings are final. Everybody finds the own orders and performance through the competition's page.

### Take part

Join a public competition from the list, or enter a code with *Join with a code*. You see all its rules before you join, with the exact costs, margins and limits. *Trade* selects your account and opens the trading page. Orders
are accepted from the start to the end. The account cannot be funded, reset or changed.

If there is a largest position, the ticket names the largest quantity you can still order. Orders that wait count as if they were filled. An order beyond the
limit is refused, not cut, also one of a bot or an agent. You can always reduce a position, and one that has outgrown the limit through its price is left alone.

A generated market has instruments of its own, whose names start with `SYN-`. The strategy templates name real companies: when you deploy one
as a bot there, enter symbols such as `SYN-ALFA, SYN-BYTE` under *Symbols*.

![Standings, equity lines and rules of a competition](../images/competition.png)

The standings show rank, display name, return, the difference to the benchmark since the start (or since you joined, if that was later), equity, the largest fall and the number of executed orders of every member, and the
equity lines of the five leaders and yours; a line keeps its color when ranks change. Narrow screens leave out equity, the largest fall and the number of orders. Nobody sees your positions or orders.

If you leave before the start, your account is removed and you can join again. If you leave later, it is closed and you stay in the list as
*withdrawn*, for good.

### The end

When the last session is over, or the end of a live competition has come, bots and agents stop, open orders are canceled, every account is valued at the
closing prices and closed, and the standings are final. A live competition that ends while the market is open is settled at the prices of that moment, as soon as the sources have told
the splits and dividends of the day; with many different shares that takes a few minutes.
One that ends at the closing bell is settled about twenty minutes later: the closing auction and its corrections come after the bell, and the official closing
prices are the ones you can look up anywhere. Coins, which trade on, count at their price of the end. Until the settlement the page says *Closing*. If the server was off,
it is done at the next start with the closing prices of the session of the end. You get a notification that leads to
the competition; *Your orders and performance* on its page opens everything your account did. The same page opens from *Accounts* with *Show closed*,
for every closed account.

## What is not modelled

Options, futures, extended-hours trading, settlement delay, intraday margin rules, regulatory fees on sales, the minimum equity of a margin account (2,000
dollars in the United States), the auction after a trading halt, hard-to-borrow lists, market impact and taxes. Without a settlement delay, money from a sale can be used at once; in
a real cash account, selling shares before they were paid for can lead to a freeze of 90 days. Public quotes can be delayed. Results in a simulator are usually better than in a market, because real orders move
prices and real money moves people.
