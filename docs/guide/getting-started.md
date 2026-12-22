# Getting started

This tour takes about fifteen minutes and needs no API key. It uses the generated market and the built-in demo model, so
it also works without network access. Installing the platform is described in the [README](../../README.md#quick-start).

A new user finds the same way on the dashboard: the card *First steps* links to each step and ticks what you have done. It
goes away for good when you have finished the steps or press **Dismiss**.

## 1. Create an account

Open the address of your server (`http://localhost:5173` with `make dev`, `http://localhost:8000` with Docker), choose
**Create an account**, and pick a username and a password of at least ten characters. Common passwords and variants of your user name are refused. An e-mail address is optional and
is not used for anything yet. If you forget the password, the administrator of the server can give you a temporary one; you
choose a new password after signing in with it.

On a development server the first user becomes the administrator. In production the administrator comes from the
configuration, and registration may need an invitation code.

Labels at the top of every page tell you what is not real: *Synthetic data*, *Demo AI*, and a banner with the
simulated date in a replay world.

## 2. Place a paper trade

1. **Simulator → Accounts**: create an account in the world *Live market*. The default is $100,000 of simulated cash, no
   commission and one basis point of slippage.
2. **Trade**: choose the account at the top, enter a symbol, a side and a quantity. The ticket previews the estimated
   cost before you submit.
3. If the market is open, a market order fills on the next quote. If it is closed, the order waits for the next open. To see a fill at any
   hour, trade an instrument that never closes: `BTC-USD`, or `SYN-COIN` in the generated market.

The tab *Cash ledger* shows every cent that moved.

## 3. Go back in time

Waiting for the market is slow. A **replay world** has its own clock:

1. **Simulator → Worlds → New replay world**: pick a scenario such as the pandemic crash of 2020, or a start date of your
   own. Choose the synthetic market if you have no network; it knows the instruments whose symbols start with `SYN-`.
2. Create an account in that world and select it at the top of the page.
3. Buy something, then press **Step 1 day**. Your order fills at the open of the next session and the clock stands at its
   close.
4. Press play to let time run, or run to a date.

Nothing in a replay world can see past its clock: charts, screens, indicators and the AI features all stop at the
simulated date. The [simulator guide](simulator.md) has the rules.

## 4. Backtest a strategy

1. **Strategies → Templates**: press **Use template** on *SMA crossover*. It is saved to your library and opens in the editor.
2. Read the rules, press **Run backtest**, choose symbols and a period, and run it. For the generated market choose the
   synthetic data source and symbols such as `SYN-ALFA`.
3. Look at the drawdown and the warnings before you look at the return.
4. Try **More → Optimize parameters** on the two window lengths and compare the in-sample column with the out-of-sample one. The
   [strategy guide](strategies.md#optimization-and-overfitting) explains why they differ.

To let the strategy trade, choose **More → Deploy as a bot**, pick an account of a replay world, and press play there.

## 5. Ask the copilot

Open **AI → Copilot**, or the panel at the side of any page, and ask *"What is the price of SYN-ALFA?"*. Until you connect
a model, a scripted **demo model** answers. It calls the real tools and shows their results, but it does not
understand questions; its text starts with "Demo AI".

Try *"Buy 10 SYN-ALFA"* and you get a **trade proposal**: a card with the order and the model's reason. Nothing is
traded until you approve it.

## 6. Connect a real model

**Settings → Model providers → Add provider**: choose a preset or *Custom endpoint*, paste your key, press **Test
connection**, and save. The [AI guide](ai.md#connect-a-model) covers both protocols and local model servers, and what is sent to the endpoint.

## Where to go next

- [Simulator](simulator.md): fill rules, costs, margin, leaderboard
- [Strategies](strategies.md): the strategy format and the function catalogue
- [AI features](ai.md): copilot, analyst, strategy builder, agents
- [HTTP API](api.md): scripts and bots of your own
- [Operations](operations.md): running a server for other people
