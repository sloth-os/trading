import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { createTestQueryClient, renderWithProviders } from '@/test/render'

import { mockApi } from '../trade/testing'
import { ContributionSection, DrawdownSection, EquitySection, MetricTiles, MonthlySection, TradesSection, TradesTable, WarningsSection } from './ResultSections'
import type { BacktestTrade, EquityColumns, SymbolSeries } from './types'

afterEach(() => vi.unstubAllGlobals())

const DAY = 86_400
const T0 = Date.UTC(2024, 0, 2) / 1000
const equity: EquityColumns = {
  t: [T0, T0 + DAY, T0 + 2 * DAY],
  equity: [100_000, 101_000, 99_500],
  drawdown: [0, 0, -0.01485],
  benchmark: [100_000, 100_500, 100_800],
}

/** The table view of a chart: shown directly when the canvas cannot be drawn (jsdom), else behind the toggle. */
async function tableOf(name: RegExp): Promise<HTMLElement> {
  const figure = screen.getByRole('figure', { name })
  const existing = within(figure).queryByRole('table')
  if (existing) return existing
  await userEvent.setup().click(within(figure).getByRole('button', { name: 'Show data table' }))
  return within(figure).getByRole('table')
}

describe('backtest result sections', () => {
  it('shows metric tiles with signed, arrowed figures and a definition for each metric', () => {
    renderWithProviders(<MetricTiles metrics={{ total_return: 0.1234, cagr: 0.061, sharpe: 1.27, sortino: 1.9, max_drawdown: -0.185, volatility: 0.14, win_rate: 0.55, trades: 42 }} />)
    const tiles = screen.getByRole('region', { name: 'Key metrics' })
    const total = within(tiles).getByRole('button', { name: /^Total return: Final equity divided by starting equity/ })
    const tile = total.closest('div[class*="rounded"]') as HTMLElement
    expect(tile).toHaveTextContent('+12.34%')
    expect(tile).toHaveTextContent('\u25B2')
    const drawdown = within(tiles).getByRole('button', { name: /^Max drawdown: The deepest decline/ }).closest('div[class*="rounded"]') as HTMLElement
    expect(drawdown).toHaveTextContent('\u221218.50%')
    expect(drawdown).toHaveTextContent('\u25BC')
    expect(within(tiles).getByRole('button', { name: /^Sharpe ratio: Mean daily return above the risk-free rate/ })).toBeInTheDocument()
    expect(tiles).toHaveTextContent('1.27')
    expect(tiles).toHaveTextContent('42')
  })

  it('withholds the ratios of a test of a few days and says why, but not its return', () => {
    renderWithProviders(<MetricTiles metrics={{ bars: 12, total_return: 0.02, cagr: 0.5, sharpe: null, sortino: null, max_drawdown: -0.01, volatility: null, beta: null, win_rate: null, trades: 0 }} />)
    const reason = 'Given from 20 daily returns on; there are 11 so far.'
    // Sharpe, Sortino and volatility as tiles, plus the same reason behind each dash of the detail groups.
    expect(screen.getAllByText(reason, { selector: 'div' })).toHaveLength(3)
    expect(screen.getAllByTitle(reason).length).toBeGreaterThan(3)
    expect(screen.getByText('+2.00%')).toBeInTheDocument()
  })

  it('withholds the ratios of a few closed trades, also in a report that still holds them', () => {
    renderWithProviders(<MetricTiles metrics={{ bars: 300, total_return: 0.02, trades: 1, win_rate: 1, profit_factor: 3.5, avg_win: 120 }} />)
    expect(screen.getAllByTitle('Given from 20 closed trades on; there is 1 so far.')).toHaveLength(3)
    expect(screen.queryByText('100.00%')).not.toBeInTheDocument()
    expect(screen.queryByText('3.50')).not.toBeInTheDocument()
    expect(screen.getByText('+$120.00')).toBeInTheDocument()
  })

  it('draws equity and benchmark as two series on one axis, and the drawdown below', async () => {
    renderWithProviders(
      <>
        <EquitySection equity={equity} benchmark="SPY" />
        <DrawdownSection equity={equity} />
      </>,
    )
    const equityTable = await tableOf(/Equity versus benchmark/)
    expect(within(screen.getByRole('figure', { name: /Equity versus benchmark/ })).getByRole('list', { name: 'Legend' })).toHaveTextContent(/Strategy.*SPY/)
    expect(within(equityTable).getByRole('columnheader', { name: /Strategy/ })).toBeInTheDocument()
    expect(within(equityTable).getByRole('columnheader', { name: /SPY/ })).toBeInTheDocument()
    expect(equityTable).toHaveTextContent('101.0')
    expect(equityTable).toHaveTextContent('100.5')
    expect(await tableOf(/^Drawdown/)).toHaveTextContent('1.5%')
  })

  it('lays the monthly returns out by year and month with the year totals', async () => {
    renderWithProviders(<MonthlySection rows={[{ year: 2024, months: [0.021, -0.013, null, null, null, null, null, null, null, null, null, null], total: 0.0077 }]} />)
    const table = await tableOf(/Monthly returns/)
    expect(table).toHaveTextContent('2024')
    expect(table).toHaveTextContent('+2.1%')
    expect(table).toHaveTextContent('\u22121.3%')
    expect(screen.getByLabelText('Returns by year')).toHaveTextContent('+0.77%')
  })

  it('lists the trades, marks them on the price chart and switches the charted symbol', async () => {
    mockApi((call) => (call.path === '/market/bars' ? { body: { symbol: call.query.get('symbol'), timeframe: '1d', bars: [] } } : undefined))
    const trades: BacktestTrade[] = [
      { symbol: 'AAPL', side: 'long', entry_t: T0, exit_t: T0 + 2 * DAY, entry_price: 180, exit_price: 189, qty: 10, pnl: 90, return: 0.05, bars_held: 2, exit_reason: 'signal' },
      { symbol: 'MSFT', side: 'long', entry_t: T0 + DAY, exit_t: null, entry_price: 400, exit_price: null, qty: 5, pnl: -25.5, return: -0.01275, bars_held: 1, exit_reason: '', open: true },
    ]
    const series: Record<string, SymbolSeries> = {
      AAPL: { t: [T0, T0 + DAY, T0 + 2 * DAY], close: [180, 185, 189], indicators: { fast: [null, 182, 184] }, markers: [{ t: T0, side: 'buy', price: 180, qty: 10, tag: 'long_entry' }, { t: T0 + 2 * DAY, side: 'sell', price: 189, qty: 10, tag: 'long_exit' }] },
      MSFT: { t: [T0, T0 + DAY, T0 + 2 * DAY], close: [398, 400, 395], markers: [{ t: T0 + DAY, side: 'buy', price: 400, qty: 5, tag: 'long_entry' }] },
    }
    renderWithProviders(<TradesSection trades={trades} series={series} start="2024-01-02" end="2024-01-04" />)
    const user = userEvent.setup()
    expect(await screen.findByRole('figure', { name: /AAPL with trades/ })).toBeInTheDocument()
    const table = screen.getByRole('table', { name: 'Trades' })
    const apple = within(table).getByRole('button', { name: 'Show AAPL on the price chart' }).closest('tr') as HTMLElement
    expect(apple).toHaveTextContent('Jan 2, 2024')
    expect(apple).toHaveTextContent('+$90.00')
    expect(apple).toHaveTextContent('\u25B2')
    const microsoft = within(table).getByRole('button', { name: 'Show MSFT on the price chart' }).closest('tr') as HTMLElement
    expect(microsoft).toHaveTextContent('Open')
    expect(microsoft).toHaveTextContent('\u2212$25.50')
    expect(microsoft).toHaveTextContent('\u25BC')
    await user.click(within(microsoft).getByRole('button', { name: 'Show MSFT on the price chart' }))
    expect(await screen.findByRole('figure', { name: /MSFT with trades/ })).toBeInTheDocument()
  })

  it('never puts the fills of a synthetic test on real market prices', async () => {
    const calls = mockApi((call) => (call.path === '/market/bars' ? { body: { symbol: 'AAPL', timeframe: '1d', bars: [] } } : undefined))
    const series: Record<string, SymbolSeries> = { AAPL: { t: [T0, T0 + DAY], close: [100, 109] } }
    const first = renderWithProviders(<TradesSection trades={[]} series={series} start="2024-01-02" end="2024-01-04" syntheticPrices />)
    const chart = await screen.findByRole('figure', { name: /AAPL with trades/ })
    expect(chart).toHaveTextContent('109')
    expect(calls).toHaveLength(0)
    first.unmount()
    renderWithProviders(<TradesSection trades={[]} series={series} start="2024-01-02" end="2024-01-04" />)
    await waitFor(() => expect(calls).toHaveLength(1))
  })

  describe('the price chart with the trades', () => {
    const day = (index: number) => new Date((T0 + index * DAY) * 1000).toISOString().slice(0, 10)
    const bar = (index: number, basis = 1) => ({ t: T0 + index * DAY, o: 100 * basis, h: 122 * basis, l: 99 * basis, c: (101 + 5 * Math.min(index, 4)) * basis, v: 10 })
    const mark = (index: number, side: string, price: number) => ({ t: T0 + index * DAY, side, price, qty: 1, tag: '' })
    /** The rows of the chart's table, oldest first: day, close and trades. */
    const rows = async () => {
      const [head, ...body] = within(await tableOf(/AAA with trades/)).getAllByRole('row')
      const names = within(head as HTMLElement).getAllByRole('columnheader').map((cell) => cell.textContent)
      return body.map((row) => ['Date', 'Close', 'Trades'].map((name) => row.children[names.indexOf(name)]?.textContent))
    }
    // The closes of every second day, as a long test stores them.
    const stored: Record<string, SymbolSeries> = { AAA: { t: [T0, T0 + 2 * DAY, T0 + 4 * DAY], close: [100, 110, 120], markers: [mark(1, 'buy', 104.5), mark(4, 'sell', 119)] } }

    it('loads the whole period of a long test, however many answers that takes', async () => {
      const sessions = Array.from({ length: 11_000 }, (_, index) => bar(index))
      const calls = mockApi((call) => (call.path === '/market/bars' ? { body: { symbol: 'AAA', timeframe: '1d', bars: sessions.filter((item) => day((item.t - T0) / DAY) <= (call.query.get('end') as string)).slice(-5000) } } : undefined))
      renderWithProviders(<TradesSection trades={[]} series={stored} start={day(0)} end={day(10_999)} />)
      expect(await screen.findByText('Showing the latest 500 of 11000 rows.')).toBeInTheDocument()
      expect(calls.map((call) => [call.query.get('start'), call.query.get('end')])).toEqual([[day(0), day(10_999)], [day(0), day(5999)], [day(0), day(999)]])
    })

    it('asks once when one answer reaches back to the first day', async () => {
      const calls = mockApi((call) => (call.path === '/market/bars' ? { body: { symbol: 'AAA', timeframe: '1d', bars: Array.from({ length: 5000 }, (_, index) => bar(index)) } } : undefined))
      renderWithProviders(<TradesSection trades={[]} series={stored} start={day(0)} end={day(4999)} />)
      expect(await screen.findByText('Showing the latest 500 of 5000 rows.')).toBeInTheDocument()
      expect(calls).toHaveLength(1)
    })

    it.each([
      { prices: 'no loaded bars', bars: [] },
      { prices: 'loaded bars that begin after the first trade', bars: [bar(3), bar(4)] },
      { prices: 'loaded bars that carry a split of today', bars: [0, 1, 2, 3, 4].map((index) => bar(index, 0.25)) },
    ])('marks each fill on its own day with $prices', async ({ bars }) => {
      const calls = mockApi((call) => (call.path === '/market/bars' ? { body: { symbol: 'AAA', timeframe: '1d', bars } } : undefined))
      const queryClient = createTestQueryClient()
      renderWithProviders(<TradesSection trades={[]} series={stored} start={day(0)} end={day(4)} />, { queryClient })
      await waitFor(() => expect(calls).toHaveLength(1))
      await waitFor(() => expect(queryClient.isFetching()).toBe(0)) // the stored closes are drawn until the bars are there
      expect(await rows()).toEqual([
        ['Jan 2, 2024', '100.00', ''],
        ['Jan 3, 2024', '104.50', 'B'],
        ['Jan 4, 2024', '110.00', ''],
        ['Jan 6, 2024', '120.00', 'S'],
      ])
    })

    it('keeps loaded bars and gives a fill on a day without one its own price', async () => {
      mockApi((call) => (call.path === '/market/bars' ? { body: { symbol: 'AAA', timeframe: '1d', bars: [bar(0), bar(2), bar(4)] } } : undefined))
      renderWithProviders(<TradesSection trades={[]} series={stored} start={day(0)} end={day(4)} />)
      await waitFor(async () => expect((await rows())[0]).toEqual(['Jan 2, 2024', '101.00', '']))
      expect(await rows()).toEqual([
        ['Jan 2, 2024', '101.00', ''],
        ['Jan 3, 2024', '104.50', 'B'],
        ['Jan 4, 2024', '111.00', ''],
        ['Jan 6, 2024', '121.00', 'S'],
      ])
    })
  })

  it('explains an empty trade list', () => {
    renderWithProviders(<TradesSection trades={[]} series={{}} start={null} end={null} />)
    expect(screen.getByText('No trades')).toBeInTheDocument()
  })

  it('ranks the contribution per symbol with signed values', () => {
    renderWithProviders(
      <ContributionSection
        rows={[
          { symbol: 'MSFT', trades: 3, win_rate: 0.3333, pnl: -500, contribution: -0.005 },
          { symbol: 'AAPL', trades: 4, win_rate: 0.75, pnl: 2100, contribution: 0.021 },
        ]}
      />,
    )
    const table = screen.getByRole('table', { name: 'Statistics per symbol' })
    const rows = within(table).getAllByRole('row').slice(1)
    expect(rows[0]).toHaveTextContent('AAPL')
    expect(rows[0]).toHaveTextContent('+$2,100.00')
    expect(rows[1]).toHaveTextContent('MSFT')
    expect(within(rows[1] as HTMLElement).getByTitle('Given from 20 closed trades on; there are 3 so far.')).toHaveTextContent('\u2014')
    expect(rows[1]).toHaveTextContent('\u2212$500.00')
    expect(screen.getByRole('table', { name: 'Contribution to the total return per symbol' })).toHaveTextContent('+2.10%')
  })

  it.each([
    { log: 'only refused short sales', orders: [{ id: 1, symbol: 'AAA', side: 'sell', status: 'rejected', reason: 'insufficient_position' }, { id: 2, symbol: 'AAA', side: 'sell', status: 'rejected', reason: 'insufficient_position' }], text: /^The rules sent 2 orders, and none of them was filled\. Short selling was not allowed in this test: it takes a margin account/ },
    { log: 'one order that was given up', orders: [{ id: 1, symbol: 'AAA', side: 'buy', status: 'canceled', reason: 'notional_too_small' }], text: /^The rules sent one order, and it was not filled\. The remarks at the top of this page say why\.$/ },
    { log: 'nothing', orders: [], text: /^The rules sent no order in this period\. Check the entry rule/ },
    { log: 'something that could not be loaded', orders: undefined, text: /^The rules sent no order in this period, or no order was filled\./ },
  ])('says why there are no trades when the order log holds $log', ({ orders, text }) => {
    renderWithProviders(<TradesTable trades={[]} orders={orders} />)
    expect(screen.getByText('No trades')).toBeInTheDocument()
    expect(screen.getByText(text)).toBeInTheDocument()
  })

  it('lists the warnings of the run and always carries the survivorship note', () => {
    const first = renderWithProviders(<WarningsSection warnings={['Only 12 trades: the statistics are weak evidence.']} />)
    const section = screen.getByRole('region', { name: 'Warnings' })
    expect(section).toHaveTextContent('One thing to keep in mind')
    expect(section).toHaveTextContent('Only 12 trades')
    expect(within(section).getByText('Survivorship bias')).toBeInTheDocument()
    first.unmount()
    renderWithProviders(<WarningsSection warnings={[]} />)
    const empty = screen.getByRole('region', { name: 'Warnings' })
    expect(empty).not.toHaveTextContent('to keep in mind')
    expect(within(empty).getByText('Survivorship bias')).toBeInTheDocument()
  })
})
