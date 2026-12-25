/**
 * Candlestick price chart with a volume pane, indicator overlays, trade markers, a range selector and a
 * crosshair readout. Where only closing prices are known, a line shows them. Canvas rendering by TradingView Lightweight Charts; the table view carries the same
 * data for assistive technology.
 */
import {
  CandlestickSeries,
  createChart,
  createSeriesMarkers,
  HistogramSeries,
  LineSeries,
  type IChartApi,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type MouseEventParams,
  type SeriesMarker,
  type Time,
} from 'lightweight-charts'
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { formatChange, formatCompact, formatNumber, priceDecimals as decimalsForPrice } from '@/lib/format/number'
import { usePreferences } from '@/lib/preferences'
import { SegmentedControl } from '@/ui'

import { wholeTimeLabels } from './axisLabels'
import { ChartFrame, limitRows, type LegendItem } from './ChartFrame'
import { MAX_OVERLAY_SERIES, overlayColor } from './palette'
import { useChartTheme, type ChartTheme } from './theme'
import { canDrawCanvas, formatChartTime, isDailySeries, sortedUnique, tickLabel, timeToSeconds, toChartTime, type ChartTime } from './time'
import { hidesOldest, rememberView } from './view'

export interface Candle {
  time: ChartTime
  open: number
  high: number
  low: number
  close: number
  volume?: number | null
}

export interface OverlaySeries {
  id: string
  /** Legend and tooltip name, for example `SMA(50)`. */
  name: string
  data: readonly { time: ChartTime; value: number }[]
}

export interface TradeMarker {
  time: ChartTime
  side: 'buy' | 'sell'
  /** Short text beside the marker (defaults to B / S). */
  label?: string
  id?: string
}

export interface ChartRange {
  key: string
  label: string
  /** Calendar days shown, counted back from the last bar; omit for "everything". */
  days?: number
  title?: string
}

export const DEFAULT_RANGES: readonly ChartRange[] = [
  { key: '1M', label: '1M', days: 31, title: '1 month' },
  { key: '3M', label: '3M', days: 92, title: '3 months' },
  { key: '6M', label: '6M', days: 183, title: '6 months' },
  { key: '1Y', label: '1Y', days: 366, title: '1 year' },
  { key: '5Y', label: '5Y', days: 1827, title: '5 years' },
  { key: 'ALL', label: 'All', title: 'All available data' },
]

export interface PriceChartProps {
  /** Shown as the chart title, for example the symbol and its name. */
  title: ReactNode
  description?: ReactNode
  candles: readonly Candle[]
  /** Indicator lines on the price scale (at most 4; more are drawn in the neutral colour). */
  overlays?: readonly OverlaySeries[]
  markers?: readonly TradeMarker[]
  ranges?: readonly ChartRange[]
  /** Selected range key. Uncontrolled when omitted. */
  range?: string
  defaultRange?: string
  /** Called when a range is picked; the parent may load more history and pass new candles. */
  onRangeChange?: (range: ChartRange) => void
  /** Decimals for prices on the axis, in the readout and the table; by default what the last price needs. */
  priceDecimals?: number
  showVolume?: boolean
  height?: number
  loading?: boolean
  refreshing?: boolean
  error?: unknown
  onRetry?: () => void
  emptyState?: ReactNode
  className?: string
}

interface ChartHandles {
  chart: IChartApi
  /** Without a colour when only closing prices are known: it keeps carrying the marks of the trades. */
  candle: ISeriesApi<'Candlestick'>
  closes: ISeriesApi<'Line'> | null
  volume: ISeriesApi<'Histogram'> | null
  overlays: Map<string, ISeriesApi<'Line'>>
  markers: ISeriesMarkersPluginApi<Time> | null
}

