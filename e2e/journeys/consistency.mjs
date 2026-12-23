// Consistency: a backtest and a bot in a replay world run the same strategy version on the same generated
// prices, with the same costs and starting cash. Both use one engine, so every trade and every closing
// equity must be the same. Works through the API only.

import { check, checkEqual, until } from '../harness.mjs'

/** The world shows this session first; the bot is evaluated from the next one on, where the backtest starts. */
const WORLD_START = '2021-01-04'
const FIRST_BAR = '2021-01-05'
const LAST_BAR = '2021-12-31'
const STARTING_CASH = '100000'
/** Costs that differ from every default, so that a setting one side ignores cannot go unnoticed. */
const SETTINGS = { commission: { kind: 'per_share', rate: '0.01', minimum: '1' }, slippage_bps: 3 }

const CASES = [
  { template: 'rsi_mean_reversion', mode: 'signals', symbols: ['SYN-VITA', 'SYN-BANK', 'SYN-PAYS', 'SYN-AERO', 'SYN-GRID', 'SYN-SHOP'] },
  { template: 'low_volatility_rotation', mode: 'rebalance', symbols: ['SYN-MEDI', 'SYN-INSU', 'SYN-FOOD', 'SYN-RAIL', 'SYN-PIPE', 'SYN-TELE'] },
  // Stops and position sizes from the average true range, whose value depends on how much history is loaded.
  { template: 'donchian_breakout', mode: 'signals', account: 'margin', symbols: ['SYN-VITA', 'SYN-BANK', 'SYN-PAYS', 'SYN-AERO', 'SYN-GRID', 'SYN-SHOP'] },
]

const dayOf = (epochSeconds) => new Date(epochSeconds * 1000).toISOString().slice(0, 10)

/** One comparable line per fill. A session's fills are sorted: their order inside a session is not a result. */
const line = (session, symbol, side, qty, price, commission) =>
  `${session}  ${symbol.padEnd(9)} ${side.padEnd(4)} ${Number(qty).toFixed(8).padStart(16)} @ ${Number(price).toFixed(4).padStart(10)}  fee ${Number(commission).toFixed(2)}`

/** The first lines at which two sorted lists part, for the failure message. */
function differences(backtest, bot, limit = 12) {
  const inBot = new Set(bot)
  const inBacktest = new Set(backtest)
  const found = [...backtest.filter((item) => !inBot.has(item)).map((item) => `backtest only  ${item}`), ...bot.filter((item) => !inBacktest.has(item)).map((item) => `bot only       ${item}`)]
  found.sort((a, b) => a.slice(15).localeCompare(b.slice(15)))
  return [...found.slice(0, limit), ...(found.length > limit ? [`… ${found.length - limit} more`] : [])]
}

