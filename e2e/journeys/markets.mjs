// Markets: a screen in a replay world, checked against values worked out here from the bars the world shows,
// its result saved to a watchlist, and the administrator's page of market data sources.

import { check, checkEqual, until } from '../harness.mjs'

const START = '2024-01-02'
const AVERAGE = 20
const LOOKBACK = 60
const FILTER = `close > sma(close, ${AVERAGE})`
const RANK = `roc(close, ${LOOKBACK})`
const COLUMN = { heading: 'Volume ratio', expr: `volume / sma(volume, ${AVERAGE})` }

const mean = (values) => values.reduce((total, value) => total + value, 0) / values.length
const dayOf = (bar) => new Date(bar.t * 1000).toISOString().slice(0, 10)
/** The day that the page writes as `Mar 1, 2024`, the way the API writes it. */
const dayFrom = (text) => new Date(`${text} UTC`).toISOString().slice(0, 10)

/** The screen's filter, rank and column for the last bar of `bars`, or null when the history is too short. */
function expected(bars) {
  if (bars.length <= LOOKBACK) return null
  const last = bars.at(-1)
  const recent = bars.slice(-AVERAGE)
  return {
    passes: last.c > mean(recent.map((bar) => bar.c)),
    close: last.c,
    rank: 100 * (last.c / bars.at(-1 - LOOKBACK).c - 1),
    ratio: last.v / mean(recent.map((bar) => bar.v)),
  }
}

/** A number as the page writes it: grouping commas, a dollar sign, a real minus sign. */
const shown = (text) => Number(text.replace(/[$,]/g, '').replace('−', '-'))

