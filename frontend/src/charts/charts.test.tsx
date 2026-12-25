import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

import { BarList } from './BarList'
import { HeatmapGrid } from './HeatmapGrid'
import { CHART_PALETTES } from './palette'
import { PriceChart } from './PriceChart'
import { Sparkline } from './Sparkline'
import { indexSeries, TimeSeriesChart } from './TimeSeriesChart'

const MINUS = '\u2212'

/** The table view: shown directly when the canvas cannot be drawn (jsdom), else behind the toggle. */
async function openTable(name: RegExp): Promise<HTMLElement> {
  const existing = screen.queryByRole('table', { name })
  if (existing) return existing
  await userEvent.setup().click(screen.getByRole('button', { name: 'Show data table' }))
  return screen.getByRole('table', { name })
}

describe('PriceChart', () => {
  const candles = [
    { time: '2026-03-02', open: 100, high: 104, low: 99, close: 103, volume: 1_200_000 },
    { time: '2026-03-03', open: 103, high: 105, low: 101, close: 102, volume: 900_000 },
    { time: '2026-03-04', open: 102, high: 108, low: 102, close: 107.5, volume: 1_500_000 },
  ]

  it('offers the candles, overlays and trades as a table', async () => {
    render(
      <PriceChart
        title="AAPL"
        candles={candles}
        overlays={[{ id: 'sma', name: 'SMA(2)', data: [{ time: '2026-03-03', value: 102.5 }, { time: '2026-03-04', value: 104.75 }] }]}
        markers={[{ time: '2026-03-03', side: 'buy' }]}
      />,
    )
    const table = await openTable(/Price data for AAPL/)
    expect(within(table).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['Date', 'Open', 'High', 'Low', 'Close', 'Volume', 'SMA(2)', 'Trades'])
    const rows = within(table).getAllByRole('row').slice(1)
    expect(rows).toHaveLength(3)
    expect(within(rows[1] as HTMLElement).getByRole('rowheader')).toHaveTextContent('Mar 3, 2026')
    expect(within(rows[1] as HTMLElement).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['103.00', '105.00', '101.00', '102.00', '900,000', '102.50', 'Buy'])
    expect(screen.getByRole('list', { name: 'Legend' })).toHaveTextContent('SMA(2)')
  })

  it('shows one price a day where only closing prices are known', async () => {
    const closes = [100, 104, 102].map((price, index) => ({ time: `2026-03-0${index + 2}`, open: price, high: price, low: price, close: price }))
    render(<PriceChart title="AAPL" candles={closes} markers={[{ time: '2026-03-03', side: 'sell' }]} />)
    const table = await openTable(/Price data for AAPL/)
    expect(within(table).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['Date', 'Close', 'Trades'])
    expect(within(within(table).getAllByRole('row')[2] as HTMLElement).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['104.00', 'Sell'])
    expect(screen.getByRole('list', { name: 'Legend' })).toHaveTextContent(/^Closing price/)
  })

  it('shows the prices of instruments that trade below one', async () => {
    render(<PriceChart title="SHIB-USD" candles={[{ time: '2026-03-02', open: 0.00001201, high: 0.0000126, low: 0.0000119, close: 0.00001234 }]} />)
    const table = await openTable(/Price data for SHIB-USD/)
    const row = within(table).getAllByRole('row')[1] as HTMLElement
    expect(within(row).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['0.00001201', '0.00001260', '0.00001190', '0.00001234'])
  })

  it('shows empty and error states instead of a blank plot', () => {
    const { rerender } = render(<PriceChart title="AAPL" candles={[]} />)
    expect(screen.getByText('No data to show yet')).toBeInTheDocument()
    rerender(<PriceChart title="AAPL" candles={[]} error={new Error('The market data source is not answering.')} />)
    expect(screen.getByText('The market data source is not answering.')).toBeInTheDocument()
  })

  it('keeps the chart when only a refresh failed', async () => {
    render(<PriceChart title="AAPL" candles={[{ time: '2026-03-02', open: 1, high: 2, low: 1, close: 2 }]} error={new Error('The market data source is not answering.')} />)
    expect(await openTable(/Price data for AAPL/)).toBeInTheDocument()
    expect(screen.queryByText('The market data source is not answering.')).not.toBeInTheDocument()
  })
})

