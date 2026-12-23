// The quant workbench in the browser: a strategy from a template to a trading bot. What a page shows is
// compared with the numbers the API reports.

import { check, checkEqual, money, until } from '../harness.mjs'

const SYMBOLS = ['SYN-ALFA', 'SYN-BANK', 'SYN-PAYS', 'SYN-AERO']
/** Enough work for a run that lasts until it is canceled: thirty symbols ranked every day for 27 years. */
const MANY_SYMBOLS = 'ALFA BYTE CHIP CLOU QBIT HELX MEDI VITA BANK INSU PAYS LEND AUTO SHOP TRVL GAME FOOD BREW HOME AERO RAIL MACH OILX SOLR PIPE GRID AQUA STEL CHEM REIT'.split(' ').map((code) => `SYN-${code}`)
const TEST = { start: '2020-01-02', end: '2023-12-29', benchmark: 'SYN-MKTX' }
const WORLD_START = '2022-01-03'
const FINISHED = ['done', 'failed', 'canceled']
/** Everything the gallery may tell about a shared strategy. */
const GALLERY_FIELDS = ['author', 'description', 'id', 'name', 'spec', 'tags', 'updated_at', 'version']

const dayOf = (epochSeconds) => new Date(epochSeconds * 1000).toISOString().slice(0, 10)

/** A strategy document as text; a stored one leaves out the fields that are not set. */
const specText = (spec) => JSON.stringify(spec, (_, value) => value ?? undefined)