function chartOptions(theme: ChartTheme, daily: boolean, timeZone: string) {
  return {
    autoSize: true,
    layout: {
      background: { color: 'transparent' },
      textColor: theme.textMuted,
      fontFamily: theme.fontFamily,
      fontSize: 11,
      attributionLogo: false,
      panes: { separatorColor: theme.grid, separatorHoverColor: theme.grid, enableResize: false },
    },
    grid: { vertLines: { color: theme.grid, style: 0 }, horzLines: { color: theme.grid, style: 0 } },
    rightPriceScale: { borderColor: theme.axis },
    timeScale: {
      borderColor: theme.axis,
      // Keep the first and last tick labels inside the plot instead of clipping them at the edges.
      fixLeftEdge: true,
      fixRightEdge: true,
      // A narrower window (a phone that is turned) shows the same period, not only its oldest part.
      lockVisibleTimeRangeOnResize: true,
      timeVisible: !daily,
      secondsVisible: false,
      tickMarkFormatter: (time: Time, tickType: number) => tickLabel(time, tickType, daily, timeZone),
    },
    crosshair: {
      mode: 0,
      vertLine: { color: theme.crosshair, width: 1 as const, style: 0, labelBackgroundColor: theme.text },
      horzLine: { color: theme.crosshair, width: 1 as const, style: 0, labelBackgroundColor: theme.text },
    },
    localization: { locale: 'en-US', timeFormatter: (time: Time) => formatChartTime(time, daily, timeZone) },
  }
}

function candleOptions(theme: ChartTheme, closesOnly: boolean) {
  const [up, down] = closesOnly ? ['transparent', 'transparent'] : [theme.up, theme.down]
  return { upColor: up, downColor: down, borderUpColor: up, borderDownColor: down, wickUpColor: up, wickDownColor: down, priceLineVisible: false, lastValueVisible: !closesOnly }
}

function closesOptions(theme: ChartTheme) {
  return { color: theme.textMuted, lineWidth: 2 as const, priceLineVisible: false, crosshairMarkerRadius: 4 }
}

/** Every candle is one price: the prices are closing prices, and candles would be specks. */
function isClosesOnly(candles: readonly Candle[]): boolean {
  return candles.length > 1 && candles.every((candle) => candle.open === candle.close && candle.high === candle.close && candle.low === candle.close)
}

interface Readout {
  time: string
  candle: Candle
  previousClose: number | null
  overlays: { id: string; name: string; color: string; value: number | null }[]
}