export async function run(h) {
  const user = await h.actor('mara')
  const page = user.page
  const form = page.getByRole('form', { name: 'Screen' })
  const table = page.getByRole('table', { name: 'Screen result' })
  let world = null
  let universe = []
  let firstRows = []

  const barsOf = async (symbol) => (await user.get('/market/bars', { symbol, world_id: world.id, limit: 200 })).bars

  /** The visible result as text, once every history has been loaded. */
  const tableRows = async () => {
    await until(async () => (await table.count()) > 0 && !(await page.getByText(/^Loading the history of/).isVisible()), 'the complete result of the screen', { timeoutMs: 60_000 })
    const headings = (await table.locator('thead th').allTextContents()).map((text) => text.replace(/, (not )?sorted.*$/, ''))
    const column = (name) => {
      const index = headings.indexOf(name)
      check(index >= 0, `the result has no column "${name}" (${headings.join(', ')})`)
      return index
    }
    const at = { symbol: column('Symbol'), close: column('Close'), rank: column('Rank'), ratio: column(COLUMN.heading), bar: column('Bar of') }
    const rows = await table.locator('tbody tr').evaluateAll((items) => items.map((row) => [...row.cells].map((cell) => cell.textContent.trim())))
    return rows.map((cells) => ({ symbol: cells[at.symbol], close: shown(cells[at.close]), rank: shown(cells[at.rank]), ratio: shown(cells[at.ratio]), bar: dayFrom(cells[at.bar]) }))
  }

  /** Every symbol of the universe is worked out again from the bars that the world shows. */
  const checkRows = async (rows) => {
    check(rows.length >= 2, `the screen found ${rows.length} symbols; the check needs two`)
    const passing = []
    for (const symbol of universe) {
      const bars = await barsOf(symbol)
      check(bars.every((bar) => dayOf(bar) <= world.last_session), `GET /market/bars shows ${symbol} after the world's last session ${world.last_session}`)
      const values = expected(bars)
      if (!values?.passes) continue
      passing.push({ symbol, rank: values.rank })
      const row = rows.find((item) => item.symbol === symbol)
      check(row, `${symbol} satisfies "${FILTER}" but is not in the result`)
      checkEqual(row.bar, dayOf(bars.at(-1)), `the bar ${symbol} was screened on`)
      check(row.bar <= world.last_session, `${symbol} was screened on ${row.bar}, after the world's last session ${world.last_session}`)
      const near = (actual, wanted, what) => check(Math.abs(actual - wanted) <= Math.max(0.006, Math.abs(wanted) * 1e-3), `${what} of ${symbol}: the page shows ${actual}, the bars give ${wanted}`)
      near(row.close, values.close, 'close')
      near(row.rank, values.rank, RANK)
      near(row.ratio, values.ratio, COLUMN.expr)
    }
    const order = passing.sort((a, b) => b.rank - a.rank).map((item) => item.symbol)
    checkEqual(rows.map((row) => row.symbol).join(), order.join(), 'the symbols of the result, highest rank first')
  }

  await h.step('a replay world and the way to the screener', async () => {
    await user.register({ username: 'mara', displayName: 'Mara Markets' })
    world = await user.call('POST', '/worlds', { name: 'Past market', start: START, data_mode: 'synthetic' })
    await user.goto('/markets')
    await page.getByRole('button', { name: /^World: / }).click()
    await page.getByRole('menuitemradio', { name: /Past market/ }).or(page.getByRole('menuitem', { name: /Past market/ })).click()
    await page.getByRole('button', { name: 'World: Past market' }).waitFor()
    await page.getByRole('link', { name: 'Screener' }).click()
    await page.getByRole('heading', { name: 'Screener', level: 1 }).waitFor()
    await page.getByText(/Pick an example above/).waitFor()
    await user.shot('screener-empty')
    await user.checkLayout('the empty screener')
  })

  await h.step('a wrong expression is explained at its field', async () => {
    await form.getByRole('textbox', { name: 'Filter' }).fill('close > smaa(close, 20)')
    await form.getByRole('button', { name: 'Run screen' }).click()
    await form.getByText(/unknown function 'smaa'.*\(at character 9\)/).waitFor()
    await page.getByText('The screen did not run').waitFor()
    await user.shot('screener-expression-error')
  })

  await h.step('a screen gives what its bars give', async () => {
    await form.getByLabel('Universe').selectOption({ label: 'Broad market funds' })
    await form.getByRole('textbox', { name: 'Filter' }).fill(FILTER)
    await form.getByRole('textbox', { name: 'Rank by' }).fill(RANK)
    await form.getByRole('button', { name: 'Add a column' }).click()
    await form.getByLabel('Heading of column 1').fill(COLUMN.heading)
    await form.getByLabel('Expression of column 1').fill(COLUMN.expr)
    await form.getByLabel('Universe').selectOption({ label: 'Synthetic market' })
    const request = page.waitForRequest((candidate) => candidate.method() === 'POST' && candidate.url().endsWith('/market/screen'))
    await form.getByRole('button', { name: 'Run screen' }).click()
    const body = (await request).postDataJSON()
    checkEqual(body.world_id, world.id, 'the world of the screen')
    firstRows = await tableRows()

    const everything = await user.call('POST', '/market/screen', { world_id: world.id, universe: body.universe, rank: 'close', limit: 200 })
    universe = [...everything.rows, ...everything.skipped].map((item) => item.symbol)
    checkEqual(universe.length, everything.requested, 'symbols accounted for')
    await checkRows(firstRows)
    await user.shot('screener-result')
    await user.checkLayout('the screen result')
  })

  await h.step('the address keeps the screen, and a column sorts the result', async () => {
    await page.reload()
    checkEqual(JSON.stringify(await tableRows()), JSON.stringify(firstRows), 'the result after a reload')
    checkEqual(await form.getByRole('textbox', { name: 'Filter' }).inputValue(), FILTER, 'the filter after a reload')
    await table.getByRole('button', { name: /^Symbol/ }).click()
    checkEqual((await tableRows()).map((row) => row.symbol).join(), firstRows.map((row) => row.symbol).sort().join(), 'the rows sorted by symbol')
  })

  await h.step('the result goes to a new watchlist', async () => {
    await page.getByRole('button', { name: 'Add all to a watchlist' }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('Name').fill('Strong symbols')
    await dialog.getByRole('button', { name: 'Add to watchlist' }).click()
    await dialog.waitFor({ state: 'detached' })
    const lists = await user.list('/watchlists')
    checkEqual(lists.map((list) => list.name).join(), 'Strong symbols', 'the watchlists')
    checkEqual(lists[0].items.map((item) => item.symbol).sort().join(), firstRows.map((row) => row.symbol).sort().join(), 'the symbols of the new watchlist')
  })

  await h.step('a later clock makes the result out of date, and running again uses the new session', async () => {
    const before = world.last_session
    world = await user.stepWorld(world.id, 5)
    check(world.last_session > before, 'the world did not advance')
    await page.getByText('The simulated clock has moved on since this screen ran').waitFor()
    await page.getByRole('button', { name: 'Run again' }).click()
    await page.getByText('The simulated clock has moved on since this screen ran').waitFor({ state: 'detached' })
    await page.reload()
    await checkRows(await tableRows())
  })

  await h.step('a row leads to its symbol', async () => {
    const link = table.getByRole('link').first()
    const symbol = await link.textContent()
    await link.click()
    await page.getByRole('heading', { level: 1, name: new RegExp(symbol) }).waitFor()
  })

  await h.step('the figures of four indicators leave the chart of a phone free', async () => {
    const window = page.viewportSize()
    await page.setViewportSize({ width: 360, height: 740 })
    // Two expressions that begin alike, beside the two averages every chart begins with.
    for (const days of [20, 50]) {
      await page.getByRole('textbox', { name: 'Expression' }).fill(`sma(close, 20) * (1 + 2 * stdev(close, ${days}) / sma(close, ${days}))`)
      await page.getByRole('button', { name: 'Add indicator' }).click()
    }
    const readout = page.getByTestId('price-chart-readout')
    await until(async () => (await readout.locator('> span.inline-flex').count()) === 4, 'the values of four indicators')
    const height = async (part) => (await part.boundingBox()).height
    const [figures, chart] = [await height(readout), await height(page.getByTestId('price-chart-canvas'))]
    check(figures < chart / 4, `the figures are ${figures} px high in a chart of ${chart} px`)
    await user.shot('symbol-phone')
    await user.checkLayout('the symbol page on a phone')
    await page.setViewportSize(window)
  })

  await h.step('names without a place to break fit a phone', async () => {
    const window = page.viewportSize()
    await page.setViewportSize({ width: 360, height: 740 })
    const indicator = 'W'.repeat(32)
    await page.getByRole('button', { name: /^Remove indicator/ }).last().click()
    await page.getByRole('textbox', { name: 'Name', exact: true }).fill(indicator)
    await page.getByRole('textbox', { name: 'Expression' }).fill('ema(close, 5)')
    await page.getByRole('button', { name: 'Add indicator' }).click()
    await page.getByRole('list', { name: 'Legend' }).getByText(indicator).waitFor()
    await user.checkLayout('the symbol page with a long name of an indicator')

    const watchlist = 'symbols_that_were_strong_at_the_beginning_of_a_year_of_replay'
    const [list] = await user.list('/watchlists')
    await user.call('PATCH', `/watchlists/${list.id}`, { name: watchlist })
    for (const path of ['/markets', '/']) {
      await user.goto(path)
      await page.getByText(watchlist, { exact: true }).waitFor()
      await user.checkLayout(`${path} with a long name of a watchlist`)
    }
    await page.setViewportSize(window)
  })

  await h.step('the page of a symbol with a dot in its name opens from a bookmark', async () => {
    await page.getByRole('button', { name: /^World: / }).click()
    await page.getByRole('menuitem', { name: /Live market/ }).click()
    await page.getByRole('button', { name: 'World: Live market' }).waitFor()
    const heading = page.getByRole('heading', { level: 1, name: /BRK\.B/ })
    await user.goto('/markets/BRK.B')
    await heading.waitFor()
    await page.reload()
    await heading.waitFor()
  })

  await h.step('the administrator sees the market data sources and resets one', async () => {
    await user.goto('/admin/market-data')
    const sources = await user.get('/admin/market/providers')
    check(sources.length > 0, 'the server reports no market data source')
    for (const source of sources) await page.getByRole('region', { name: source.name, exact: true }).waitFor()
    await user.shot('admin-market-data')
    await user.checkLayout('the market data page')
    const source = sources.find((item) => item.enabled)
    check(source, 'no market data source is enabled')
    await page.getByRole('button', { name: `Reset ${source.name}` }).click()
    await page.getByRole('region', { name: /Notifications/ }).getByText(`${source.name} is asked again at once`).waitFor()
    const { items } = await user.get('/admin/audit', { limit: 20 })
    check(items.some((entry) => entry.action === 'admin.market_provider_reset' && entry.target_id === source.name), 'the reset is not in the audit log')
  })
}