/** A session as a page writes it, for example "Feb 15, 2022". */
const sessionText = (day) => new Date(day).toLocaleDateString('en-US', { timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric' })

/** A figure as a page writes it (arrow, sign, currency, grouping, percent sign) as a number. */
function shown(text) {
  const match = /([−-])?\$?([\d,]+(?:\.\d+)?)/.exec(text)
  check(match, `no figure in "${text}"`)
  const value = Number(match[2].replaceAll(',', ''))
  return match[1] ? -value : value
}

/** `text` shows `value` (a fraction when the text is a percentage), rounded to `decimals` places. */
function checkFigure(text, value, decimals, what) {
  if (value === null || value === undefined) return checkEqual(text.trim(), '—', what)
  const wanted = text.includes('%') ? value * 100 : value
  check(Math.abs(shown(text) - wanted) <= 0.5 * 10 ** -decimals + 1e-7, `${what}: the page shows "${text.trim()}", the API says ${wanted}`)
}

/** The label of a metric on the result page, its key in the API and the decimals it is shown with. */
const METRICS = [
  ['Total return', 'total_return', 2],
  ['CAGR', 'cagr', 2],
  ['Sharpe ratio', 'sharpe', 2],
  ['Sortino ratio', 'sortino', 2],
  ['Max drawdown', 'max_drawdown', 2],
  ['Volatility', 'volatility', 2],
  ['Win rate', 'win_rate', 2],
  ['Trades', 'trades', 0],
  ['Final equity', 'end_equity', 2],
  ['Calmar ratio', 'calmar', 2],
  ['Longest drawdown', 'max_drawdown_days', 0],
  ['Exposure', 'exposure', 2],
  ['Turnover', 'turnover', 2],
  ['Fees', 'fees', 2],
  ['Dividends', 'dividends', 2],
  ['Financing', 'financing', 2],
  ['Profit factor', 'profit_factor', 2],
  ['Payoff ratio', 'payoff_ratio', 2],
  ['Expectancy', 'expectancy', 2],
  ['Average win', 'avg_win', 2],
  ['Average loss', 'avg_loss', 2],
  ['Average holding', 'avg_bars_held', 1],
  ['Best trade', 'best_trade', 2],
  ['Worst trade', 'worst_trade', 2],
  ['Benchmark return', 'benchmark_return', 2],
  ['Excess return', 'excess_return', 2],
  ['Alpha', 'alpha', 2],
  ['Beta', 'beta', 2],
  ['Correlation', 'correlation', 2],
  ['Tracking error', 'tracking_error', 2],
  ['Information ratio', 'information_ratio', 2],
  ['Probabilistic Sharpe', 'psr', 1],
  ['Deflated Sharpe', 'deflated_sharpe', 1],
]

export async function run(h) {
  const quentin = await h.actor('quentin')
  const page = quentin.page
  const main = page.getByRole('navigation', { name: 'Main' })
  const validation = page.getByRole('region', { name: 'Validation', exact: true })
  const json = page.getByRole('textbox', { name: 'Strategy JSON' })
  const dialog = page.getByRole('dialog')
  const toast = (text) => page.getByRole('region', { name: /Notifications/ }).getByText(text)
  const field = (path) => page.locator(`[data-spec-path="${path}"]`)
  const view = (name) => page.getByRole('tab', { name, exact: true }).click()
  const more = async (item) => {
    await page.getByRole('button', { name: 'More actions' }).click()
    await page.getByRole('menuitem', { name: item }).click()
  }
  /** The text of every body cell of a table, row by row. */
  const cells = (table) => table.locator('tbody tr').evaluateAll((rows) => rows.map((row) => [...row.cells].map((cell) => cell.innerText.trim())))
  const headings = (table) => table.locator('thead th').evaluateAll((items) => items.map((item) => item.innerText.trim()))
  const finished = (path, timeoutMs = 120_000) =>
    until(
      async () => {
        const row = await quentin.get(path)
        return FINISHED.includes(row.status) ? row : null
      },
      `${path} to finish`,
      { timeoutMs },
    )
  const idInAddress = () => Number(new URL(page.url()).pathname.split('/').at(-1))

  let strategy = null
  let backtest = null
  let world = null
  let account = null
  let bot = null
  const refreshStrategy = async () => (strategy = await quentin.get(`/strategies/${strategy.id}`))
  const accountPath = (path = '') => `/accounts/${account.id}${path}`

  const saveVersion = async (note) => {
    await page.getByRole('button', { name: 'Save new version' }).click()
    await dialog.getByLabel(/What changed/).fill(note)
    await dialog.getByRole('button', { name: 'Save version' }).click()
  }

  await h.step('a strategy from a template', async () => {
    await quentin.register({ username: 'quentin', displayName: 'Quentin Quant' })
    // West of UTC, where a session shown as an instant would fall on the day before.
    await quentin.call('PATCH', '/auth/me', { settings: { timezone: 'America/New_York' } })
    await page.reload()
    await main.getByRole('link', { name: 'Strategies' }).click()
    await page.getByText('No strategies yet').waitFor()
    await page.getByRole('tab', { name: 'Templates' }).click()
    const templates = await quentin.get('/quant/templates')
    await page.getByRole('list', { name: 'Templates' }).waitFor()
    checkEqual(await page.getByRole('list', { name: 'Templates' }).getByRole('listitem').count(), templates.length, 'templates on the page')
    await quentin.shot('templates')
    await page.getByRole('button', { name: 'Use template RSI mean reversion' }).click()
    await page.waitForURL(/\/strategies\/\d+$/)
    await validation.getByText(/^Valid/).first().waitFor()
    strategy = await quentin.get(`/strategies/${idInAddress()}`)
    checkEqual(strategy.version, 1, 'version of the new strategy')
    checkEqual(specText(strategy.spec), specText(templates.find((item) => item.key === 'rsi_mean_reversion').spec), 'the spec of the new strategy against its template')
    await quentin.shot('editor-form')
    await quentin.checkLayout('the strategy editor')
  })

  await h.step('the form view and the JSON view stay in step', async () => {
    const universe = page.getByRole('list', { name: 'Universe symbols' })
    for (const symbol of strategy.spec.universe) await universe.getByRole('button', { name: `Remove ${symbol}`, exact: true }).click()
    for (const symbol of SYMBOLS) {
      await field('$.universe').getByRole('combobox').fill(symbol)
      await page.getByRole('option', { name: new RegExp(symbol) }).first().click()
      await universe.getByText(symbol, { exact: true }).waitFor()
    }
    await field('$.params.oversold.value').getByRole('textbox').fill('30')
    await view('JSON')
    const document = JSON.parse(await json.inputValue())
    checkEqual(document.universe.join(), SYMBOLS.join(), 'the universe in the JSON view')
    checkEqual(document.params.oversold.value, 30, 'the parameter edited in the form, in the JSON view')

    document.risk.stop_loss_pct = 0.06
    document.signals.long_exit = 'rsi_value > exit_level or close < trend_ma * 0.9'
    await json.fill(JSON.stringify(document, null, 2))
    await quentin.shot('editor-json')
    await view('Form')
    checkEqual(await field('$.risk.stop_loss_pct').getByRole('textbox').inputValue(), '6', 'the stop loss edited as JSON, in percent in the form')
    checkEqual(await field('$.signals.long_exit').getByRole('textbox').inputValue(), document.signals.long_exit, 'the exit rule edited as JSON, in the form')

    // Text that does not parse freezes the form at the last good document.
    await view('JSON')
    const good = await json.inputValue()
    await json.fill(good.slice(0, -2))
    await validation.getByText('JSON does not parse').waitFor()
    await view('Form')
    await page.getByText('The JSON text has a syntax error').waitFor()
    checkEqual(await field('$.risk.stop_loss_pct').getByRole('textbox').isDisabled(), true, 'the form is read-only while the text does not parse')
    await view('JSON')
    await json.fill(good)
    await view('Form')
    await validation.getByText(/^Valid/).first().waitFor()
  })

  await h.step('a mistake is reported at its field and refused by the server', async () => {
    const entry = field('$.signals.long_entry')
    const good = await entry.getByRole('textbox').inputValue()
    await entry.getByRole('textbox').fill('rsi_valu < oversold')
    await validation.getByText(/^1 error$/).waitFor()
    await entry.getByRole('alert').filter({ hasText: 'rsi_valu' }).waitFor()
    checkEqual(await page.locator('[data-spec-path]').getByRole('alert').count(), 1, 'fields with an error')
    const { issues } = await quentin.call('POST', '/quant/validate', { spec: { ...strategy.spec, signals: { ...strategy.spec.signals, long_entry: 'rsi_valu < oversold' } } })
    const [problem] = issues.filter((issue) => issue.level === 'error')
    checkEqual(problem.path, '$.signals.long_entry', 'the path the validator reports')
    checkEqual((await entry.getByRole('alert').innerText()).trim(), problem.message, 'the message at the field')
    await quentin.shot('editor-error')
    await page.getByRole('heading', { level: 1 }).click()
    await validation.getByRole('button', { name: /^Go to/ }).click()
    await until(() => entry.getByRole('textbox').evaluate((element) => element === element.ownerDocument.activeElement), 'the focus on the field with the error')

    await quentin.expectingStatus(422, `/strategies/${strategy.id}`, async () => {
      await saveVersion('Does not work')
      await page.getByText('The strategy was not saved').waitFor()
    })
    checkEqual((await refreshStrategy()).version, 1, 'version after a refused save')
    await entry.getByRole('textbox').fill(good)
    await validation.getByText(/^Valid/).first().waitFor()
  })

  await h.step('versions, history and a fork', async () => {
    await saveVersion('Synthetic universe')
    await toast('Saved as version 2').waitFor()
    await refreshStrategy()
    checkEqual(strategy.version, 2, 'version after saving')
    checkEqual(strategy.spec.universe.join(), SYMBOLS.join(), 'the stored universe')
    checkEqual(strategy.spec.risk.stop_loss_pct, 0.06, 'the stored stop loss')
    await more('Version history')
    const versions = page.getByRole('list', { name: 'Versions' }).getByRole('listitem')
    await versions.first().waitFor()
    checkEqual(await versions.count(), 2, 'versions in the history')
    await versions.first().getByText('Synthetic universe').waitFor()
    await versions.first().getByText('Current', { exact: true }).waitFor()
    await quentin.shot('version-history')
    // An earlier version can be brought back into the editor without changing what is stored.
    await page.getByRole('button', { name: 'Load version 1 into the editor' }).click()
    await page.getByText('Unsaved changes').waitFor()
    checkEqual(await field('$.risk.stop_loss_pct').getByRole('textbox').inputValue(), '8', 'the stop loss of version 1')
    checkEqual((await quentin.get(`/strategies/${strategy.id}`)).version, 2, 'version while version 1 is only loaded')
    await page.reload()
    await validation.getByText(/^Valid/).first().waitFor()
    checkEqual(await field('$.risk.stop_loss_pct').getByRole('textbox').inputValue(), '6', 'the stop loss after a reload')

    await more('Fork')
    await until(() => idInAddress() !== strategy.id, 'the page of the fork')
    const fork = await quentin.get(`/strategies/${idInAddress()}`)
    checkEqual(fork.forked_from_id, strategy.id, 'the origin of the fork')
    checkEqual(fork.version, 1, 'version of the fork')
    checkEqual(JSON.stringify(fork.spec.signals), JSON.stringify(strategy.spec.signals), 'the rules of the fork')
    checkEqual((await quentin.list('/strategies')).length, 2, 'strategies in the library')
  })

  await h.step('the public gallery shows a second user the reduced projection only', async () => {
    const rosa = await h.actor('rosa', { colorScheme: 'dark' })
    await rosa.register({ username: 'rosa', displayName: 'Rosa Reader' })
    checkEqual((await rosa.list('/strategies/public')).length, 0, 'shared strategies before publishing')
    checkEqual((await rosa.api('GET', `/strategies/${strategy.id}`)).status, 404, 'a private strategy of somebody else')

    await quentin.goto(`/strategies/${strategy.id}`)
    await more('Strategy settings')
    await dialog.getByLabel('Library name').fill('Dip buyer')
    await dialog.getByLabel('Tags').fill('mean-reversion, demo')
    await dialog.getByRole('checkbox', { name: /Share in the public gallery/ }).click()
    await quentin.shot('strategy-settings')
    await dialog.getByRole('button', { name: 'Save settings' }).click()
    await page.getByText('Public', { exact: true }).waitFor()

    const reader = rosa.page
    await rosa.goto('/strategies?tab=gallery')
    const row = reader.getByRole('table', { name: 'Public gallery' }).getByRole('row', { name: /Dip buyer/ })
    await row.getByText('Quentin Quant').waitFor()
    await rosa.shot('gallery')
    const [entry, ...others] = await rosa.list('/strategies/public')
    checkEqual(others.length, 0, 'other strategies in the gallery')
    checkEqual(Object.keys(entry).sort().join(), GALLERY_FIELDS.join(), 'fields of a gallery entry')
    checkEqual(JSON.stringify(entry).includes('quentin'), false, 'the user name of the author in the gallery entry')
    checkEqual((await rosa.api('GET', `/strategies/${strategy.id}`)).status, 404, 'the full record of a shared strategy')
    checkEqual((await rosa.api('GET', `/strategies/${strategy.id}/versions`)).status, 404, 'the history of a shared strategy')
    checkEqual((await rosa.api('PATCH', `/strategies/${strategy.id}`, { name: 'Mine now' })).status, 404, 'changing a shared strategy')

    await row.getByRole('button', { name: /actions/i }).click()
    await reader.getByRole('menuitem', { name: 'Preview' }).click()
    await reader.getByRole('dialog').getByText('rsi_value').first().waitFor()
    await rosa.shot('gallery-preview')
    await reader.getByRole('dialog').getByRole('button', { name: 'Fork into my library' }).click()
    await reader.waitForURL(/\/strategies\/\d+$/)
    const [copy] = await rosa.list('/strategies')
    checkEqual(copy.visibility, 'private', 'visibility of the copy')
    checkEqual(JSON.stringify(copy.spec), JSON.stringify(entry.spec), 'the copied rules')
  })

  await h.step('run a backtest from the form', async () => {
    await quentin.goto(`/strategies/${strategy.id}`)
    await page.getByRole('link', { name: 'Run backtest' }).click()
    await page.getByRole('list', { name: 'Symbols to test' }).getByText(SYMBOLS[0]).waitFor()
    await page.getByLabel('Name of this run').fill('Four years of dips')
    await page.getByLabel(/^Start\b/).fill(TEST.start)
    await page.getByLabel(/^End\b/).fill(TEST.end)
    await page.getByLabel('Benchmark').fill(TEST.benchmark)
    await page.getByRole('switch', { name: /Customize costs and rules/ }).click()
    await page.getByLabel('Commission', { exact: true }).selectOption('per_share')
    await page.getByLabel('Per share', { exact: true }).fill('0.01')
    await quentin.shot('backtest-form')
    await quentin.checkLayout('the backtest form')
    await page.getByRole('button', { name: 'Run backtest' }).click()
    await page.waitForURL(/\/backtests\/\d+$/)
    backtest = await finished(`/backtests/${idInAddress()}`)
    checkEqual(backtest.status, 'done', `status of the backtest (${backtest.error})`)
    checkEqual(backtest.config.symbols.join(), SYMBOLS.join(), 'symbols of the run')
    checkEqual(backtest.config.settings.commission.kind, 'per_share', 'commission of the run')
    checkEqual(backtest.strategy_version, 2, 'version of the run')
    check(backtest.metrics.trades >= 10 && backtest.metrics.fees > 0, `the run has too little to check (${backtest.metrics.trades} trades, fees ${backtest.metrics.fees})`)
    await page.getByRole('region', { name: 'Key metrics' }).waitFor({ timeout: 30_000 })
  })

  await h.step('the result page shows the API’s numbers: metrics, equity, drawdown, months', async () => {
    const { equity, monthly_returns: months } = await quentin.get(`/backtests/${backtest.id}/artifacts`, { parts: 'equity,monthly_returns' })
    const region = page.getByRole('region', { name: 'Key metrics' })
    for (const [label, key, decimals] of METRICS) {
      check(key in backtest.metrics, `the API reports no metric "${key}"`)
      const name = region.getByRole('button', { name: new RegExp(`^${label}: `) })
      checkEqual(await name.count(), 1, `places that show "${label}"`)
      // The figure follows its label: in a tile, or as the description of a term.
      const text = await name.evaluate((button) => (button.closest('dt') ?? button.closest('div')).nextElementSibling.innerText)
      checkFigure(text, backtest.metrics[key], decimals, label)
    }
    check(Math.abs(equity.equity.at(-1) - backtest.metrics.end_equity) < 0.01, `the equity curve ends at ${equity.equity.at(-1)}, the final equity is ${backtest.metrics.end_equity}`)

    // The data table of a chart holds the numbers behind the drawing.
    const curve = page.getByRole('figure', { name: /Equity versus benchmark/ })
    await curve.locator('canvas').first().waitFor()
    checkEqual((await curve.getByRole('list', { name: 'Legend' }).getByRole('listitem').allInnerTexts()).join(), `Strategy,Benchmark (${TEST.benchmark})`, 'legend of the equity chart')
    const drawdown = page.getByRole('figure', { name: /^Drawdown/ })
    await drawdown.locator('canvas').first().waitFor()
    await page.getByRole('table', { name: 'Trades' }).waitFor()
    await quentin.shot('backtest-result')
    await quentin.checkLayout('the backtest result')
    /** The rows of a chart's data table, oldest first; the table keeps the latest days of a long series. */
    const rowsOf = async (figure) => {
      await figure.getByRole('button', { name: 'Show data table' }).click()
      const rows = await cells(figure.getByRole('table'))
      await figure.getByRole('button', { name: 'Show chart' }).click()
      check(rows.length > 100, `the data table has only ${rows.length} rows`)
      const newestFirst = Date.parse(rows[0][0]) > Date.parse(rows.at(-1)[0])
      return newestFirst ? rows.reverse() : rows
    }
    const indexed = (values) => values.map((value) => (100 * value) / values[0])
    const compare = (rows, column, values, what) =>
      rows.forEach((row, position) => {
        const index = values.length - rows.length + position
        checkFigure(row[column], values[index], 1, `${what} on ${dayOf(equity.t[index])}`)
      })
    const curveRows = await rowsOf(curve)
    compare(curveRows, 1, indexed(equity.equity), 'indexed equity')
    compare(curveRows, 2, indexed(equity.benchmark), 'indexed benchmark')
    let peak = 0
    const declines = equity.equity.map((value) => value / (peak = Math.max(peak, value)) - 1)
    compare(await rowsOf(drawdown), 1, declines, 'drawdown')

    const heat = page.getByRole('figure', { name: /Monthly returns/ })
    const grid = heat.getByRole('grid')
    let compared = 0
    for (const row of months) {
      const values = await grid.getByRole('gridcell', { name: new RegExp(`^Year ${row.year}, `) }).evaluateAll((items) => items.map((item) => item.getAttribute('aria-label').split(': ').at(-1)))
      checkEqual(values.length, 12, `months of ${row.year}`)
      values.forEach((text, month) => {
        const value = row.months[month] ?? null
        if (value === null) return checkEqual(text, 'no data', `month ${month + 1} of ${row.year}`)
        compared += 1
        return checkFigure(text, value, 1, `return of month ${month + 1} of ${row.year}`)
      })
    }
    checkEqual(compared, 48, 'months with a return in four years')
    // The months of a year compound to the year, and the years to the total return.
    const total = months.reduce((growth, row) => growth * (1 + row.total), 1) - 1
    check(Math.abs(total - backtest.metrics.total_return) < 1e-4, `the years compound to ${total}, the total return is ${backtest.metrics.total_return}`)
  })

  await h.step('the result page shows the API’s numbers: trades, contribution, warnings', async () => {
    const { trades, per_symbol: rows, warnings } = await quentin.get(`/backtests/${backtest.id}/artifacts`, { parts: 'trades,per_symbol,warnings' })
    checkEqual(trades.filter((trade) => !trade.open).length, backtest.metrics.trades, 'closed trades against the metric')
    const table = page.getByRole('table', { name: 'Trades' })
    const names = (await headings(table)).map((text) => text.split('\n')[0].split(',')[0])
    const column = (name) => {
      check(names.includes(name), `the trades table has no column "${name}" (${names.join(', ')})`)
      return names.indexOf(name)
    }
    const listed = trades.toSorted((a, b) => a.entry_t - b.entry_t).slice(0, 25)
    const body = await cells(table)
    checkEqual(body.length, listed.length, 'trades on the first page')
    // Trades entered on one day may come in any order: compare per symbol and day.
    for (const row of body) {
      const trade = listed.find((item) => item.symbol === row[column('Symbol')] && sessionText(dayOf(item.entry_t)) === row[column('Entry')])
      check(trade, `the page lists a trade the API does not have: ${row.join(' | ')}`)
      const what = `trade in ${trade.symbol} of ${dayOf(trade.entry_t)}`
      checkFigure(row[column('Entry price')], trade.entry_price, 2, `entry price of the ${what}`)
      checkFigure(row[column('Exit price')], trade.exit_price, 2, `exit price of the ${what}`)
      checkFigure(row[column('Profit / loss')], trade.pnl, 2, `result of the ${what}`)
      checkFigure(row[column('Return')], trade.return, 2, `return of the ${what}`)
      checkEqual(row[column('Exit')], trade.open ? 'Open' : sessionText(dayOf(trade.exit_t)), `exit of the ${what}`)
    }

    const statistics = await cells(page.getByRole('table', { name: 'Statistics per symbol' }))
    const bars = await cells(page.getByRole('table', { name: 'Contribution to the total return per symbol' }))
    checkEqual(statistics.length, SYMBOLS.length, 'symbols in the contribution table')
    for (const row of rows) {
      const figures = statistics.find(([symbol]) => symbol === row.symbol)
      checkFigure(figures[1], row.trades, 0, `trades of ${row.symbol}`)
      checkFigure(figures[3], row.pnl, 2, `result of ${row.symbol}`)
      checkFigure(bars.find(([symbol]) => symbol === row.symbol).at(-1), row.contribution, 2, `contribution of ${row.symbol}`)
    }
    const contribution = rows.reduce((sum, row) => sum + row.contribution, 0)
    check(Math.abs(contribution - backtest.metrics.total_return) < 1e-4, `the contributions add up to ${contribution}, the total return is ${backtest.metrics.total_return}`)

    const notes = page.getByRole('region', { name: 'Warnings' })
    const text = await notes.innerText()
    check(warnings.length > 0, 'the run on generated data carries no warning')
    for (const warning of warnings) check(text.includes(warning), `the page does not show the warning "${warning}"`)
    check(warnings.some((warning) => warning.includes('synthetic')), 'no warning says that the prices are generated')
  })

  await h.step('cancel a long backtest', async () => {
    const spec = {
      schema_version: 1,
      name: 'Long run',
      mode: 'rebalance',
      universe: MANY_SYMBOLS,
      rebalance: { schedule: 'daily', rank_by: 'roc(close, 20)', top_n: 15, weighting: 'inverse_volatility' },
    }
    const long = await quentin.call('POST', '/strategies', { spec })
    const { id } = await quentin.call('POST', '/backtests', { strategy_id: long.id, config: { start: '1998-01-02', end: '2024-12-31', benchmark: null } })
    await quentin.goto(`/backtests/${id}`)
    await page.getByRole('progressbar', { name: 'Backtest progress' }).waitFor()
    await until(async () => (await quentin.get(`/backtests/${id}`)).status === 'running', 'the long backtest to run', { timeoutMs: 60_000 })
    await quentin.shot('backtest-running')
    await page.getByRole('button', { name: 'Cancel run' }).click()
    const canceled = await finished(`/backtests/${id}`, 30_000)
    checkEqual(canceled.status, 'canceled', 'status of the canceled backtest')
    checkEqual(Object.keys(canceled.metrics).length, 0, 'metrics of a canceled backtest')
    await page.getByText('Backtest canceled').waitFor()
    await page.getByText(MANY_SYMBOLS.join(', ')).waitFor()
    checkEqual(await page.getByRole('button', { name: 'Cancel run' }).count(), 0, '"Cancel run" buttons after the cancellation')
    await quentin.shot('backtest-canceled')
    // The worker is free again: a short run finishes.
    const next = await quentin.call('POST', '/backtests', { strategy_id: strategy.id, config: { start: '2023-01-03', end: '2023-06-30', benchmark: null } })
    checkEqual((await finished(`/backtests/${next.id}`, 60_000)).status, 'done', 'status of the backtest after the canceled one')
  })

  await h.step('an optimization: in sample against out of sample, applied as a new version', async () => {
    await quentin.goto(`/backtests/${backtest.id}`)
    await more('Optimize parameters')
    const ranges = page.getByRole('list', { name: 'Parameter ranges' })
    await ranges.getByRole('checkbox', { name: /rsi_len/ }).waitFor()
    await ranges.getByRole('checkbox', { name: /exit_level/ }).click()
    checkEqual(await page.getByLabel(/^Start\b/).inputValue(), TEST.start, 'the period taken over from the backtest')
    await page.getByLabel('Minimum trades').fill('5')
    await quentin.shot('optimization-form')
    await page.getByRole('button', { name: 'Run optimization' }).click()
    await page.waitForURL(/\/optimizations\/\d+$/)
    const search = await finished(`/optimizations/${idInAddress()}`, 180_000)
    checkEqual(search.status, 'done', `status of the optimization (${search.error})`)
    const { top, best_params: best } = search.summary
    checkEqual(search.trials.length, 42, 'trials of the grid (7 lengths, 6 levels)')
    checkEqual(JSON.stringify(best), JSON.stringify(top[0].params), 'the best parameters against the first candidate')

    const table = page.getByRole('table', { name: /In-sample and out-of-sample/ })
    await table.waitFor({ timeout: 30_000 })
    const body = await cells(table)
    top.forEach((trial, rank) => {
      const [, params, ...figures] = body[rank]
      const label = Object.entries(trial.params).map(([name, value]) => `${name} = ${value}`).join(', ')
      check(params.startsWith(label), `candidate ${rank + 1}: the page shows "${params}", the API says "${label}"`)
      for (const [sample, offset] of [['in_sample', 0], ['out_of_sample', 4]]) {
        const what = `${sample} of candidate ${rank + 1}`
        checkFigure(figures[offset], trial[sample].total_return, 2, `return, ${what}`)
        checkFigure(figures[offset + 1], trial[sample].sharpe, 2, `Sharpe, ${what}`)
        checkFigure(figures[offset + 2], trial[sample].max_drawdown, 2, `drawdown, ${what}`)
        checkFigure(figures[offset + 3], trial[sample].trades, 0, `trades, ${what}`)
      }
    })
    check(search.summary.in_sample[1] < search.summary.out_of_sample[0], 'the two samples overlap')
    const warnings = search.summary.warnings
    if (warnings.length > 0) checkEqual((await page.getByRole('list', { name: 'Optimization warnings' }).getByRole('listitem').allInnerTexts()).join('|'), warnings.join('|'), 'overfitting warnings')
    await quentin.shot('optimization-result')
    const size = page.viewportSize()
    await page.setViewportSize({ width: 1280, height: size.height })
    await quentin.checkLayout('the optimization result')
    await page.setViewportSize({ width: 390, height: size.height })
    const [apply, frame] = await Promise.all([table.getByRole('button', { name: /^Apply / }).first().boundingBox(), table.locator('..').boundingBox()])
    check(apply.x >= frame.x && apply.x + apply.width <= frame.x + frame.width, 'the Apply button is outside the visible part of the table on a phone')
    await page.setViewportSize(size)

    // The second candidate, not the preselected best one.
    checkEqual((await refreshStrategy()).version, 2, 'version before applying: the search changes nothing by itself')
    await table.getByRole('button', { name: /^Apply / }).nth(1).click()
    await quentin.shot('optimization-apply')
    await dialog.getByRole('button', { name: 'Create new version' }).click()
    await toast(/Saved as version 3/).waitFor()
    await refreshStrategy()
    checkEqual(strategy.version, 3, 'version after applying')
    for (const [name, value] of Object.entries(top[1].params)) checkEqual(strategy.spec.params[name].value, value, `${name} of version 3`)
    checkEqual((await quentin.list(`/strategies/${strategy.id}/versions`))[0].source, 'optimizer', 'source of version 3')
  })

  await h.step('a walk-forward analysis: windows counted in the form, the report against the API', async () => {
    await quentin.goto(`/backtests/${backtest.id}`)
    await more('Optimize parameters')
    const ranges = page.getByRole('list', { name: 'Parameter ranges' })
    await ranges.getByRole('checkbox', { name: /rsi_len/ }).waitFor()
    await ranges.getByRole('checkbox', { name: /exit_level/ }).click()
    await ranges.getByRole('checkbox', { name: /oversold/ }).click()
    await page.getByLabel('Minimum trades').fill('2')
    await page.getByRole('radio', { name: /Walk-forward analysis/ }).click()
    const size = page.getByRole('status', { name: 'Size of the analysis' })
    await page.getByLabel('Training part').fill('900')
    await page.getByLabel('Test part').fill('250')
    await size.getByText('The period is too short').waitFor()
    await page.getByLabel('Training part').fill('252')
    await page.getByLabel('Test part').fill('126')
    await size.getByText('6 windows').waitFor()
    checkEqual((await size.innerText()).trim(), '6 windows in 1,006 sessions, 7 parameter sets each: 42 backtests of at most 5,000.', 'the size of the analysis')
    await quentin.shot('walk-forward-form')
    await quentin.checkLayout('the form of a walk-forward analysis')
    await page.getByRole('button', { name: 'Run optimization' }).click()
    await page.waitForURL(/\/optimizations\/\d+$/)
    const analysis = await finished(`/optimizations/${idInAddress()}`, 180_000)
    checkEqual(analysis.status, 'done', `status of the analysis (${analysis.error})`)
    const { walk_forward: report, summary } = analysis
    const figures = summary.walk_forward
    checkEqual(report.windows.length, 6, 'windows of the report')

    const table = page.getByRole('table', { name: 'Windows of the walk-forward analysis' })
    await table.waitFor({ timeout: 30_000 })
    const label = (params) => Object.entries(params).map(([name, value]) => `${name} = ${value}`).join(', ')
    const rows = await cells(table)
    checkEqual(rows.length, 6, 'rows of the table of windows')
    report.windows.forEach((item, index) => {
      const [, training, test, params, inObjective, outObjective, inReturn, outReturn, benchmark, trades] = rows[index]
      const what = `window ${index + 1}`
      checkEqual(training, `${sessionText(item.train_start)} to ${sessionText(item.train_end)}`, `training part of ${what}`)
      check(test.startsWith(`${sessionText(item.test_start)} to ${sessionText(item.test_end)}`), `test part of ${what}: "${test}"`)
      check(params.startsWith(item.params ? label(item.params) : 'In cash'), `parameters of ${what}: "${params}"`)
      checkFigure(inObjective, item.in_sample_objective, 2, `training objective of ${what}`)
      checkFigure(outObjective, item.out_of_sample_objective, 2, `test objective of ${what}`)
      checkFigure(inReturn, item.in_sample?.total_return, 2, `training return of ${what}`)
      checkFigure(outReturn, item.out_of_sample.total_return, 2, `test return of ${what}`)
      checkFigure(benchmark, item.benchmark_return, 2, `benchmark of ${what}`)
      checkFigure(trades, item.out_of_sample.trades, 0, `trades of ${what}`)
      if (index > 0) check(report.windows[index - 1].test_end < item.test_start, `${what} overlaps the one before`)
    })
    const grown = report.windows.reduce((level, item) => level * (1 + item.out_of_sample.total_return), 1)
    check(Math.abs(grown - 1 - figures.total_return) < 1e-4, `the windows grow to ${grown}, the curve returns ${figures.total_return}`)

    // Each tile starts with its label; the figure follows it.
    const tiles = (await page.getByRole('region', { name: 'Key figures' }).locator(':scope > div').allInnerTexts()).map((text) => text.split('\n').map((line) => line.trim()).filter(Boolean))
    const tile = (name) => tiles.find(([first]) => first === name)?.slice(1).join(' ') ?? ''
    checkFigure(tile('Walk-forward efficiency'), figures.efficiency, 0, 'efficiency')
    checkFigure(tile('Return a year, unseen data'), figures.out_of_sample_annual_return, 2, 'yearly return on unseen data')
    checkFigure(tile('Total return, unseen data'), figures.total_return, 2, 'total return on unseen data')
    checkFigure(tile('Stability of the parameters'), figures.stability, 0, 'stability')
    checkFigure(tile('Closed trades'), figures.trades, 0, 'trades')

    const curve = page.getByRole('figure', { name: /Unseen data only/ })
    await curve.getByRole('button', { name: 'Show data table' }).click()
    const points = await cells(curve.getByRole('table'))
    const last = report.curve.equity.at(-1)
    const shownLevels = points.map(([, strategyLevel]) => shown(strategyLevel))
    check(shownLevels.some((level) => Math.abs(level - (100 * last) / report.curve.equity[0]) <= 0.05 + 1e-7), 'the end of the joined curve is not in the data table')
    await page.getByRole('figure', { name: /Path of rsi_len/ }).waitFor()
    checkEqual((await page.getByRole('list', { name: 'Optimization warnings' }).getByRole('listitem').allInnerTexts()).join('|'), summary.warnings.join('|'), 'remarks of the analysis')
    await quentin.shot('walk-forward-result')
    await quentin.checkLayout('the walk-forward report')
    checkEqual((await refreshStrategy()).version, 3, 'version after the analysis: nothing was applied')
  })

  await h.step('every report counts the tries of the strategy; deleting one does not lower the number', async () => {
    // Two finished backtests, 42 parameter sets of the search, 6 windows of 7 sets.
    checkEqual((await refreshStrategy()).tries, 86, 'tries of the strategy so far')
    const [analysis] = await quentin.list('/optimizations', { strategy_id: strategy.id })
    await quentin.call('DELETE', `/optimizations/${analysis.id}`)
    checkEqual((await refreshStrategy()).tries, 86, 'tries after deleting the walk-forward analysis')
    const again = await quentin.call('POST', '/backtests', { strategy_id: strategy.id, version: 1, config: backtest.config })
    const report = await finished(`/backtests/${again.id}`)
    checkEqual([report.tries.own, report.tries.earlier, report.tries.total].join(), '1,86,87', 'tries up to the new report')
    await quentin.goto(`/backtests/${again.id}`)
    await page.getByText('This strategy has been tried 87 times up to this report.').waitFor()
    const luck = report.tries.luck
    check(luck.lucky_sharpe > 0 && luck.spread === 'sampling', `the yardstick of a single backtest: ${JSON.stringify(luck)}`)
    const sentence = await page.getByText(/^If 87 strategies without any merit were tried/).innerText()
    check(sentence.includes(luck.lucky_sharpe.toFixed(2)) && sentence.includes(luck.sharpe.toFixed(2).replace('-', '\u2212')), `the page says "${sentence}", the API ${JSON.stringify(luck)}`)
    await page.getByText('What is counted, and what is assumed').click()
    await page.getByText(/assumes independent tries/).waitFor()
    await quentin.shot('tries')
    await quentin.checkLayout('a backtest with the count of its tries')

    // The report from before the other tries still says what was known then; a fork begins at zero.
    checkEqual((await quentin.get(`/backtests/${backtest.id}`)).tries.total, 1, 'tries up to the first report')
    const fork = await quentin.call('POST', `/strategies/${strategy.id}/fork`, {})
    checkEqual(fork.tries, 0, 'tries of a fork')
    await quentin.call('DELETE', `/strategies/${fork.id}`)
  })

  await h.step('deploy a bot on a replay account', async () => {
    world = await quentin.call('POST', '/worlds', { name: 'Bot world', start: WORLD_START, data_mode: 'synthetic' })
    account = await quentin.call('POST', '/accounts', { name: 'Bot account', world_id: world.id, starting_cash: '100000' })
    await quentin.goto(`/strategies/${strategy.id}`)
    await more('Deploy as a bot')
    await dialog.getByRole('button', { name: 'Deploy bot' }).waitFor()
    await dialog.getByLabel('Account').selectOption(String(account.id))
    await dialog.getByLabel('Bot name').fill('Dip bot')
    await quentin.shot('deploy-dialog')
    await dialog.getByRole('button', { name: 'Deploy bot' }).click()
    await page.waitForURL(/\/bots\/\d+$/)
    await page.getByText('Not evaluated yet').waitFor()
    bot = await quentin.get(`/deployments/${idInAddress()}`)
    checkEqual(bot.strategy_version, 3, 'version the bot runs')
    checkEqual(bot.status, 'active', 'status of the bot')
    checkEqual((await quentin.get(accountPath())).automation.kind, 'bot', 'automation of the account')
  })

  await h.step('stepping the world: runs, orders tagged as bot orders, positions', async () => {
    let positions = []
    let sessions = 0
    while (positions.length === 0 && sessions < 120) {
      world = await quentin.stepWorld(world.id, 1)
      sessions += 1
      positions = (await quentin.get(accountPath())).positions
    }
    check(positions.length > 0, `the bot opened no position in ${sessions} sessions`)
    const runs = await quentin.list(`/deployments/${bot.id}/runs`)
    checkEqual(runs.length, sessions, 'runs of the bot (one per session)')
    checkEqual(runs.filter((run) => run.status !== 'done').length, 0, 'runs that did not complete')
    checkEqual(runs[0].world_ts.slice(0, 10), world.last_session, 'the bar of the latest run')
    const orders = await quentin.list(accountPath('/orders'))
    check(orders.length > 0 && orders.every((order) => order.source === 'bot' && order.source_ref === `deployment:${bot.id}`), 'every order of the account comes from the bot')
    const sent = runs.find((run) => run.order_ids.length > 0)
    const order = await quentin.get(accountPath(`/orders/${sent.order_ids[0]}`))
    checkEqual(order.submitted_ts.slice(0, 10), sent.world_ts.slice(0, 10), 'the session an order was sent on')
    check(order.fills.length === 0 || order.fills[0].market_ts.slice(0, 10) > sent.world_ts.slice(0, 10), 'an order filled on the bar it was decided on')

    // The open page follows without a reload.
    const log = page.getByRole('table', { name: 'Run log' })
    const result = log.getByRole('button', { name: new RegExp(`· ${sent.order_ids.length} orders?$`) }).first()
    await result.waitFor()
    await result.click()
    await log.getByText(new RegExp(`#${sent.order_ids[0]}\\b`)).waitFor()
    // The run that sent the order can be an earlier one: the newest may still be on its way to the page.
    await until(async () => (await cells(log))[0][0] === sessionText(world.last_session), 'the newest bar in the run log')
    await quentin.shot('bot-page')
    await quentin.checkLayout('the bot page')

    await page.getByRole('button', { name: /^World: / }).click()
    await page.getByRole('menuitem', { name: 'Bot world' }).click()
    await page.getByRole('button', { name: 'Account: Bot account' }).waitFor()
    await main.getByRole('link', { name: 'Trade' }).click()
    await page.getByRole('tab', { name: 'Positions' }).click()
    const held = page.getByRole('table', { name: 'Positions' }).getByRole('row', { name: new RegExp(positions[0].symbol) })
    await held.getByText(money(positions[0].market_value)).waitFor()
    await page.getByRole('tab', { name: 'Orders' }).click()
    await page.getByRole('radiogroup', { name: 'Order status' }).getByRole('radio', { name: 'All' }).click()
    await page.getByRole('table', { name: 'Orders' }).getByRole('row', { name: `order ${order.id},` }).click({ position: { x: 20, y: 10 } })
    const drawer = page.getByRole('dialog', { name: `Order #${order.id}` })
    await drawer.getByText('Bot', { exact: true }).waitFor()
    await quentin.shot('bot-order')
    await page.keyboard.press('Escape')
  })

  await h.step('pause, resume and run now', async () => {
    await quentin.goto(`/bots/${bot.id}`)
    const count = async () => (await quentin.list(`/deployments/${bot.id}/runs`)).length
    const before = await count()
    await page.getByRole('button', { name: 'Pause' }).click()
    await page.getByText('Paused', { exact: true }).waitFor()
    checkEqual(await page.getByRole('button', { name: 'Run now' }).isDisabled(), true, '"Run now" of a paused bot')
    world = await quentin.stepWorld(world.id, 2)
    checkEqual(await count(), before, 'runs while the bot is paused')
    checkEqual((await quentin.get(accountPath())).automation, null, 'automation of the account while the bot is paused')

    await page.getByRole('button', { name: 'Resume' }).click()
    await page.getByText('Active', { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Run now' }).click()
    await toast('Bot evaluated').waitFor()
    const [latest] = await quentin.list(`/deployments/${bot.id}/runs`)
    checkEqual(await count(), before + 1, 'runs after "Run now"')
    checkEqual(latest.signals.manual, true, 'the mark of a manual run')
    checkEqual(latest.world_ts.slice(0, 10), world.last_session, 'the bar of the manual run')
    await page.getByRole('table', { name: 'Run log' }).getByText('manual').first().waitFor()
    world = await quentin.stepWorld(world.id, 1)
    checkEqual(await count(), before + 2, 'runs after the next session')
    await quentin.shot('bot-resumed')
  })

  await h.step('a second automation on the account is refused', async () => {
    // The dialog does not offer an account that already has an automation.
    await quentin.goto(`/bots?deploy=${strategy.id}`)
    const option = dialog.getByLabel('Account').locator('option', { hasText: 'Bot account' })
    await option.waitFor({ state: 'attached' })
    checkEqual(await option.isDisabled(), true, 'the account in the list of accounts is not selectable')
    await dialog.getByRole('button', { name: 'Cancel' }).click()

    // A bot that was created paused cannot start while the first one is active.
    const second = await quentin.call('POST', '/deployments', { name: 'Second bot', strategy_id: strategy.id, account_id: account.id, active: false })
    await quentin.goto(`/bots/${second.id}`)
    await quentin.expectingStatus(409, `/deployments/${second.id}`, async () => {
      await page.getByRole('button', { name: 'Resume' }).click()
      await toast('Could not change the bot').waitFor()
    })
    const refusal = await quentin.api('PATCH', `/deployments/${second.id}`, { status: 'active' })
    checkEqual(refusal.status, 409, 'status of the refused activation')
    checkEqual(refusal.body.error.code, 'automation_active', 'code of the refused activation')
    await toast(refusal.body.error.message).waitFor()
    await quentin.shot('second-bot-refused')
    checkEqual((await quentin.get(`/deployments/${second.id}`)).status, 'paused', 'status of the second bot')
    checkEqual((await quentin.get(`/deployments/${bot.id}`)).status, 'active', 'status of the first bot')
    await quentin.goto('/bots')
    await page.getByRole('table', { name: 'Bots' }).getByRole('row', { name: /Second bot/ }).waitFor()
    await quentin.shot('bots')
    await quentin.checkLayout('the list of bots')
  })
}