export function PriceChart({
  title,
  description,
  candles,
  overlays = [],
  markers = [],
  ranges = DEFAULT_RANGES,
  range,
  defaultRange,
  onRangeChange,
  priceDecimals,
  showVolume = true,
  height = 380,
  loading = false,
  refreshing = false,
  error,
  onRetry,
  emptyState,
  className,
}: PriceChartProps) {
  const theme = useChartTheme()
  const { timeZone } = usePreferences()
  const container = useRef<HTMLDivElement>(null)
  const handles = useRef<ChartHandles | null>(null)
  /** The range the view was last set to; bars older than `missingBefore` would complete it. */
  const applied = useRef<{ chart: IChartApi; range: string; missingBefore: number } | null>(null)
  const [failed, setFailed] = useState(false)
  const [hover, setHover] = useState<number | null>(null)
  const [localRange, setLocalRange] = useState(defaultRange ?? ranges[ranges.length - 1]?.key ?? 'ALL')
  const activeRange = range ?? localRange

  const data = useMemo(() => sortedUnique(candles), [candles])
  const decimals = priceDecimals ?? decimalsForPrice(data[data.length - 1]?.close ?? 1)
  const daily = useMemo(() => isDailySeries(data.map((candle) => candle.time)), [data])
  const closesOnly = useMemo(() => isClosesOnly(data), [data])
  const hasVolume = showVolume && data.some((candle) => typeof candle.volume === 'number')
  const hasData = data.length > 0
  /** The plot element exists only while there is data (see ChartFrame). A failed refresh leaves it as it is. */
  const mounted = hasData
  const indexByTime = useMemo(() => new Map(data.map((candle, index) => [timeToSeconds(candle.time), index])), [data])
  const overlayMaps = useMemo(() => overlays.map((overlay) => new Map(overlay.data.map((point) => [timeToSeconds(point.time), point.value]))), [overlays])

  // Create the chart once the plot exists; rebuild when the pane layout or the time axis kind changes.
  useEffect(() => {
    const element = container.current
    if (!element || !mounted) return
    if (!canDrawCanvas()) {
      setFailed(true)
      return
    }
    let chart: IChartApi
    try {
      chart = createChart(element, chartOptions(theme, daily, timeZone))
    } catch {
      setFailed(true)
      return
    }
    setFailed(false)
    const closes = closesOnly ? chart.addSeries(LineSeries, closesOptions(theme)) : null
    const candle = chart.addSeries(CandlestickSeries, candleOptions(theme, closesOnly))
    candle.attachPrimitive(wholeTimeLabels)
    let volume: ISeriesApi<'Histogram'> | null = null
    if (hasVolume) {
      volume = chart.addSeries(HistogramSeries, { priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false }, 1)
      const panes = chart.panes()
      panes[0]?.setStretchFactor(4)
      panes[1]?.setStretchFactor(1)
    }
    handles.current = { chart, candle, closes, volume, overlays: new Map(), markers: null }
    const onMove = (param: MouseEventParams<Time>) => {
      setHover(param.time === undefined || !param.point ? null : timeToSeconds(param.time))
    }
    chart.subscribeCrosshairMove(onMove)
    return () => {
      chart.unsubscribeCrosshairMove(onMove)
      handles.current = null
      chart.remove()
    }
    // Theme and zone changes are applied in place by the next effect.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mounted, hasVolume, daily, closesOnly])

  // Theme, zone.
  useEffect(() => {
    const current = handles.current
    if (!current) return
    current.chart.applyOptions(chartOptions(theme, daily, timeZone))
    current.candle.applyOptions({ ...candleOptions(theme, closesOnly), priceFormat: { type: 'price', precision: decimals, minMove: 10 ** -decimals } })
    current.closes?.applyOptions(closesOptions(theme))
  }, [theme, daily, timeZone, hasData, hasVolume, closesOnly, decimals])

  // Candles and volume.
  useEffect(() => {
    const current = handles.current
    if (!current) return
    // Whoever zoomed into an incomplete range keeps that view when the rest arrives.
    if (applied.current?.chart === current.chart && hidesOldest(current.chart, current.candle)) applied.current.missingBefore = -Infinity
    const restore = rememberView(current.chart, current.candle)
    current.candle.setData(data.map((candle) => ({ time: toChartTime(candle.time), open: candle.open, high: candle.high, low: candle.low, close: candle.close })))
    current.closes?.setData(data.map((candle) => ({ time: toChartTime(candle.time), value: candle.close })))
    current.volume?.setData(
      data.map((candle) => ({ time: toChartTime(candle.time), value: candle.volume ?? 0, color: `${candle.close >= candle.open ? theme.up : theme.down}80` })),
    )
    restore()
  }, [data, theme, mounted, hasVolume, daily, closesOnly])

  // Overlays: add, update and remove line series to match the prop.
  useEffect(() => {
    const current = handles.current
    if (!current) return
    const wanted = new Set(overlays.map((overlay) => overlay.id))
    for (const [id, series] of current.overlays) {
      if (!wanted.has(id)) {
        current.chart.removeSeries(series)
        current.overlays.delete(id)
      }
    }
    overlays.forEach((overlay, index) => {
      let series = current.overlays.get(overlay.id)
      const options = { color: overlayColor(theme, index), lineWidth: 2 as const, priceLineVisible: false, lastValueVisible: false, crosshairMarkerRadius: 4 }
      if (!series) {
        series = current.chart.addSeries(LineSeries, options, 0)
        current.overlays.set(overlay.id, series)
      } else {
        series.applyOptions(options)
      }
      series.setData(sortedUnique(overlay.data).map((point) => ({ time: toChartTime(point.time), value: point.value })))
    })
  }, [overlays, theme, mounted, hasVolume, daily, closesOnly])

  // Trade markers: shape, position and text carry the side; the colour is neutral ink.
  useEffect(() => {
    const current = handles.current
    if (!current) return
    const list: SeriesMarker<Time>[] = [...markers]
      .sort((a, b) => timeToSeconds(a.time) - timeToSeconds(b.time))
      .map((marker, index) => ({
        time: toChartTime(marker.time),
        position: marker.side === 'buy' ? 'belowBar' : 'aboveBar',
        shape: marker.side === 'buy' ? 'arrowUp' : 'arrowDown',
        color: theme.text,
        text: marker.label ?? (marker.side === 'buy' ? 'B' : 'S'),
        id: marker.id ?? String(index),
      }))
    if (current.markers) current.markers.setMarkers(list)
    else if (list.length > 0) current.markers = createSeriesMarkers(current.candle, list)
  }, [markers, theme, mounted, hasVolume, daily, closesOnly])

  // Visible range: applied when it is picked, and once more when the history it needs has arrived, unless the user
  // zoomed in meanwhile. New bars and quotes leave the view to the user.
  useEffect(() => {
    const current = handles.current
    const last = data[data.length - 1]
    const first = data[0]
    if (!current || !last || !first) return
    const firstSeconds = timeToSeconds(first.time)
    const done = applied.current
    if (done?.chart === current.chart && done.range === activeRange && firstSeconds >= done.missingBefore) return
    const selected = ranges.find((candidate) => candidate.key === activeRange)
    const fromSeconds = selected?.days ? timeToSeconds(last.time) - selected.days * 86400 : null
    const covered = fromSeconds !== null && fromSeconds > firstSeconds
    applied.current = { chart: current.chart, range: activeRange, missingBefore: covered ? -Infinity : firstSeconds }
    if (covered) {
      const from = data.find((candle) => timeToSeconds(candle.time) >= fromSeconds) ?? first
      current.chart.timeScale().setVisibleRange({ from: toChartTime(from.time), to: toChartTime(last.time) })
    } else {
      current.chart.timeScale().fitContent()
    }
  }, [activeRange, ranges, data, mounted, hasVolume, daily, closesOnly])

  const readout = useMemo<Readout | null>(() => {
    const index = hover !== null ? indexByTime.get(hover) : data.length - 1
    if (index === undefined || index < 0) return null
    const candle = data[index]
    if (!candle) return null
    const seconds = timeToSeconds(candle.time)
    return {
      time: formatChartTime(candle.time, daily, timeZone),
      candle,
      previousClose: index > 0 ? (data[index - 1]?.close ?? null) : null,
      overlays: overlays.map((overlay, overlayIndex) => ({
        id: overlay.id,
        name: overlay.name,
        color: overlayColor(theme, overlayIndex),
        value: overlayMaps[overlayIndex]?.get(seconds) ?? null,
      })),
    }
  }, [hover, indexByTime, data, daily, timeZone, overlays, overlayMaps, theme])

  const price = (value: number | null | undefined) => formatNumber(value, { decimals })

  const table = useMemo(() => {
    const limited = limitRows(data)
    return {
      caption: `Price data${typeof title === 'string' ? ` for ${title}` : ''}`,
      columns: [daily ? 'Date' : 'Time', ...(closesOnly ? [] : ['Open', 'High', 'Low']), 'Close', ...(hasVolume ? ['Volume'] : []), ...overlays.map((overlay) => overlay.name), ...(markers.length > 0 ? ['Trades'] : [])],
      note: limited.note,
      rows: limited.rows.map((candle) => {
        const seconds = timeToSeconds(candle.time)
        return [
          formatChartTime(candle.time, daily, timeZone),
          ...(closesOnly ? [] : [price(candle.open), price(candle.high), price(candle.low)]),
          price(candle.close),
          ...(hasVolume ? [formatNumber(candle.volume ?? null, { decimals: 0 })] : []),
          ...overlayMaps.map((map) => price(map.get(seconds))),
          ...(markers.length > 0
            ? [
                markers
                  .filter((marker) => timeToSeconds(marker.time) === seconds)
                  .map((marker) => marker.label ?? (marker.side === 'buy' ? 'Buy' : 'Sell'))
                  .join(', '),
              ]
            : []),
        ]
      }),
    }
    // `price` depends only on decimals.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, daily, timeZone, hasVolume, closesOnly, overlays, overlayMaps, markers, title, decimals])

  const legend: LegendItem[] = [
    closesOnly ? { id: 'price', label: 'Closing price', color: theme.textMuted, mark: 'line' } : { id: 'price', label: 'Price (rising / falling)', color: theme.up, color2: theme.down, mark: 'candle' },
    ...overlays.map<LegendItem>((overlay, index) => ({ id: overlay.id, label: index < MAX_OVERLAY_SERIES ? overlay.name : `${overlay.name} (neutral)`, color: overlayColor(theme, index), mark: 'line' })),
    ...(markers.length > 0 ? [{ id: 'markers', label: 'Trades: ▲ B buy, ▼ S sell', color: theme.text, mark: 'rect' as const }] : []),
  ]

  const change = readout && readout.previousClose ? formatChange((readout.candle.close - readout.previousClose) / readout.previousClose, { kind: 'percent' }) : null

  return (
    <ChartFrame
      title={title}
      description={description}
      legend={legend}
      toolbar={
        ranges.length > 1 && hasData ? (
          <SegmentedControl
            aria-label="Chart range"
            size="sm"
            value={activeRange}
            onValueChange={(key) => {
              setLocalRange(key)
              const next = ranges.find((candidate) => candidate.key === key)
              if (next) onRangeChange?.(next)
            }}
            options={ranges.map((item) => ({ value: item.key, label: item.label, title: item.title }))}
          />
        ) : null
      }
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
      {readout ? (
        <div className="tnum pointer-events-none absolute top-1 left-1 z-10 flex max-w-[calc(100%-4.5rem)] flex-wrap items-baseline gap-x-2.5 gap-y-0.5 rounded-sm bg-surface/85 px-1.5 py-0.5 text-xs text-muted" data-testid="price-chart-readout">
          <span className="font-medium text-fg">{readout.time}</span>
          {closesOnly ? null : (
            <>
              <span>O <span className="text-fg">{price(readout.candle.open)}</span></span>
              <span>H <span className="text-fg">{price(readout.candle.high)}</span></span>
              <span>L <span className="text-fg">{price(readout.candle.low)}</span></span>
            </>
          )}
          <span>C <span className="font-medium text-fg">{price(readout.candle.close)}</span></span>
          {change ? (
            <span className={change.direction === 'up' ? 'text-up' : change.direction === 'down' ? 'text-down' : undefined}>{change.full}</span>
          ) : null}
          {hasVolume ? <span>Vol <span className="text-fg">{formatCompact(readout.candle.volume ?? null)}</span></span> : null}
          {readout.overlays.map((overlay) => (
            <span key={overlay.id} className="inline-flex items-baseline gap-1">
              <span className="h-0.5 w-3 self-center rounded-full" style={{ background: overlay.color }} />
              {/* The legend above gives each colour its name. Long names would cover a narrow chart. */}
              <span className="hidden @lg:inline">{overlay.name}</span> <span className="text-fg">{price(overlay.value)}</span>
            </span>
          ))}
        </div>
      ) : null}
      <div ref={container} style={{ height }} className="w-full" data-testid="price-chart-canvas" />
    </ChartFrame>
  )
}
