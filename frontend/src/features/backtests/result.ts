/** Pure transformations from the parts of a backtest result to what the charts and tables draw. */
import { indexSeries, type Candle, type OverlaySeries, type SeriesPoint, type TimeSeries, type TradeMarker } from '@/charts'
import { counted } from '@/lib/format'

import type { BacktestOrder, EquityColumns, MonthlyRow, SymbolSeries } from './types'

/** Daily bars are keyed by their UTC date: `1641168000` → `2022-01-03`. */
export function dayOf(epochSeconds: number): string {
  return new Date(epochSeconds * 1000).toISOString().slice(0, 10)
}

function points(times: readonly number[], values: readonly (number | null)[] | undefined): SeriesPoint[] {
  if (!values) return []
  const out: SeriesPoint[] = []
  times.forEach((t, index) => {
    const value = values[index]
    if (typeof value === 'number' && Number.isFinite(value)) out.push({ time: dayOf(t), value })
  })
  return out
}

/**
 * Strategy and benchmark on ONE axis: both indexed to 100 at the start of the test, so the lines compare
 * growth, not account size.
 */
export function equitySeries(equity: EquityColumns, benchmarkName: string | null): TimeSeries[] {
  const series: TimeSeries[] = [{ id: 'strategy', name: 'Strategy', data: indexSeries(points(equity.t, equity.equity)) }]
  const benchmark = points(equity.t, equity.benchmark)
  if (benchmark.length > 0) series.push({ id: 'benchmark', name: benchmarkName ? `Benchmark (${benchmarkName})` : 'Benchmark', data: indexSeries(benchmark) })
  return series
}

/** Decline from the running peak as a fraction (0 at a new high, negative below it). */
export function drawdownSeries(equity: EquityColumns): TimeSeries[] {
  return [{ id: 'drawdown', name: 'Drawdown', data: points(equity.t, equity.drawdown).map((point) => ({ time: point.time, value: Math.min(0, point.value) })), style: 'area', tone: 'down' }]
}

export const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'] as const

/** Year × month grid, oldest year first. */
export function monthlyGrid(rows: readonly MonthlyRow[]): { rows: string[]; values: (number | null)[][]; totals: { year: number; total: number | null }[] } {
  const sorted = [...rows].sort((a, b) => a.year - b.year)
  return {
    rows: sorted.map((row) => String(row.year)),
    values: sorted.map((row) => MONTHS.map((_, month) => row.months[month] ?? null)),
    totals: sorted.map((row) => ({ year: row.year, total: row.total })),
  }
}

/** Fills as chart markers: `B` / `S` with the rule that caused them in the label. */
export function tradeMarkers(series: SymbolSeries | undefined): TradeMarker[] {
  return (series?.markers ?? []).map((marker, index) => ({
    id: `${marker.t}-${index}`,
    time: dayOf(marker.t),
    side: marker.side === 'sell' ? 'sell' : 'buy',
    label: marker.side === 'sell' ? 'S' : 'B',
  }))
}

export function overlaySeries(series: SymbolSeries | undefined): OverlaySeries[] {
  if (!series) return []
  return Object.entries(series.indicators ?? {}).map(([name, values]) => ({ id: name, name, data: points(series.t, values) }))
}

/** A price without the movement of its day. */
function flatCandle(day: string, price: number): Candle {
  return { time: day, open: price, high: price, low: price, close: price }
}

/** Whether `bars` have the prices of the test. A split since then, or a server that runs on the other kind of prices now, moves all of them. */
function pricesOfTheTest(bars: readonly Candle[], closes: readonly Candle[]): boolean {
  const now = new Map(bars.map((bar) => [String(bar.time), bar.close]))
  const common = closes.filter((candle) => now.has(String(candle.time)))
  const moved = common.filter((candle) => Math.abs((now.get(String(candle.time)) as number) - candle.close) > 0.02 * candle.close)
  return moved.length * 2 <= common.length
}

/**
 * The candles of the price chart with trades. The closes stored with the result take the place of `bars` that are missing,
 * begin after the test (the symbol is gone, the provider is down) or have other prices than the test, whose indicators and
 * fills would stand elsewhere. A long test stores only every few days: a fill on a day without a price gets a candle at its
 * own price, because a mark must never stand on another day.
 */
export function tradeCandles(bars: readonly Candle[], stored: SymbolSeries | undefined): Candle[] {
  const closes = points(stored?.t ?? [], stored?.close).map((point) => flatCandle(String(point.time), point.value))
  const [first, begin] = [bars[0], closes[0]]
  const candles = first && !(begin && String(begin.time) < String(first.time)) && pricesOfTheTest(bars, closes) ? bars : closes
  const days = new Set(candles.map((candle) => candle.time))
  const fills = (stored?.markers ?? []).map((marker) => flatCandle(dayOf(marker.t), marker.price)).filter((candle) => !days.has(candle.time))
  return [...candles, ...fills]
}

const EXIT_REASONS: Record<string, string> = {
  signal: 'Exit rule',
  stop_loss: 'Stop loss',
  take_profit: 'Take profit',
  trailing_stop: 'Trailing stop',
  time_stop: 'Time stop',
  rebalance: 'Rebalance',
  end_of_test: 'End of test',
  drawdown_stop: 'Drawdown stop',
}

export function exitReasonLabel(reason: string): string {
  return EXIT_REASONS[reason] ?? reason.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase())
}

/** Why a test has no trades, from its order log. Without the log: words that hold in every case. */
export function noTradesReason(orders: readonly BacktestOrder[] | null | undefined): string {
  if (!orders) return 'The rules sent no order in this period, or no order was filled. The remarks at the top of this page name orders that were refused.'
  if (orders.length === 0) return 'The rules sent no order in this period. Check the entry rule, the period and the warm-up of the indicators. Entries that were skipped are named in the remarks at the top of this page.'
  const sent = orders.length === 1 ? 'The rules sent one order, and it was not filled.' : `The rules sent ${counted(orders.length, 'order')}, and none of them was filled.`
  // The only sales that a test refuses for a missing position are short entries.
  const shorts = orders.every((order) => order.reason === 'insufficient_position')
  return `${sent} ${shorts ? 'Short selling was not allowed in this test: it takes a margin account with “Allow short selling” switched on.' : 'The remarks at the top of this page say why.'}`
}

const SURVIVORSHIP = /survivorship/i

export const SURVIVORSHIP_NOTE =
  'A hand-picked universe of instruments that are listed today carries survivorship bias: companies that failed or were delisted are missing, so results tend to look better than they would have been in real time.'

/** The standing survivorship note is shown on its own; everything else is a warning about this run. */
export function splitWarnings(warnings: readonly string[] | null | undefined): { survivorship: string; warnings: string[] } {
  const list = warnings ?? []
  return { survivorship: list.find((warning) => SURVIVORSHIP.test(warning)) ?? SURVIVORSHIP_NOTE, warnings: list.filter((warning) => !SURVIVORSHIP.test(warning)) }
}
