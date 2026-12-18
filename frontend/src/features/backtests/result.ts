/** Pure transformations from the parts of a backtest result to what the charts and tables draw. */
import { indexSeries, type Candle, type OverlaySeries, type SeriesPoint, type TimeSeries, type TradeMarker } from '@/charts'

import type { EquityColumns, MonthlyRow, SymbolSeries } from './types'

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

/** When no bars can be loaded the stored closes still make a chart: each close becomes a flat candle. */
export function closeCandles(series: SymbolSeries | undefined): Candle[] {
  return points(series?.t ?? [], series?.close).map((point) => ({ time: point.time, open: point.value, high: point.value, low: point.value, close: point.value }))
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

const SURVIVORSHIP = /survivorship/i

export const SURVIVORSHIP_NOTE =
  'A hand-picked universe of instruments that are listed today carries survivorship bias: companies that failed or were delisted are missing, so results tend to look better than they would have been in real time.'

/** The standing survivorship note is shown on its own; everything else is a warning about this run. */
export function splitWarnings(warnings: readonly string[] | null | undefined): { survivorship: string; warnings: string[] } {
  const list = warnings ?? []
  return { survivorship: list.find((warning) => SURVIVORSHIP.test(warning)) ?? SURVIVORSHIP_NOTE, warnings: list.filter((warning) => !SURVIVORSHIP.test(warning)) }
}