describe('TimeSeriesChart', () => {
  it('indexes series to a common base and offers them as one table with a legend', async () => {
    const strategy = indexSeries([{ time: '2026-01-02', value: 50_000 }, { time: '2026-01-05', value: 51_000 }, { time: '2026-01-06', value: 49_500 }])
    const benchmark = indexSeries([{ time: '2026-01-02', value: 400 }, { time: '2026-01-05', value: 402 }, { time: '2026-01-06', value: 404 }])
    expect(strategy.map((point) => point.value)).toEqual([100, 102, 99])
    expect(benchmark[0]?.value).toBe(100)

    render(<TimeSeriesChart title="Equity vs benchmark" series={[{ id: 's', name: 'Strategy', data: strategy }, { id: 'b', name: 'Benchmark', data: benchmark }]} />)
    const legend = screen.getByRole('list', { name: 'Legend' })
    expect(within(legend).getAllByRole('listitem').map((item) => item.textContent)).toEqual(['Strategy', 'Benchmark'])
    const table = await openTable(/Equity vs benchmark/)
    expect(within(table).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['Date', 'Strategy', 'Benchmark'])
    const last = within(table).getAllByRole('row')[3] as HTMLElement
    expect(within(last).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['99.00', '101.00'])
  })

  it('names a group of lines once in the legend and keeps a column for each in the table', async () => {
    const line = (value: number) => [{ time: '2026-01-02', value: 0 }, { time: '2026-01-05', value }]
    const group = { tone: 'context', weight: 'thin', group: 'Each of the 2 repetitions' } as const
    render(<TimeSeriesChart title="Trial" series={[{ id: 'a', name: 'Repetition 1', data: line(1), ...group }, { id: 'b', name: 'Repetition 2', data: line(3), ...group }, { id: 'm', name: 'Median', data: line(2), slot: 0, weight: 'strong' }]} />)
    expect(within(screen.getByRole('list', { name: 'Legend' })).getAllByRole('listitem').map((item) => item.textContent)).toEqual(['Each of the 2 repetitions', 'Median'])
    const table = await openTable(/Trial/)
    expect(within(table).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['Date', 'Repetition 1', 'Repetition 2', 'Median'])
  })
})

describe('Sparkline', () => {
  it('names the trend and carries the points in a hidden table', () => {
    render(<Sparkline label="Equity, last 5 days" data={[100, 101.5, 99, 104, 103.25]} />)
    expect(screen.getByRole('img', { name: 'Equity, last 5 days: from 100.00 to 103.25, low 99.00, high 104.00' })).toBeInTheDocument()
    const table = screen.getByRole('table', { name: 'Equity, last 5 days' })
    expect(within(table).getAllByRole('row')).toHaveLength(6)
    expect(within(table).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['100.00', '101.50', '99.00', '104.00', '103.25'])
  })

  it('says when there is not enough data', () => {
    render(<Sparkline label="Equity" data={[1]} />)
    expect(screen.getByLabelText('Equity: not enough data')).toBeInTheDocument()
  })
})

