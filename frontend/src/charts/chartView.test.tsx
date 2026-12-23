import { render } from '@testing-library/react'
import type { ISeriesPrimitive, Time } from 'lightweight-charts'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { formatDecimal, formatMoney, formatNumber, formatPercent, formatPrice } from '@/lib/format'

import { axisSteps, wholeLabelCentre, wholeTimeLabels } from './axisLabels'
import { PriceChart, type Candle } from './PriceChart'
import { tickLabel } from './time'
import { TimeSeriesChart } from './TimeSeriesChart'

/** The part of the chart library the view depends on: a window of bars that a new data set leaves at its position. */
const library = vi.hoisted(() => {
  const state = { bars: [] as { time: string }[], left: 0, right: 0, calls: [] as string[], decimals: null as number | null }
  const scale = {
    getVisibleRange: () => (state.bars.length > 0 ? { from: state.bars[state.left]?.time, to: state.bars[state.right]?.time } : null),
    setVisibleRange: ({ from, to }: { from: string; to: string }) => {
      state.calls.push(`${from}..${to}`)
      state.left = state.bars.findIndex((bar) => bar.time >= from)
      state.right = state.bars.findLastIndex((bar) => bar.time <= to)
    },
    fitContent: () => {
      state.calls.push('all')
      state.left = 0
      state.right = state.bars.length - 1
    },
  }
  const series = (kind: string) => ({
    applyOptions: ({ priceFormat }: { priceFormat?: { precision: number } }) => {
      if (priceFormat) state.decimals = priceFormat.precision
    },
    attachPrimitive: () => {},
    data: () => state.bars,
    setData: (bars: { time: string }[]) => {
      if (kind !== 'Candlestick') return
      const following = state.right === state.bars.length - 1
      state.bars = bars
      if (following) state.left += bars.length - 1 - state.right
      if (following) state.right = bars.length - 1
    },
  })
  const chart = { addSeries: series, panes: () => [], timeScale: () => scale, applyOptions: () => {}, subscribeCrosshairMove: () => {}, unsubscribeCrosshairMove: () => {}, removeSeries: () => {}, remove: () => {} }
  return { state, scale, createChart: () => chart }
})

vi.mock('lightweight-charts', () => ({ createChart: library.createChart, CandlestickSeries: 'Candlestick', HistogramSeries: 'Histogram', LineSeries: 'Line', createSeriesMarkers: () => ({ setMarkers: () => {} }) }))
vi.mock('./time', async (original) => ({ ...(await original<typeof import('./time')>()), canDrawCanvas: () => true }))

const day = (index: number) => new Date(Date.UTC(2024, 0, 1 + index)).toISOString().slice(0, 10)
const bars = (from: number, to: number): Candle[] => Array.from({ length: to - from + 1 }, (_, index) => ({ time: day(from + index), open: 1, high: 2, low: 1, close: 2 }))
const chart = (candles: Candle[], range = '1M') => <PriceChart title="AAPL" candles={candles} range={range} />
const shown = () => library.scale.getVisibleRange()

describe('the visible range of a price chart', () => {
  beforeEach(() => Object.assign(library.state, { bars: [], left: 0, right: 0, calls: [] }))

  it('stays on the period the user looks at when bars arrive, also when the oldest bars drop out', () => {
    const { rerender } = render(chart(bars(0, 99)))
    expect(shown()).toEqual({ from: day(68), to: day(99) })
    library.scale.setVisibleRange({ from: day(40), to: day(50) })
    rerender(chart(bars(0, 100)))
    expect(shown()).toEqual({ from: day(40), to: day(50) })
    rerender(chart(bars(3, 103)))
    expect(shown()).toEqual({ from: day(40), to: day(50) })
  })

  it('follows the newest bar at the same zoom when it was in view', () => {
    const { rerender } = render(chart(bars(0, 99)))
    library.scale.setVisibleRange({ from: day(90), to: day(99) })
    rerender(chart(bars(0, 102)))
    expect(shown()).toEqual({ from: day(93), to: day(102) })
  })

  it('keeps showing everything when everything was in view', () => {
    const { rerender } = render(chart(bars(0, 9), 'ALL'))
    rerender(chart(bars(0, 12), 'ALL'))
    expect(shown()).toEqual({ from: day(0), to: day(12) })
  })

  it('completes a picked range when its history arrives, and only then', () => {
    const { rerender } = render(chart(bars(80, 99), '1M'))
    expect(shown()).toEqual({ from: day(80), to: day(99) })
    rerender(chart(bars(0, 99), '1M'))
    expect(shown()).toEqual({ from: day(68), to: day(99) })
    library.state.calls = []
    rerender(chart(bars(-50, 99), '1M'))
    expect(library.state.calls.filter((call) => call !== `${day(68)}..${day(99)}`)).toEqual([])
    rerender(chart(bars(-50, 99), '3M'))
    expect(shown()).toEqual({ from: day(7), to: day(99) })
  })
})

