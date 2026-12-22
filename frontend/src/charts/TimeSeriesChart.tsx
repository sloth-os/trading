/**
 * Line chart for one to several named series on ONE shared value axis (equity against a benchmark indexed
 * to the same base, drawdown as an area below zero). There is deliberately no second y-axis: series with
 * different units belong in separate charts or must be indexed to a common base first (`indexSeries`).
 */
import { BaselineSeries, createChart, LineSeries, type IChartApi, type ISeriesApi, type MouseEventParams, type Time } from 'lightweight-charts'
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { formatNumber } from '@/lib/format/number'
import { usePreferences } from '@/lib/preferences'

import { wholeTimeLabels } from './axisLabels'
import { ChartFrame, limitRows, type LegendItem } from './ChartFrame'
import { categoricalColor, MAX_CATEGORICAL_SERIES } from './palette'
import { useChartTheme, type ChartTheme } from './theme'
import { canDrawCanvas, formatChartTime, isDailySeries, sortedUnique, tickLabel, timeToSeconds, toChartTime, type ChartTime } from './time'

export interface SeriesPoint {
  time: ChartTime
  value: number
}

export interface TimeSeries {
  id: string
  /** Legend, tooltip and table name. */
  name: string
  data: readonly SeriesPoint[]
  /** `area` fills between the line and the baseline with a light wash (drawdown). */
  style?: 'line' | 'area'
  /**
   * Colour role. `series` (default) takes the next categorical slot in the order given; `down` / `up` use
   * the gain / loss hues for series that mean loss or gain (drawdown).
   */
  tone?: 'series' | 'up' | 'down'
}

export interface TimeSeriesChartProps {
  title: ReactNode
  description?: ReactNode
  /** One to eight series sharing one unit. */
  series: readonly TimeSeries[]
  /** Formats values in the tooltip, the axis and the table. */
  formatValue?: (value: number) => string
  /** Where area fills start, and a reference level for the eye (0 for drawdown, 100 for indexed series). */
  baseline?: number
  height?: number
  loading?: boolean
  refreshing?: boolean
  error?: unknown
  onRetry?: () => void
  emptyState?: ReactNode
  toolbar?: ReactNode
  className?: string
}

/** Rebase a series so its first value equals `base` (default 100): the honest way to compare two series. */
export function indexSeries(points: readonly SeriesPoint[], base = 100): SeriesPoint[] {
  const first = points.find((point) => Number.isFinite(point.value) && point.value !== 0)
  if (!first) return points.map((point) => ({ ...point }))
  return points.map((point) => ({ time: point.time, value: (point.value / first.value) * base }))
}

function seriesColors(series: readonly TimeSeries[], theme: ChartTheme): string[] {
  let slot = 0
  return series.map((item) => {
    if (item.tone === 'up') return theme.up
    if (item.tone === 'down') return theme.down
    const color = categoricalColor(theme, slot)
    slot += 1
    return color
  })
}

function chartOptions(theme: ChartTheme, daily: boolean, timeZone: string, formatValue: (value: number) => string) {
  return {
    autoSize: true,
    layout: { background: { color: 'transparent' }, textColor: theme.textMuted, fontFamily: theme.fontFamily, fontSize: 11, attributionLogo: false },
    grid: { vertLines: { visible: false }, horzLines: { color: theme.grid, style: 0 } },
    rightPriceScale: { borderColor: theme.axis },
    timeScale: {
      borderColor: theme.axis,
      // Keep the first and last tick labels inside the plot instead of clipping them at the edges.
      fixLeftEdge: true,
      fixRightEdge: true,
      timeVisible: !daily,
      secondsVisible: false,
      tickMarkFormatter: (time: Time, tickType: number) => tickLabel(time, tickType, daily, timeZone),
    },
    crosshair: {
      mode: 0,
      vertLine: { color: theme.crosshair, width: 1 as const, style: 0, labelVisible: false },
      horzLine: { visible: false, labelVisible: false },
    },
    localization: { locale: 'en-US', priceFormatter: formatValue, timeFormatter: (time: Time) => formatChartTime(time, daily, timeZone) },
    handleScale: { axisPressedMouseMove: { price: false } },
  }
}

interface Tip {
  x: number
  seconds: number
}

const defaultFormat = (value: number) => formatNumber(value, { decimals: 2 })