describe('HeatmapGrid', () => {
  const props = {
    title: 'Monthly returns',
    rows: ['2025', '2026'],
    columns: ['Jan', 'Feb', 'Mar'],
    values: [[0.021, -0.034, 0], [0.012, null]],
    rowLabel: 'Year',
    columnLabel: 'Month',
    valueLabel: 'Return',
    formatValue: (value: number) => `${value > 0 ? '+' : value < 0 ? MINUS : ''}${Math.abs(value * 100).toFixed(1)}%`,
  }

  it('labels every cell with its sign and explains the diverging scale', async () => {
    const user = userEvent.setup()
    render(<HeatmapGrid variant="diverging" {...props} />)
    expect(screen.getByRole('gridcell', { name: `Year 2025, month Feb: ${MINUS}3.4%` })).toBeInTheDocument()
    expect(screen.getByRole('gridcell', { name: 'Year 2026, month Mar: no data' })).toBeInTheDocument()
    const legend = screen.getByTestId('heatmap-legend')
    expect(legend).toHaveTextContent(`${MINUS}3.4%`)
    expect(legend).toHaveTextContent('+3.4%')
    expect(legend).toHaveTextContent('neutral at 0.0%')
    await user.hover(screen.getByRole('gridcell', { name: 'Year 2025, month Jan: +2.1%' }))
    expect(screen.getByTestId('heatmap-tooltip')).toHaveTextContent('2025 · Jan return +2.1%')
  })

  it('names the axes where the labels are only numbers', async () => {
    const grid = { ...props, rows: ['10', '15'], columns: ['2', '4', '6'], rowLabel: 'oversold', columnLabel: 'RSI_len', valueLabel: 'Sharpe ratio' }
    const { rerender } = render(<HeatmapGrid variant="sequential" {...grid} axisNames />)
    expect(screen.getByText('RSI_len \u2192')).toBeVisible()
    expect(screen.getByRole('columnheader', { name: 'oversold' })).toHaveTextContent('oversold \u2193')
    await userEvent.setup().hover(screen.getByRole('gridcell', { name: /^oversold 15, RSI_len 2:/ }))
    expect(screen.getByTestId('heatmap-tooltip')).toHaveTextContent('oversold 15 · RSI_len 2 sharpe ratio')
    rerender(<HeatmapGrid variant="sequential" {...grid} />)
    expect(screen.queryByText(/\u2192|\u2193/)).not.toBeInTheDocument()
  })

  it('offers the grid as a table', async () => {
    render(<HeatmapGrid variant="sequential" {...props} />)
    const table = await openTable(/Return by year and month/)
    expect(within(table).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['Year', 'Jan', 'Feb', 'Mar'])
    const second = within(table).getAllByRole('row')[2] as HTMLElement
    expect(within(second).getByRole('rowheader')).toHaveTextContent('2026')
    expect(within(second).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['+1.2%', '\u2014', '\u2014'])
  })
})

describe('BarList', () => {
  it('is a table of names and signed figures', () => {
    render(
      <BarList
        caption="Contribution by symbol"
        signed
        items={[
          { id: 'AAPL', label: 'AAPL', value: 1250.5 },
          { id: 'TSLA', label: 'TSLA', value: -430 },
        ]}
      />,
    )
    const table = screen.getByRole('table', { name: 'Contribution by symbol' })
    const rows = within(table).getAllByRole('row').slice(1)
    expect(within(rows[0] as HTMLElement).getByRole('rowheader')).toHaveTextContent('AAPL')
    expect(rows[0]).toHaveTextContent('+1,250.50')
    expect(rows[0]).toHaveTextContent('\u25B2')
    expect(rows[1]).toHaveTextContent(`${MINUS}430.00`)
    expect(rows[1]).toHaveTextContent('\u25BC')
  })

  it('folds the tail into "Other" and shows an empty state', () => {
    const items = [5, 4, 3, 2, 1].map((value) => ({ id: `s${value}`, label: `S${value}`, value }))
    const { rerender } = render(<BarList caption="Usage" items={items} maxItems={3} />)
    expect(screen.getAllByRole('rowheader').map((cell) => cell.textContent)).toEqual(['S5', 'S4', 'Other (3)'])
    rerender(<BarList caption="Usage" items={[]} />)
    expect(screen.getByText('Nothing to compare yet')).toBeInTheDocument()
  })
})

describe('chart palette', () => {
  it('matches the CSS tokens of both themes', () => {
    const css = readFileSync(resolve(process.cwd(), 'src/styles/tokens.css'), 'utf8')
    const dark = css.slice(css.indexOf("[data-theme='dark']"))
    const light = css.slice(0, css.indexOf("[data-theme='dark']"))
    for (const [block, palette] of [[light, CHART_PALETTES.light], [dark, CHART_PALETTES.dark]] as const) {
      palette.categorical.forEach((color, index) => expect(block).toContain(`--sq-chart-${index + 1}: ${color};`))
      expect(block).toContain(`--sq-gain-mark-a: ${palette.gainA};`)
      expect(block).toContain(`--sq-gain-mark-b: ${palette.gainB};`)
      expect(block).toContain(`--sq-chart-grid: ${palette.grid};`)
      expect(block).toContain(`--sq-surface: ${palette.surface};`)
    }
  })
})
