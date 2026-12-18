/**
 * A word-sized trend line for stat tiles and table cells. No axes and no interaction by design: the number
 * beside it carries the value, the line only shows the shape. The points are also available to assistive
 * technology as a visually hidden table.
 */
import { useMemo } from 'react'

import { cn } from '@/lib/cn'
import { formatNumber } from '@/lib/format/number'

import { useChartTheme } from './theme'

export interface SparklineProps {
  /** Values in time order. Non-finite values are skipped. */
  data: readonly number[]
  /** What the line shows, for example "Equity, last 30 days". Required: it names the image and the table. */
  label: string
  width?: number
  height?: number
  /**
   * `neutral` (default) draws in the first series colour; `direction` uses the gain / loss hue of the change
   * from the first to the last point (pair it with a signed figure: colour is never the only cue).
   */
  tone?: 'neutral' | 'direction'
  /** Mark the last point with a dot. */
  showLast?: boolean
  formatValue?: (value: number) => string
  className?: string
}

const MAX_TABLE_POINTS = 60

export function Sparkline({ data, label, width = 96, height = 28, tone = 'neutral', showLast = true, formatValue, className }: SparklineProps) {
  const theme = useChartTheme()
  const values = useMemo(() => data.filter((value) => Number.isFinite(value)), [data])
  const format = formatValue ?? ((value: number) => formatNumber(value, { decimals: 2 }))

  if (values.length < 2) {
    return (
      <span className={cn('inline-block text-xs text-subtle', className)} style={{ width, height, lineHeight: `${height}px` }} aria-label={`${label}: not enough data`}>
        {'\u2014'}
      </span>
    )
  }

  const first = values[0] as number
  const last = values[values.length - 1] as number
  let min = first
  let max = first
  for (const value of values) {
    if (value < min) min = value
    if (value > max) max = value
  }
  const pad = 3
  const span = max - min || 1
  const x = (index: number) => pad + (index * (width - 2 * pad)) / (values.length - 1)
  const y = (value: number) => (max === min ? height / 2 : pad + ((max - value) * (height - 2 * pad)) / span)
  const points = values.map((value, index) => `${x(index).toFixed(1)},${y(value).toFixed(1)}`).join(' ')
  const color = tone === 'direction' ? (last > first ? theme.up : last < first ? theme.down : theme.other) : (theme.categorical[0] as string)
  const summary = `${label}: from ${format(first)} to ${format(last)}, low ${format(min)}, high ${format(max)}`
  const step = Math.max(1, Math.ceil(values.length / MAX_TABLE_POINTS))

  return (
    <span className={cn('relative inline-block align-middle', className)} style={{ width, height }}>
      <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={summary} className="block overflow-visible">
        <polyline points={points} fill="none" stroke={color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        {showLast ? <circle cx={x(values.length - 1)} cy={y(last)} r={2.5} fill={color} stroke={theme.surface} strokeWidth={1} /> : null}
      </svg>
      <table className="sr-only">
        <caption>{label}</caption>
        <thead>
          <tr>
            <th scope="col">Point</th>
            <th scope="col">Value</th>
          </tr>
        </thead>
        <tbody>
          {values.map((value, index) =>
            index % step === 0 || index === values.length - 1 ? (
              <tr key={index}>
                <th scope="row">{index + 1}</th>
                <td>{format(value)}</td>
              </tr>
            ) : null,
          )}
        </tbody>
      </table>
    </span>
  )
}