export function TimeSeriesChart({
  title,
  description,
  series,
  formatValue = defaultFormat,
  baseline,
  height = 280,
  loading = false,
  refreshing = false,
  error,
  onRetry,
  emptyState,
  toolbar,
  className,
}: TimeSeriesChartProps) {
  const theme = useChartTheme()
  const { timeZone } = usePreferences()
  const container = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const [failed, setFailed] = useState(false)
  const [tip, setTip] = useState<Tip | null>(null)
  const format = useRef(formatValue)
  useEffect(() => {
    format.current = formatValue
  })

  const prepared = useMemo(() => series.map((item) => ({ ...item, data: sortedUnique(item.data) })), [series])
  const colors = useMemo(() => seriesColors(prepared, theme), [prepared, theme])
  const allTimes = useMemo(() => {
    const seen = new Set<number>()
    for (const item of prepared) for (const point of item.data) seen.add(timeToSeconds(point.time))
    return [...seen].sort((a, b) => a - b)
  }, [prepared])
  const daily = useMemo(() => prepared.every((item) => isDailySeries(item.data.map((point) => point.time))), [prepared])
  const valueMaps = useMemo(() => prepared.map((item) => new Map(item.data.map((point) => [timeToSeconds(point.time), point.value]))), [prepared])
  const hasData = allTimes.length > 0
  /** A failed refresh leaves the chart as it is. */
  const mounted = hasData

  // The chart is rebuilt when the set of series or the theme changes; new data of the same series is set in place.
  const structure = prepared.map((item) => `${item.id}:${item.style ?? 'line'}:${item.tone ?? 'series'}`).join('|')
  const seriesApis = useRef<ISeriesApi<'Line' | 'Baseline'>[]>([])

  useEffect(() => {
    const element = container.current
    if (!element || !mounted) return
    if (!canDrawCanvas()) {
      setFailed(true)
      return
    }
    let chart: IChartApi
    try {
      chart = createChart(element, chartOptions(theme, daily, timeZone, (value) => format.current(value)))
    } catch {
      setFailed(true)
      return
    }
    setFailed(false)
    chartRef.current = chart
    seriesApis.current = prepared.map((item, index) => {
      const color = colors[index] ?? theme.other
      if (item.style === 'area') {
        return chart.addSeries(BaselineSeries, {
          baseValue: { type: 'price', price: baseline ?? 0 },
          topLineColor: color,
          bottomLineColor: color,
          topFillColor1: `${color}1a`,
          topFillColor2: `${color}1a`,
          bottomFillColor1: `${color}1a`,
          bottomFillColor2: `${color}1a`,
          lineWidth: 2,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerRadius: 4,
          crosshairMarkerBorderColor: theme.surface,
          crosshairMarkerBorderWidth: 2,
        })
      }
      return chart.addSeries(LineSeries, {
        color,
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerRadius: 4,
        crosshairMarkerBorderColor: theme.surface,
        crosshairMarkerBorderWidth: 2,
      })
    })
    seriesApis.current[0]?.attachPrimitive(wholeTimeLabels)
    if (baseline !== undefined) {
      seriesApis.current[0]?.createPriceLine({ price: baseline, color: theme.axis, lineWidth: 1, lineStyle: 0, axisLabelVisible: false, title: '' })
    }
    const onMove = (param: MouseEventParams<Time>) => {
      if (param.time === undefined || !param.point) setTip(null)
      else setTip({ x: param.point.x, seconds: timeToSeconds(param.time) })
    }
    chart.subscribeCrosshairMove(onMove)
    return () => {
      chart.unsubscribeCrosshairMove(onMove)
      chartRef.current = null
      seriesApis.current = []
      chart.remove()
    }
    // Data is pushed by the next effect; `prepared` is covered by `structure`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mounted, structure, theme, daily, timeZone, baseline])

  useEffect(() => {
    if (!chartRef.current) return
    prepared.forEach((item, index) => {
      seriesApis.current[index]?.setData(item.data.map((point) => ({ time: toChartTime(point.time), value: point.value })))
    })
    chartRef.current.timeScale().fitContent()
    // Runs after the build effect (same dependencies) and whenever the data changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prepared, mounted, structure, theme, daily, timeZone, baseline])

  const table = useMemo(() => {
    const limited = limitRows(allTimes)
    return {
      caption: `Data${typeof title === 'string' ? ` for ${title}` : ''}`,
      columns: [daily ? 'Date' : 'Time', ...prepared.map((item) => item.name)],
      note: limited.note,
      rows: limited.rows.map((seconds) => [
        formatChartTime(seconds, daily, timeZone),
        ...valueMaps.map((map) => {
          const value = map.get(seconds)
          return value === undefined ? '—' : formatValue(value)
        }),
      ]),
    }
  }, [allTimes, daily, timeZone, prepared, valueMaps, formatValue, title])

  // A legend is needed as soon as there are two series; a single series is named by the title.
  const legend: LegendItem[] | undefined =
    prepared.length >= 2
      ? prepared.map((item, index) => ({
          id: item.id,
          label: index >= MAX_CATEGORICAL_SERIES && !item.tone ? `${item.name} (other)` : item.name,
          color: colors[index] ?? theme.other,
          mark: item.style === 'area' ? 'rect' : 'line',
        }))
      : undefined

  const flip = tip !== null && container.current !== null && tip.x > container.current.clientWidth / 2

  return (
    <ChartFrame
      title={title}
      description={description}
      legend={legend}
      toolbar={toolbar}
      table={table}
      forceTable={failed}
      forceTableReason="The chart could not be drawn in this browser, so the data is shown as a table."
      loading={loading}
      refreshing={refreshing}
      error={hasData ? undefined : error}
      onRetry={onRetry}
      empty={!hasData}
      emptyState={emptyState}
      height={height}
      attribution
      className={className}
    >
      <div ref={container} style={{ height }} className="w-full" data-testid="time-series-canvas" />
      {tip ? (
        <div
          className="pointer-events-none absolute top-2 z-10 min-w-36 rounded-md border border-line bg-surface px-2.5 py-1.5 text-xs shadow-md"
          style={flip ? { right: `calc(100% - ${tip.x - 12}px)` } : { left: tip.x + 12 }}
        >
          <div className="mb-1 text-muted">{formatChartTime(tip.seconds, daily, timeZone)}</div>
          {prepared.map((item, index) => {
            const value = valueMaps[index]?.get(tip.seconds)
            return (
              <div key={item.id} className="flex items-center justify-between gap-4">
                <span className="flex items-center gap-1.5 text-muted">
                  <span className="h-0.5 w-3 rounded-full" style={{ background: colors[index] }} />
                  {item.name}
                </span>
                <span className="tnum font-semibold text-fg">{value === undefined ? '—' : formatValue(value)}</span>
              </div>
            )
          })}
        </div>
      ) : null}
    </ChartFrame>
  )
}
