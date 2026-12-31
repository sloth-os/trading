// Trading: a replay world on synthetic data from the first order to the performance report, then the live
// world. Every step checks what the user sees and the state the API reports.

import { check, checkEqual, checkLedger, money, sumUnits, units, until } from '../harness.mjs'

/** The live world looks at the market every second, so that live fills arrive quickly. */
export const env = { SQ_LIVE_TICK_SECONDS: '1' }

const SYMBOL = 'SYN-ALFA'
/** Trades around the clock: a live order fills at any hour. */
const LIVE_SYMBOL = 'SYN-COIN'
const START = '2024-01-02'
const COMMISSION_PER_SHARE = '0.01'
/** One basis point of slippage: the default for shares. */
const SLIPPAGE = 0.0001
const PRICE_TICK = 0.0001

export async function run(h) {
  const trader = await h.actor('tina')
  const page = trader.page
  const main = page.getByRole('navigation', { name: 'Main' })
  const ticket = page.getByRole('form', { name: 'Order ticket' })
  const orders = page.getByRole('table', { name: 'Orders' })
  const clock = page.getByRole('region', { name: 'Clock of Time machine' })
  const toast = (text) => page.getByRole('region', { name: /Notifications/ }).getByText(text)
  let world = null
  let account = null

  const accountPath = (path = '') => `/accounts/${account.id}${path}`
  /** Wait until the page shows the world clock at `ts`. */
  const clockShows = (ts) => until(async () => Date.parse(await clock.locator('time').first().getAttribute('datetime')) === Date.parse(ts), `the page to show the world clock ${ts}`)
  const refreshWorld = async () => (world = await trader.get(`/worlds/${world.id}`))
  const openTab = (name) => page.getByRole('tab', { name }).click()
  const showOrders = async (filter) => {
    await openTab('Orders')
    await page.getByRole('radiogroup', { name: 'Order status' }).getByRole('radio', { name: filter }).click()
  }
  const orderRow = (id) => orders.getByRole('row', { name: `order ${id},` })
  const barAt = async (day) => {
    const { bars } = await trader.get('/market/bars', { symbol: SYMBOL, world_id: world.id, limit: 400 })
    const bar = bars.find((item) => new Date(item.t * 1000).toISOString().slice(0, 10) === day)
    check(bar, `no bar of ${SYMBOL} on ${day}`)
    return bar
  }
  const lastClose = async () => (await barAt(world.last_session)).c

  /** The clock moves by one session per click on "Step 1 day"; returns the world afterwards. */
  const stepOneDay = async () => {
    const before = world.now_ts
    await clock.getByRole('button', { name: 'Step 1 day' }).click()
    await until(async () => (await refreshWorld()).now_ts > before && world.phase === 'idle', 'the world to advance by a session')
    await clockShows(world.now_ts)
    return world
  }

  /** Step until `order` is no longer working (at most `limit` sessions) and return its detail. */
  const stepUntilClosed = async (orderId, limit = 25) => {
    for (let session = 0; session < limit; session += 1) {
      await stepOneDay()
      const order = await trader.get(accountPath(`/orders/${orderId}`))
      if (order.closed_ts) return order
    }
    return check(false, `order ${orderId} was still working after ${limit} sessions`)
  }

  /** What every fill must satisfy: later than its order's acceptance and inside the bar it filled on. */
  const checkFill = async (order, fill) => {
    check(Date.parse(fill.ts) > Date.parse(order.submitted_ts), `fill ${fill.id} at ${fill.ts} is not later than its order's acceptance at ${order.submitted_ts}`)
    check(Date.parse(fill.ts) <= Date.parse(world.now_ts), `fill ${fill.id} at ${fill.ts} lies after the world clock ${world.now_ts}`)
    const bar = await barAt(fill.market_ts.slice(0, 10))
    const price = Number(fill.price)
    // Slippage is charged on top of the traded price, and prices round away from the trader.
    const slack = order.type === 'limit' ? 0 : price * SLIPPAGE + PRICE_TICK
    check(price >= bar.l - slack && price <= bar.h + slack, `fill price ${fill.price} lies outside its bar (low ${bar.l}, high ${bar.h})`)
    return bar
  }

  const submitTicket = async () => {
    await ticket.getByRole('region', { name: 'Order preview' }).waitFor()
    const submitted = page.waitForResponse((response) => response.request().method() === 'POST' && response.url().endsWith(`/accounts/${account.id}/orders`))
    await ticket.getByRole('button', { name: /^(Buy|Sell) SYN-/ }).click()
    const response = await submitted
    checkEqual(response.status(), 201, 'status of the order submission')
    const order = await response.json()
    await toast(new RegExp(`order #${order.id}\\.`)).first().waitFor()
    return order
  }

  const checkBooks = async () => {
    const detail = await trader.get(accountPath())
    const ledger = await trader.list(accountPath('/ledger'))
    checkLedger(ledger, detail.cash)
    const fills = await trader.list(accountPath('/fills'))
    checkEqual(sumUnits(detail.positions.map((position) => position.market_value)) + units(detail.cash), units(detail.equity), 'cash plus positions against equity')
    return { detail, ledger, fills }
  }

  await h.step('create a replay world', async () => {
    await trader.register({ username: 'tina', displayName: 'Tina Trader' })
    await page.getByRole('heading', { name: 'Dashboard' }).waitFor()
    await page.getByText('Welcome to SlothQuant').or(page.getByText('No account in Live market yet')).first().waitFor()
    await trader.shot('dashboard-empty')
    await main.getByRole('link', { name: 'Simulator' }).click()
    await page.getByRole('navigation', { name: 'Simulator sections' }).getByRole('link', { name: 'Worlds' }).click()
    await page.getByRole('button', { name: 'New replay world' }).click()
    const dialog = page.getByRole('dialog')
    checkEqual(await dialog.getByLabel('Data').inputValue(), 'synthetic', 'preselected data of a new world on a synthetic installation')
    await dialog.getByLabel('Start date').fill(START)
    await dialog.getByLabel('Name').fill('Time machine')
    await trader.shot('world-dialog')
    await dialog.getByRole('button', { name: 'Create world' }).click()
    await clock.waitFor()
    await clock.getByText('Paused').waitFor()
    await page.getByRole('button', { name: 'World: Time machine' }).waitFor()
    await trader.shot('worlds')
    await trader.checkLayout('worlds')
    world = (await trader.list('/worlds')).find((item) => item.name === 'Time machine')
    checkEqual(world.kind, 'replay', 'kind of the new world')
    checkEqual(world.data_mode, 'synthetic', 'data of the new world')
    checkEqual(world.last_session, START, 'last session of the new world')
    checkEqual(world.now_ts, `${START}T21:00:00Z`, 'the clock of the new world (the close of its first session)')
  })

  await h.step('create a margin account with a commission', async () => {
    await page.getByRole('navigation', { name: 'Simulator sections' }).getByRole('link', { name: 'Accounts' }).click()
    await page.getByRole('button', { name: 'New account' }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('Name').fill('Replay account')
    await dialog.getByRole('radio', { name: 'Margin' }).click()
    await dialog.getByLabel('Starting cash').fill('50000')
    await dialog.getByRole('switch', { name: /Customize trading rules/ }).click()
    await dialog.getByLabel('Commission', { exact: true }).selectOption('per_share')
    await dialog.getByLabel('Commission per share').fill(COMMISSION_PER_SHARE)
    await trader.shot('account-dialog')
    await dialog.getByRole('button', { name: 'Create account' }).click()
    await page.getByRole('button', { name: 'Account: Replay account' }).waitFor()
    await page.getByRole('row', { name: /Replay account/ }).getByText('$50,000.00').first().waitFor()
    await trader.shot('accounts')
    await trader.checkLayout('accounts')
    account = (await trader.list('/accounts')).find((item) => item.name === 'Replay account')
    checkEqual(account.world_id, world.id, 'world of the account')
    checkEqual(account.cash, '50000.00', 'starting cash')
    checkEqual(account.buying_power, '100000.00', 'buying power of a new margin account')
    checkEqual(account.settings.commission.kind, 'per_share', 'commission model')
    checkEqual(units(account.settings.commission.rate), units(COMMISSION_PER_SHARE), 'commission rate')
  })

  await h.step('symbol page: candles, indicators, nothing after the world clock', async () => {
    await page.getByPlaceholder('Search symbols').fill('SYN-ALF')
    await page.getByRole('option', { name: /SYN-ALFA/ }).first().click()
    await page.getByRole('heading', { name: /SYN-ALFA/ }).waitFor()
    const chart = page.getByRole('figure', { name: `${SYMBOL} price` })
    await chart.locator('canvas').first().waitFor()
    await chart.getByRole('list', { name: 'Legend' }).getByText('SMA 20').waitFor()
    const { bars } = await trader.get('/market/bars', { symbol: SYMBOL, world_id: world.id, limit: 400 })
    const last = bars.at(-1)
    checkEqual(new Date(last.t * 1000).toISOString().slice(0, 10), START, 'the latest bar in the world')
    await page.getByText(`$${last.c.toFixed(2)}`, { exact: true }).first().waitFor()

    await page.getByRole('button', { name: 'Add preset' }).click()
    await page.getByRole('menuitem', { name: /EMA 21/ }).click()
    await chart.getByRole('list', { name: 'Legend' }).getByText('EMA 21').waitFor()
    await page.getByRole('button', { name: 'Add preset' }).click()
    await page.getByRole('menuitem', { name: /RSI 14/ }).click()
    await page.getByRole('figure', { name: 'RSI 14' }).locator('canvas').first().waitFor()
    await trader.shot('symbol')

    // The table view holds the numbers behind the drawing: it must agree with the API.
    await chart.getByRole('button', { name: 'Show data table' }).click()
    const { series, t } = await trader.call('POST', '/market/indicators', { symbol: SYMBOL, world_id: world.id, limit: 400, expressions: [{ name: 'EMA 21', expr: 'ema(close, 21)' }] })
    checkEqual(t.at(-1), last.t, 'the latest indicator time')
    const newest = chart.getByRole('table').locator('tbody tr').filter({ hasText: last.c.toFixed(2) })
    check((await newest.count()) > 0, 'the latest bar is missing from the chart table')
    await chart.getByRole('table').getByText(series[0].values.at(-1).toFixed(2)).first().waitFor()
    await chart.getByRole('button', { name: 'Show chart' }).click()
  })

  await h.step('market order: refused preview, accepted preview, submit', async () => {
    await page.getByRole('link', { name: `Trade ${SYMBOL}` }).click()
    await page.getByRole('heading', { name: 'Trade', exact: true }).waitFor()
    await ticket.getByLabel('Quantity').fill('100000')
    await ticket.getByText(/Order rejected: insufficient buying power/).waitFor()
    await trader.shot('ticket-refused')
    checkEqual((await trader.list(accountPath('/orders'))).length, 0, 'orders after a preview')
    await ticket.getByLabel('Quantity').fill('100')
    const preview = ticket.getByRole('region', { name: 'Order preview' })
    await preview.getByText('On the next bar').waitFor()
    const estimate = await trader.call('POST', accountPath('/orders/preview'), { symbol: SYMBOL, side: 'buy', type: 'market', qty: '100' })
    checkEqual(estimate.accepted, true, 'the preview of 100 shares')
    checkEqual(estimate.est_commission, '1.00', 'estimated commission for 100 shares')
    await preview.getByText(money(estimate.est_notional), { exact: true }).waitFor()
    await preview.getByText(money(estimate.est_commission), { exact: true }).waitFor()
    // The order is worth more than a fifth of the account: one remark says so, with the same figures as the server.
    checkEqual(estimate.remarks.map((remark) => `${remark.kind} ${remark.symbol}`).join(), `concentration ${SYMBOL}`, 'remarks on the order')
    check(Math.abs(estimate.remarks[0].share - (100 * Number(estimate.ref_price)) / 50_000) < 1e-9, `share of the account ${estimate.remarks[0].share}`)
    await ticket.getByText(`With this order ${SYMBOL} would make up ${Math.round(estimate.remarks[0].share * 1000) / 10}% of your account`).waitFor()
    await trader.shot('ticket-preview')
    const order = await submitTicket()
    checkEqual(order.status, 'new', 'status of the submitted order')
    checkEqual(order.submitted_ts, world.now_ts, 'acceptance time (the world clock)')
    await showOrders('Working')
    await orderRow(order.id).getByText('Working').waitFor()
    await trader.shot('order-working')
    await trader.checkLayout('order-working')
    checkEqual((await trader.list(accountPath('/fills'))).length, 0, 'fills before the clock moves')
  })

  await h.step('step: the market order fills at the next open', async () => {
    await stepOneDay()
    const { detail, fills, ledger } = await checkBooks()
    checkEqual(fills.length, 1, 'fills after one session')
    const [fill] = fills
    const order = await trader.get(accountPath(`/orders/${fill.order_id}`))
    checkEqual(order.status, 'filled', 'status of the market order')
    const bar = await checkFill(order, fill)
    check(Math.abs(Number(fill.price) - bar.o * (1 + SLIPPAGE)) <= PRICE_TICK, `the market order filled at ${fill.price}, not at the open ${bar.o} plus slippage`)
    checkEqual(fill.commission, '1.00', 'commission of 100 shares')
    checkEqual(ledger.map((entry) => entry.kind).sort().join(), 'commission,deposit,trade', 'kinds of ledger entries')

    await openTab('Positions')
    const position = page.getByRole('table', { name: 'Positions' }).getByRole('row', { name: new RegExp(SYMBOL) })
    await position.getByText('100', { exact: true }).waitFor()
    await position.getByText(money(detail.positions[0].market_value)).waitFor()
    await page.getByText(money(detail.equity), { exact: true }).first().waitFor()
    await trader.shot('position')
    await trader.checkLayout('position')
    await openTab('Fills')
    const row = page.getByRole('table', { name: 'Fills' }).getByRole('row', { name: new RegExp(SYMBOL) })
    await row.getByText(money(fill.price), { exact: true }).waitFor()
    await row.getByText('fee $1.00', { exact: true }).waitFor()
    await trader.shot('fills')
    await trader.checkLayout('fills')

    await showOrders('All')
    await orderRow(order.id).click({ position: { x: 20, y: 10 } })
    const drawer = page.getByRole('dialog', { name: `Order #${order.id}` })
    const timeline = drawer.locator('section', { hasText: 'Status timeline' }).getByRole('listitem')
    await timeline.first().waitFor()
    const labels = await timeline.locator(':scope > span.font-medium').allTextContents()
    checkEqual(labels.join(), 'Accepted,Fill', 'order timeline')
    checkEqual(order.events.map((event) => event.kind).join(), 'accepted,fill', 'order events')
    await trader.shot('order-timeline')
    await trader.checkLayout('order-timeline')
    await page.keyboard.press('Escape')
    await drawer.waitFor({ state: 'hidden' })
  })

  await h.step('limit order: fills at the limit or better', async () => {
    const limit = ((await lastClose()) * 0.995).toFixed(2)
    await ticket.getByLabel('Order type').selectOption('limit')
    await ticket.getByLabel('Quantity').fill('50')
    await ticket.getByLabel('Limit price').fill(limit)
    await ticket.getByLabel('Time in force').selectOption('gtc')
    const order = await submitTicket()
    checkEqual(units(order.limit_price), units(limit), 'limit price of the order')
    await showOrders('Working')
    await orderRow(order.id).getByText(`Limit ${money(limit)}`).waitFor()
    const filled = await stepUntilClosed(order.id)
    checkEqual(filled.status, 'filled', 'status of the limit order')
    const bar = await checkFill(filled, filled.fills[0])
    const expected = Math.min(Number(limit), bar.o)
    checkEqual(units(filled.fills[0].price), units(expected.toFixed(4)), 'price of the limit fill (the open when it is better, else the limit)')
    await page.getByText('No working orders').waitFor()
    await checkBooks()
  })

  await h.step('stop order: triggers when the price falls through it', async () => {
    const stop = ((await lastClose()) * 0.985).toFixed(2)
    await ticket.getByRole('radio', { name: 'Sell' }).click()
    await ticket.getByLabel('Order type').selectOption('stop')
    await ticket.getByLabel('Quantity').fill('30')
    await ticket.getByLabel('Stop price').fill(stop)
    await ticket.getByLabel('Time in force').selectOption('gtc')
    await trader.shot('ticket-stop')
    const order = await submitTicket()
    await showOrders('Working')
    await orderRow(order.id).getByText(`Stop ${money(stop)}`).waitFor()
    const filled = await stepUntilClosed(order.id, 60)
    checkEqual(filled.status, 'filled', 'status of the stop order')
    const bar = await checkFill(filled, filled.fills[0])
    check(bar.l <= Number(stop), `the stop at ${stop} triggered on a bar with the low ${bar.l}`)
    check(Number(filled.fills[0].price) <= Number(stop), `the stop order sold at ${filled.fills[0].price}, above its stop ${stop}`)
    const { detail } = await checkBooks()
    checkEqual(detail.positions[0].qty, '120', 'position after the stop order')
  })

  await h.step('bracket order: one exit fills, the other is canceled', async () => {
    await ticket.getByRole('radio', { name: 'Buy' }).click()
    await ticket.getByLabel('Order type').selectOption('market')
    await ticket.getByLabel('Quantity').fill('40')
    await ticket.getByRole('switch', { name: /Bracket exits/ }).click()
    await ticket.getByLabel('Take-profit', { exact: true }).fill('3')
    await ticket.getByLabel('Stop-loss', { exact: true }).fill('3')
    await trader.shot('ticket-bracket')
    const order = await submitTicket()
    checkEqual(order.legs.length, 2, 'exits of the bracket')
    check(order.legs.every((leg) => leg.status === 'held'), 'the exits must wait until the entry fills')
    await ticket.getByRole('switch', { name: /Bracket exits/ }).click()
    const entry = await stepUntilClosed(order.id, 1)
    checkEqual(entry.status, 'filled', 'status of the bracket entry')
    await showOrders('All')
    await orderRow(order.id).click({ position: { x: 20, y: 10 } })
    const drawer = page.getByRole('dialog', { name: `Order #${order.id}` })
    await drawer.getByText('Bracket exits').waitFor()
    await drawer.getByText(/Take-profit: Limit/).waitFor()
    await drawer.getByText(/Stop-loss: Stop/).waitFor()
    await trader.shot('bracket-exits')
    await page.keyboard.press('Escape')
    await drawer.waitFor({ state: 'hidden' })

    let legs = entry.legs
    for (let session = 0; session < 60 && legs.some((leg) => !leg.closed_ts); session += 1) {
      await stepOneDay()
      legs = (await trader.get(accountPath(`/orders/${order.id}`))).legs
    }
    checkEqual(legs.map((leg) => leg.status).sort().join(), 'canceled,filled', 'the two exits at the end')
    const exit = await trader.get(accountPath(`/orders/${legs.find((leg) => leg.status === 'filled').id}`))
    checkEqual(exit.filled_qty, '40', 'quantity of the exit')
    await checkFill(exit, exit.fills[0])
    const { detail } = await checkBooks()
    checkEqual(detail.positions[0].qty, '120', 'position after the bracket')
    checkEqual(detail.open_orders, 0, 'working orders after the bracket')
  })

  await h.step('play and pause move the clock without a reload', async () => {
    const before = world.now_ts
    await clock.getByLabel('Play speed').selectOption('5')
    await clock.getByRole('button', { name: 'Play' }).click()
    await clock.getByText('Playing').waitFor()
    await until(async () => {
      const shown = await clock.locator('time').first().getAttribute('datetime')
      return Date.parse(shown) - Date.parse(before) >= 5 * 86_400_000
    }, 'the shown clock to advance by five days')
    await trader.shot('playing')
    await trader.checkLayout('playing')
    await clock.getByRole('button', { name: 'Pause' }).click()
    await clock.getByText('Paused').waitFor()
    await until(async () => (await refreshWorld()).phase === 'idle', 'the world to settle')
    checkEqual(world.status, 'paused', 'status after Pause')
    const paused = world.now_ts
    await page.waitForTimeout(1_200)
    checkEqual((await refreshWorld()).now_ts, paused, 'the clock of a paused world')
    await clockShows(paused)
    await checkBooks()
  })

  await h.step('replace, then cancel a working order', async () => {
    const close = await lastClose()
    const [first, second] = [(close * 0.5).toFixed(2), (close * 0.6).toFixed(2)]
    await ticket.getByLabel('Order type').selectOption('limit')
    await ticket.getByLabel('Quantity').fill('10')
    await ticket.getByLabel('Limit price').fill(first)
    await ticket.getByLabel('Time in force').selectOption('gtc')
    const order = await submitTicket()
    await showOrders('Working')
    const row = orderRow(order.id)
    await row.getByRole('button', { name: /^Actions/ }).click()
    await page.getByRole('menuitem', { name: 'Replace' }).click()
    const dialog = page.getByRole('dialog')
    checkEqual(units(await dialog.getByLabel('Limit price').inputValue()), units(first), 'price offered for replacement')
    await dialog.getByLabel('Limit price').fill(second)
    await dialog.getByLabel('Quantity').fill('12')
    await trader.shot('replace-dialog')
    await dialog.getByRole('button', { name: 'Replace order' }).click()
    await toast('Order replaced').waitFor()
    await row.getByText(`Limit ${money(second)}`).waitFor()
    const replaced = await trader.get(accountPath(`/orders/${order.id}`))
    checkEqual(units(replaced.limit_price), units(second), 'limit price after the replacement')
    checkEqual(replaced.qty, '12', 'quantity after the replacement')
    const reserved = (await trader.get(accountPath())).reserved
    check(units(reserved) > 0n, 'a working purchase must reserve buying power')

    await row.getByRole('button', { name: /^Actions/ }).click()
    await page.getByRole('menuitem', { name: 'Cancel order' }).click()
    await page.getByRole('alertdialog').getByRole('button', { name: 'Cancel order' }).click()
    await toast('Order canceled').waitFor()
    await page.getByText('No working orders').waitFor()
    const canceled = await trader.get(accountPath(`/orders/${order.id}`))
    checkEqual(canceled.status, 'canceled', 'status after the cancellation')
    checkEqual(canceled.events.map((event) => event.kind).join(), 'accepted,replaced,canceled', 'events of the canceled order')
    checkEqual(units((await trader.get(accountPath())).reserved), 0n, 'reservation after the cancellation')
  })

  await h.step('close the position: the round trip matches the ledger', async () => {
    await openTab('Positions')
    await page.getByRole('button', { name: `Close ${SYMBOL} position` }).click()
    await trader.shot('close-confirm')
    await page.getByRole('alertdialog').getByRole('button', { name: 'Close position' }).click()
    await toast('Closing order submitted').waitFor()
    await stepOneDay()
    await page.getByText('No open positions').waitFor()
    const { detail, ledger, fills } = await checkBooks()
    checkEqual(detail.positions.length, 0, 'positions after closing')
    checkEqual(detail.equity, detail.cash, 'equity of a flat account')

    const trades = await trader.list(accountPath('/trades'))
    checkEqual(trades.length, 1, 'round trips (from flat to flat)')
    checkEqual(trades[0].is_open, false, 'the round trip is closed')
    const fees = sumUnits(ledger.filter((entry) => entry.kind === 'commission').map((entry) => entry.amount))
    checkEqual(fees, -sumUnits(fills.map((fill) => fill.commission)), 'commission in the ledger against the fills')
    checkEqual(units(detail.fees_paid), -fees, 'fees of the account')
    checkEqual(units(trades[0].fees), -fees, 'fees of the round trip')
    checkEqual(units(trades[0].realized_pnl), units(detail.realized_pnl), 'realized profit of the round trip')
    const interest = units(detail.financing)
    checkEqual(units(detail.cash) - units('50000.00'), units(detail.realized_pnl) + fees + units(detail.dividends) - interest, 'cash change: realized profit less fees and financing plus dividends')

    await openTab('Round trips')
    const row = page.getByRole('table', { name: 'Round-trip trades' }).getByRole('row', { name: new RegExp(SYMBOL) })
    await row.getByRole('cell', { name: 'Long', exact: true }).waitFor()
    const netProfit = money(trades[0].net_pnl)
    await row.getByText(netProfit.startsWith('−') ? netProfit : `+${netProfit}`, { exact: true }).waitFor()
    await trader.shot('round-trips')
    await trader.checkLayout('round-trips')
    await openTab('Cash ledger')
    const table = page.getByRole('table', { name: 'Cash ledger' })
    await table.getByText('Deposit').waitFor()
    checkEqual(await table.locator('tbody tr').count(), ledger.length, 'rows of the cash ledger')
    checkEqual((await table.locator('tbody tr').first().locator('td').last().textContent()).trim(), money(detail.cash), 'the latest balance in the ledger')
    await trader.shot('ledger')
    await trader.checkLayout('ledger')
  })

  await h.step('dashboard and performance report of the replay account', async () => {
    await main.getByRole('link', { name: 'Dashboard' }).click()
    await page.getByRole('heading', { name: 'Dashboard' }).waitFor()
    await page.getByRole('figure', { name: 'Equity' }).locator('canvas').first().waitFor()
    const detail = await trader.get(accountPath())
    await page.getByText(money(detail.equity), { exact: true }).first().waitFor()
    await trader.shot('dashboard-replay')
    await trader.checkLayout('dashboard-replay')
    await main.getByRole('link', { name: 'Simulator' }).click()
    await page.getByRole('navigation', { name: 'Simulator sections' }).getByRole('link', { name: 'Performance' }).click()
    await page.getByRole('figure', { name: 'Growth of 100' }).locator('canvas').first().waitFor()
    await page.getByRole('figure', { name: 'Drawdown' }).locator('canvas').first().waitFor()
    const report = await trader.get(accountPath('/performance'))
    checkEqual(report.curve.length, report.timestamps.length, 'points of the growth curve')
    checkEqual(report.benchmark.curve.length, report.curve.length, 'points of the benchmark curve')
    checkEqual(report.metrics.periods, report.curve.length - 1, 'periods of the report')
    check(Math.abs(report.end_equity - Number(detail.equity)) < 0.005, `the report ends at ${report.end_equity}, the account holds ${detail.equity}`)
    check(Math.abs(report.curve.at(-1) - 1 - report.metrics.total_return) < 1e-9, 'the growth curve must end at the total return')
    check(Math.abs(report.metrics.total_return - (Number(detail.equity) / 50_000 - 1)) < 1e-6, 'the total return of an account without cash flows')
    checkEqual(report.trades.closed, 1, 'closed round trips in the report')
    const percent = `${Math.abs(report.metrics.total_return * 100).toFixed(2)}%`
    await page.getByText(percent).first().waitFor()
    const habits = await trader.get(accountPath('/habits'))
    checkEqual(habits.closed, 1, 'closed round trips in the habits')
    checkEqual(habits.executions, (await trader.list(accountPath('/fills'))).length, 'fills in the habits')
    checkEqual(habits.turnover, null, 'turnover from one round trip')
    const measured = (label) => page.locator('dl > div').filter({ hasText: label })
    await measured('Commissions and slippage').getByText(money(habits.costs)).waitFor()
    await measured('Turnover').getByTitle('Given from 20 closed round trips on; there is 1 so far.').waitFor()
    await trader.shot('performance')
    await trader.checkLayout('performance')
  })

  await h.step('remarks: once a day for a symbol, off in the ticket, on again in the settings', async () => {
    const button = ticket.getByRole('button', { name: 'Do not show such remarks' })
    await trader.goto(`/trade?symbol=${SYMBOL}`)
    await ticket.getByLabel('Quantity').fill('100')
    await ticket.getByRole('region', { name: 'Order preview' }).waitFor()
    checkEqual(await button.count(), 0, 'the remark on the same symbol later that day')

    const preview = (qty) => trader.call('POST', accountPath('/orders/preview'), { symbol: 'SYN-BYTE', side: 'buy', type: 'market', qty })
    const quantity = String(Math.ceil(15_000 / Number((await preview('1')).ref_price)))
    checkEqual((await preview(quantity)).remarks.length, 1, 'remarks while they are on')
    await trader.goto('/trade?symbol=SYN-BYTE')
    await ticket.getByLabel('Quantity').fill(quantity)
    await ticket.getByText(/^With this order SYN-BYTE would make up /).waitFor()
    await button.click()
    await toast('Remarks are off').first().waitFor()
    await until(async () => (await button.count()) === 0, 'the remark to go')
    checkEqual((await preview(quantity)).remarks.length, 0, 'remarks while they are off')

    await trader.goto('/settings/appearance')
    const choice = page.getByRole('switch', { name: /Remarks in the order ticket/ })
    checkEqual(await choice.getAttribute('aria-checked'), 'false', 'the switch in the settings')
    await choice.click()
    await until(async () => (await preview(quantity)).remarks.length === 1, 'the remarks to be on again')
    await trader.goto('/simulator/performance')
  })

  await h.step('deposit and reset', async () => {
    await page.getByRole('navigation', { name: 'Simulator sections' }).getByRole('link', { name: 'Accounts' }).click()
    const before = await trader.get(accountPath())
    const returnBefore = (await trader.get(accountPath('/performance'))).metrics.total_return
    const actions = page.getByRole('button', { name: 'Actions: Replay account' })
    await actions.click()
    await page.getByRole('menuitem', { name: 'Deposit or withdraw' }).click()
    let dialog = page.getByRole('dialog')
    await dialog.getByLabel('Amount').fill('2500.50')
    await dialog.getByLabel('Memo').fill('pocket money')
    await dialog.getByRole('button', { name: 'Deposit', exact: true }).click()
    await toast('Cash deposited').waitFor()
    const { detail, ledger } = await checkBooks()
    checkEqual(units(detail.cash) - units(before.cash), units('2500.50'), 'cash paid in')
    checkEqual(units(detail.net_deposits), units('52500.50'), 'net deposits')
    checkEqual(ledger[0].memo, 'pocket money', 'memo of the deposit')
    await page.getByRole('row', { name: /Replay account/ }).getByText(money(detail.cash)).first().waitFor()
    // A deposit is not performance.
    await trader.stepWorld(world.id)
    const returnAfter = (await trader.get(accountPath('/performance'))).metrics.total_return
    check(Math.abs(returnAfter - returnBefore) < 1e-9, `a deposit changed the time-weighted return from ${returnBefore} to ${returnAfter}`)

    await actions.click()
    await page.getByRole('menuitem', { name: 'Reset' }).click()
    dialog = page.getByRole('dialog')
    await trader.shot('reset-dialog')
    await dialog.getByRole('button', { name: 'Reset account' }).click()
    await toast('Account reset').waitFor()
    const reset = await checkBooks()
    checkEqual(reset.detail.cash, '50000.00', 'cash after the reset')
    checkEqual(reset.detail.equity, '50000.00', 'equity after the reset')
    checkEqual(reset.detail.reset_count, 1, 'number of resets')
    checkEqual(reset.detail.positions_count, 0, 'positions after the reset')
    await page.getByRole('row', { name: /Replay account/ }).getByText('$50,000.00').first().waitFor()
  })

  await h.step('live world: an order filled by the synthetic live feed', async () => {
    await page.getByRole('button', { name: /^World:/ }).click()
    await page.getByRole('menuitem', { name: /Live market/ }).click()
    await page.getByRole('button', { name: 'New account' }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('Name').fill('Live account')
    await dialog.getByRole('button', { name: 'Create account' }).click()
    await page.getByRole('button', { name: 'Account: Live account' }).waitFor()
    account = (await trader.list('/accounts')).find((item) => item.name === 'Live account')
    checkEqual(account.world_id, 1, 'world of the live account')
    await main.getByRole('link', { name: 'Trade' }).click()
    await ticket.getByRole('combobox', { name: 'Symbol', exact: true }).fill(LIVE_SYMBOL)
    await page.getByRole('option', { name: new RegExp(LIVE_SYMBOL) }).first().click()
    await ticket.getByRole('radio', { name: /Amount/ }).click()
    await ticket.getByLabel('Amount').fill('5000')
    await ticket.getByRole('region', { name: 'Order preview' }).waitFor()
    await trader.shot('live-ticket')
    const order = await submitTicket()
    // The position appears by itself: the page follows the event stream.
    await page.getByRole('table', { name: 'Positions' }).getByRole('row', { name: new RegExp(LIVE_SYMBOL) }).waitFor()
    const filled = await trader.get(accountPath(`/orders/${order.id}`))
    checkEqual(filled.status, 'filled', 'status of the live order')
    checkEqual(filled.fills.length, 1, 'fills of the live order')
    const [fill] = filled.fills
    check(Date.parse(fill.ts) > Date.parse(filled.submitted_ts), `the live fill at ${fill.ts} is not later than its acceptance at ${filled.submitted_ts}`)
    check(units(fill.notional) <= units('5000') && units(fill.notional) > units('4990'), `an order for $5,000 filled for ${fill.notional}`)
    const { quotes } = await trader.get('/market/quotes', { symbols: LIVE_SYMBOL })
    const price = Number(fill.price)
    check(price >= quotes[0].low * 0.99 && price <= quotes[0].high * 1.01, `the live fill at ${fill.price} is far from the day's range ${quotes[0].low} to ${quotes[0].high}`)
    checkLedger(await trader.list(accountPath('/ledger')), (await trader.get(accountPath())).cash)
    await trader.shot('live-position')
    await trader.checkLayout('live-position')
  })

  await h.step('watchlist and live dashboard', async () => {
    await main.getByRole('link', { name: 'Markets' }).click()
    await page.getByRole('heading', { name: 'Markets', exact: true }).waitFor()
    await page.getByRole('button', { name: 'Create a watchlist' }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('Name').fill('Robots')
    await dialog.getByRole('button', { name: 'Create watchlist' }).click()
    const table = page.getByRole('table', { name: 'Watchlist Robots' })
    for (const symbol of [SYMBOL, LIVE_SYMBOL]) {
      await page.getByLabel('Add a symbol to Robots').fill(symbol)
      await page.getByRole('option', { name: new RegExp(symbol) }).first().click()
      await table.getByRole('link', { name: symbol }).waitFor()
    }
    await until(async () => !(await table.locator('tbody').textContent()).includes('—'), 'prices of both symbols in the watchlist')
    const [list] = await trader.list('/watchlists')
    checkEqual(list.items.map((item) => item.symbol).join(), `${SYMBOL},${LIVE_SYMBOL}`, 'symbols of the watchlist')
    await trader.shot('markets')
    await trader.checkLayout('markets')

    await main.getByRole('link', { name: 'Dashboard' }).click()
    await page.getByRole('table', { name: 'Watchlist Robots' }).getByRole('link', { name: SYMBOL }).waitFor()
    await page.getByRole('table', { name: 'Positions' }).getByRole('link', { name: LIVE_SYMBOL }).waitFor()
    await page.getByRole('table', { name: 'Recent fills' }).getByRole('link', { name: LIVE_SYMBOL }).waitFor()
    // The account follows the prices without a reload.
    const held = page.getByRole('table', { name: 'Positions' }).getByRole('row', { name: new RegExp(LIVE_SYMBOL) })
    const values = async () => [await held.textContent(), await page.getByText('Unrealized P&L', { exact: true }).first().locator('..').textContent()]
    const [position, unrealized] = await values()
    await until(async () => {
      const [nextPosition, nextUnrealized] = await values()
      return nextPosition !== position && nextUnrealized !== unrealized
    }, 'the position and the account to follow the price')
    await trader.shot('dashboard-live')
    await trader.checkLayout('dashboard-live')
  })

  await h.step('every tab trades its own account, and a ticket whose account has gone is emptied', async () => {
    const live = page.getByRole('button', { name: 'Account: Live account' })
    await live.waitFor()
    const tab = await page.context().newPage()
    h.watch(tab, 'tina in a second tab')
    await tab.goto(`/trade?symbol=${SYMBOL}`)
    // It begins with the account of the tab it was opened from. Then it goes back to the replay world.
    await tab.getByRole('button', { name: 'Account: Live account' }).waitFor()
    await tab.getByRole('button', { name: /^World:/ }).click()
    await tab.getByRole('menuitem', { name: /Time machine/ }).click()
    await tab.getByRole('button', { name: 'Account: Replay account' }).waitFor()
    const quantity = tab.getByRole('form', { name: 'Order ticket' }).getByLabel('Quantity')
    await quantity.fill('3')
    await tab.getByRole('region', { name: 'Order preview' }).getByText('Estimated price').waitFor()

    // The first tab still trades the live account, also after it was loaded again.
    await trader.goto(`/trade?symbol=${LIVE_SYMBOL}`)
    await live.waitFor()
    await ticket.getByLabel('Quantity').fill('1')
    const order = await submitTicket()
    checkEqual((await trader.get(accountPath(`/orders/${order.id}`))).qty, '1', 'quantity of the order in the live account')

    const replay = (await trader.list('/accounts')).find((item) => item.name === 'Replay account')
    await h.expectingStatus(404, '/api/v1/', async () => {
      await trader.call('DELETE', `/worlds/${world.id}`)
      await tab.getByRole('region', { name: /Notifications/ }).getByText('Another world is selected').waitFor()
      await tab.getByRole('button', { name: 'Account: Live account' }).waitFor()
      checkEqual(await quantity.inputValue(), '', 'quantity left in the ticket of the deleted world')
      await h.shot(tab, 'selection-gone')
      await tab.goto(`/simulator/accounts/${replay.id}`)
      await tab.getByText('This account does not exist').waitFor()
      await tab.close()
    })
    checkEqual(await page.getByText('Another world is selected').count(), 0, 'notices in the tab that had the live account')
  })

  await h.step('dark theme and tablet width', async () => {
    await page.emulateMedia({ colorScheme: 'dark' })
    await trader.goto(`/markets/${LIVE_SYMBOL}`)
    await page.getByRole('figure', { name: `${LIVE_SYMBOL} price` }).locator('canvas').first().waitFor()
    await trader.shot('symbol-dark')
    for (const [path, name] of [['/trade?symbol=SYN-COIN&tab=fills', 'trade'], ['/', 'dashboard'], ['/simulator/accounts', 'accounts']]) {
      await page.setViewportSize({ width: 1360, height: 900 })
      await trader.goto(path)
      await page.getByRole('button', { name: 'Account: Live account' }).waitFor()
      await trader.checkLayout(name)
      await trader.shot(`${name}-dark`)
      await page.setViewportSize({ width: 820, height: 1100 })
      await trader.checkLayout(`${name} on a tablet`)
      await trader.shot(`${name}-tablet-dark`)
    }
    const name = 'Long-term savings for the time after the last working day'
    await trader.call('PATCH', `/accounts/${account.id}`, { name })
    await trader.goto('/trade')
    await page.getByRole('button', { name: `Account: ${name}` }).waitFor()
    await trader.checkLayout('a long account name on a tablet')
  })
}