export async function run(h) {
  const quinn = await h.actor('quinn')
  const table = [['template', 'account', 'sessions', 'fills', 'equal fills', 'backtest equity', 'bot equity']]

  await h.step('sign up', async () => {
    await quinn.register({ username: 'quinn' })
  })

  for (const { template, mode, symbols, account: kind = 'cash' } of CASES) {
    const title = `${template} on a ${kind} account`
    let strategy = null
    let backtest = null
    let result = null
    let account = null
    let bot = null

    await h.step(`${title}: backtest`, async () => {
      strategy = await quinn.call('POST', '/strategies', { template, name: title })
      checkEqual(strategy.spec.mode, mode, 'mode of the template')
      const config = { symbols, start: FIRST_BAR, end: LAST_BAR, initial_capital: STARTING_CASH, account_kind: kind, benchmark: 'SYN-MKTX', settings: SETTINGS, data_mode: 'synthetic' }
      const { id } = await quinn.call('POST', '/backtests', { strategy_id: strategy.id, version: strategy.version, config })
      backtest = await until(
        async () => {
          const row = await quinn.get(`/backtests/${id}`)
          return ['done', 'failed', 'canceled'].includes(row.status) ? row : null
        },
        `backtest ${id}`,
        { timeoutMs: 90_000 },
      )
      checkEqual(backtest.status, 'done', `status of the backtest (${backtest.error})`)
      result = await quinn.get(`/backtests/${id}/artifacts`, { parts: 'fills,equity' })
      check(result.fills.length >= 20, `only ${result.fills.length} fills: too few to compare anything`)
      checkEqual(dayOf(result.equity.t[0]), FIRST_BAR, 'first session of the backtest')
      checkEqual(dayOf(result.equity.t.at(-1)), LAST_BAR, 'last session of the backtest')
    })

    await h.step(`${title}: the same version as a bot, step by step`, async () => {
      let world = await quinn.call('POST', '/worlds', { name: title, start: WORLD_START, data_mode: 'synthetic' })
      checkEqual(world.last_session, WORLD_START, 'first session of the world')
      account = await quinn.call('POST', '/accounts', { name: title, world_id: world.id, kind, starting_cash: STARTING_CASH, settings: SETTINGS })
      bot = await quinn.call('POST', '/deployments', { name: title, strategy_id: strategy.id, version: strategy.version, account_id: account.id, symbols })
      while (world.last_session < LAST_BAR) {
        const left = result.equity.t.filter((t) => dayOf(t) > world.last_session).length
        // One request lasts as long as its sessions: few of them stay below its time limit on a busy machine, too.
        world = await quinn.stepWorld(world.id, Math.min(left, 20))
      }
      checkEqual(world.last_session, LAST_BAR, 'last session of the world')
      const runs = await quinn.list(`/deployments/${bot.id}/runs`)
      const missing = result.equity.t.filter((t) => !runs.some((item) => Date.parse(item.world_ts) === t * 1000))
      checkEqual(missing.map(dayOf).join(), '', 'sessions without a run of the bot')
      const odd = runs.filter((item) => item.status !== 'done')
      checkEqual(odd.map((item) => `${item.world_ts} ${item.status}: ${item.log}`).join('; '), '', 'runs that did not complete')
    })

    await h.step(`${title}: the same trades and the same equity`, async () => {
      const fills = await quinn.list(`/accounts/${account.id}/fills`)
      const fromBot = fills.map((fill) => line(fill.market_ts.slice(0, 10), fill.symbol, fill.side, fill.qty, fill.price, fill.commission)).sort()
      const fromBacktest = result.fills.map((fill) => line(dayOf(fill.t), fill.symbol, fill.side, fill.qty, fill.price, fill.commission)).sort()
      const { points } = await quinn.get(`/accounts/${account.id}/equity`, { range: 'all' })
      const closing = new Map(points.filter((point) => point.kind === 'eod').map((point) => [point.ts.slice(0, 10), point.equity]))
      const detail = await quinn.get(`/accounts/${account.id}`)
      const inBot = new Set(fromBot)
      const equal = fromBacktest.filter((item) => inBot.has(item)).length
      table.push([template, kind, String(result.equity.t.length), String(fromBacktest.length), String(equal), backtest.metrics.end_equity.toFixed(2), detail.equity])
      check(fromBot.join('\n') === fromBacktest.join('\n'), `the trades differ (${fromBacktest.length} in the backtest, ${fromBot.length} by the bot):\n${differences(fromBacktest, fromBot).join('\n')}`)
      const apart = result.equity.t.map((t, index) => [dayOf(t), result.equity.equity[index], closing.get(dayOf(t))]).filter(([, expected, actual]) => actual === undefined || Math.abs(expected - actual) > 0.005)
      check(apart.length === 0, `closing equity differs on ${apart.length} sessions, first: ${apart.slice(0, 3).map(([day, expected, actual]) => `${day} backtest ${expected}, bot ${actual}`).join('; ')}`)
      checkEqual(detail.equity, backtest.metrics.end_equity.toFixed(2), 'final equity')
    })
  }

  const widths = table[0].map((_, column) => Math.max(...table.map((row) => row[column].length)))
  for (const row of table) h.log(`       ${row.map((cell, column) => (column < 2 ? cell.padEnd(widths[column]) : cell.padStart(widths[column]))).join('  ')}`)
}