describe('a view the user picked while the history was incomplete', () => {
  beforeEach(() => Object.assign(library.state, { bars: [], left: 0, right: 0, calls: [] }))

  it('stays when the older bars arrive', () => {
    const { rerender } = render(chart(bars(50, 99), 'ALL'))
    library.scale.setVisibleRange({ from: day(70), to: day(80) })
    rerender(chart(bars(0, 99), 'ALL'))
    expect(shown()).toEqual({ from: day(70), to: day(80) })
    rerender(chart(bars(-50, 99), 'ALL'))
    expect(shown()).toEqual({ from: day(70), to: day(80) })
  })
})

describe('the labels of the time axis', () => {
  it('names a day with its month, because one between months and years stands alone', () => {
    expect(tickLabel('2024-01-19' as Time, 2, true, 'Pacific/Honolulu')).toBe('Jan 19')
    expect(tickLabel((Date.UTC(2024, 0, 19, 3) / 1000) as Time, 2, false, 'America/New_York')).toBe('Jan 18')
    expect(tickLabel('2024-02-01' as Time, 1, true, 'UTC')).toBeNull()
  })

  afterEach(() => vi.restoreAllMocks())

  it('are moved inwards only when they would be cut off', () => {
    expect(wholeLabelCentre(4, 20, 300)).toBe(10)
    expect(wholeLabelCentre(150, 20, 300)).toBe(150)
    expect(wholeLabelCentre(296, 20, 300)).toBe(290)
  })

  it('are painted whole on the canvas of the axis', () => {
    const painted: [string, number][] = []
    const context = {
      canvas: { width: 600 },
      textAlign: 'center',
      getTransform: () => ({ a: 2 }),
      measureText: () => ({ width: 20 }),
      fillText: (text: string, x: number) => void painted.push([text, x]),
    }
    const paint = () => {
      const view = (wholeTimeLabels as Required<ISeriesPrimitive<Time>>).timeAxisPaneViews()[0]
      const target = { useMediaCoordinateSpace: (draw: (scope: { context: unknown }) => void) => draw({ context }) }
      view?.renderer()?.draw(target as never)
      context.fillText('Jul', 4)
    }
    paint()
    paint()
    expect(painted).toEqual([['Jul', 10], ['Jul', 10]])
  })
})

describe('the steps of a value axis', () => {
  it.each([
    ['a drawdown of a quiet account, two decimals', (value: number) => formatPercent(value), [0, -0.0031, -0.006], 4],
    ['returns with one decimal', (value: number) => formatPercent(value, { decimals: 1, sign: 'always' }), [0.002, -0.0065015], 3],
    ['returns above ten percent', (value: number) => formatPercent(value, { decimals: 1 }), [0.12, -0.31], 3],
    ['a strategy parameter', (value: number) => formatDecimal(value, { maxDecimals: 4 }), [0.002, 0.01], 4],
    ['money', (value: number) => formatMoney(value), [50_249.65, 50_581.19], 2],
    ['curves that start at 100', (value: number) => formatNumber(value, { decimals: 1 }), [100, 112.4], 1],
    ['curves that start at 100, at a value between two labels', (value: number) => formatNumber(value, { decimals: 1 }), [100, 112.43], 1],
    ['a formatter that writes the same for everything', () => 'x', [1, 2], 0],
    ['prices of a share', (value: number) => formatPrice(value, { currency: 'USD' }), [91.5, 91.52], 2],
    ['prices of a coin', (value: number) => formatPrice(value, { currency: 'USD' }), [0.3512, 0.3498], 4],
    ['prices of a coin just below a dollar', (value: number) => formatPrice(value, { currency: 'USD' }), [0.9991, 0.9997], 4],
    ['prices of a coin just below a cent', (value: number) => formatPrice(value, { currency: 'USD' }), [0.00602, 0.00609], 8],
    ['prices of a coin far below a cent', (value: number) => formatPrice(value, { currency: 'USD' }), [0.00001234], 8],
  ])('are as fine as the labels tell apart: %s', (_name, format, values, decimals) => {
    expect(axisSteps(format, values)).toEqual({ type: 'price', precision: decimals, minMove: 10 ** -decimals, base: 10 ** decimals })
  })

  it('follow the values when the chart gets those of another symbol', () => {
    const line = (values: number[]) => (
      <TimeSeriesChart title="Latest session" series={[{ id: 'price', name: 'Price', data: values.map((value, index) => ({ time: day(index), value })) }]} formatValue={(value) => formatPrice(value, { currency: 'USD' })} />
    )
    const { rerender } = render(line([91.5, 91.52]))
    expect(library.state.decimals).toBe(2)
    rerender(line([0.3512, 0.3498]))
    expect(library.state.decimals).toBe(4)
  })
})
