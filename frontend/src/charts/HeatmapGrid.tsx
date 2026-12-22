/**
 * A grid of coloured cells for a value over two categories.
 * - `diverging`: signed values around a neutral midpoint (monthly returns). The positive and negative hues
 *   follow the user's up / down convention; cells and tooltips also carry the sign.
 * - `sequential`: magnitudes on one hue (a parameter sweep).
 * Cells are focusable and labelled, a tooltip shows the exact value, the legend explains the scale and the
 * frame offers the same data as a table.
 */
import { useMemo, useState, type ReactNode } from 'react'

import { cn } from '@/lib/cn'
import { formatNumber } from '@/lib/format/number'

import { ChartFrame, type ChartTable } from './ChartFrame'
import { inkOn, rampColor } from './palette'
import { useChartTheme, type ChartTheme } from './theme'

export interface HeatmapGridProps {
  title: ReactNode
  description?: ReactNode
  variant: 'diverging' | 'sequential'
  /** Row labels, top to bottom (years, parameter values). */
  rows: readonly string[]
  /** Column labels, left to right (months, parameter values). */
  columns: readonly string[]
  /** `values[row][column]`; null or a missing entry is "no data". */
  values: readonly (readonly (number | null | undefined)[])[]
  /** Names of the two dimensions, used in headers, labels and the table. */
  rowLabel?: string
  columnLabel?: string
  /** Write the two names along the grid: needed where the row and column labels do not explain themselves (numbers). */
  axisNames?: boolean
  /** What a cell measures, for the legend: "Monthly return", "Sharpe ratio". */
  valueLabel?: string
  formatValue?: (value: number) => string
  /** Print the value inside each cell (default: when there are at most 12 columns). */
  showValues?: boolean
  /** Fix the scale instead of deriving it from the data: `[min, max]` (sequential) or the absolute maximum (diverging). */
  domain?: readonly [number, number] | number
  /** Highlight one cell with an outline (the selected parameter pair). */
  highlight?: { row: number; column: number } | null
  onCellClick?: (cell: { row: number; column: number; value: number | null }) => void
  loading?: boolean
  error?: unknown
  onRetry?: () => void
  emptyState?: ReactNode
  className?: string
}

interface Scale {
  min: number
  max: number
  color: (value: number) => string
  legend: { color: string }[]
  legendLabels: [string, string, string]
}

function buildScale(variant: 'diverging' | 'sequential', flat: readonly number[], domain: HeatmapGridProps['domain'], theme: ChartTheme, format: (value: number) => string): Scale {
  if (variant === 'diverging') {
    const dataMax = flat.reduce((max, value) => Math.max(max, Math.abs(value)), 0)
    const limit = (typeof domain === 'number' ? Math.abs(domain) : domain ? Math.max(Math.abs(domain[0]), Math.abs(domain[1])) : dataMax) || 1
    return {
      min: -limit,
      max: limit,
      color: (value) => (value === 0 ? theme.divergingMid : rampColor(value > 0 ? theme.positiveRamp : theme.negativeRamp, Math.min(0.999, Math.abs(value) / limit))),
      legend: [...[...theme.negativeRamp].reverse(), theme.divergingMid, ...theme.positiveRamp].map((color) => ({ color })),
      legendLabels: [format(-limit), format(0), format(limit)],
    }
  }
  let min = Array.isArray(domain) ? (domain[0] as number) : flat.reduce((low, value) => Math.min(low, value), Infinity)
  let max = Array.isArray(domain) ? (domain[1] as number) : flat.reduce((high, value) => Math.max(high, value), -Infinity)
  if (!Number.isFinite(min) || !Number.isFinite(max)) {
    min = 0
    max = 1
  }
  const span = max - min || 1
  return {
    min,
    max,
    color: (value) => rampColor(theme.sequential, Math.min(0.999, (value - min) / span)),
    legend: theme.sequential.map((color) => ({ color })),
    legendLabels: [format(min), '', format(max)],
  }
}

export function HeatmapGrid({
  title,
  description,
  variant,
  rows,
  columns,
  values,
  rowLabel = 'Row',
  columnLabel = 'Column',
  axisNames = false,
  valueLabel = 'Value',
  formatValue,
  showValues,
  domain,
  highlight,
  onCellClick,
  loading = false,
  error,
  onRetry,
  emptyState,
  className,
}: HeatmapGridProps) {
  const theme = useChartTheme()
  const [active, setActive] = useState<{ row: number; column: number } | null>(null)
  const format = useMemo(
    () => formatValue ?? ((value: number) => formatNumber(value, { decimals: 2, sign: variant === 'diverging' ? 'always' : 'auto' })),
    [formatValue, variant],
  )
  const cell = (row: number, column: number): number | null => {
    const value = values[row]?.[column]
    return typeof value === 'number' && Number.isFinite(value) ? value : null
  }
  const flat = useMemo(() => values.flatMap((row) => row.filter((value): value is number => typeof value === 'number' && Number.isFinite(value))), [values])
  const scale = useMemo(() => buildScale(variant, flat, domain, theme, format), [variant, flat, domain, theme, format])
  const withValues = showValues ?? columns.length <= 12

  const table: ChartTable = {
    caption: axisNames ? `${valueLabel} by ${rowLabel} and ${columnLabel}` : `${valueLabel} by ${rowLabel.toLowerCase()} and ${columnLabel.toLowerCase()}`,
    columns: [rowLabel, ...columns],
    rows: rows.map((label, rowIndex) => [label, ...columns.map((_, columnIndex) => {
      const value = cell(rowIndex, columnIndex)
      return value === null ? '\u2014' : format(value)
    })]),
  }

  const activeValue = active ? cell(active.row, active.column) : null

  return (
    <ChartFrame
      title={title}
      description={description}
      table={table}
      loading={loading}
      error={error}
      onRetry={onRetry}
      empty={flat.length === 0}
      emptyState={emptyState}
      height={Math.max(120, rows.length * 30 + (axisNames ? 46 : 28))}
      plotAccessible
      className={className}
      footer={
        flat.length > 0 && !error ? (
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted" data-testid="heatmap-legend">
            <span>{valueLabel}:</span>
            <span className="tnum">{scale.legendLabels[0]}</span>
            <span aria-hidden="true" className="flex overflow-hidden rounded-[2px] border border-line">
              {scale.legend.map((step, index) => (
                <span key={index} className="h-3 w-4" style={{ background: step.color }} />
              ))}
            </span>
            <span className="tnum">{scale.legendLabels[2]}</span>
            {variant === 'diverging' ? <span>(neutral at {scale.legendLabels[1]}; ▲ positive, ▼ negative)</span> : <span>(darker or brighter means more)</span>}
            <span aria-hidden="true" className="ml-2 inline-block h-3 w-4 rounded-[2px] border border-dashed border-line-strong" />
            <span>no data</span>
          </div>
        ) : null
      }
    >
      <div className="relative overflow-x-auto" onMouseLeave={() => setActive(null)}>
        <div
          role="grid"
          aria-label={table.caption}
          aria-rowcount={rows.length + 1}
          aria-colcount={columns.length + 1}
          className="grid min-w-max gap-0.5 text-xs"
          style={{ gridTemplateColumns: `max-content repeat(${columns.length}, minmax(2.25rem, 1fr))` }}
        >
          {axisNames ? (
            <div aria-hidden="true" className="px-1 text-center text-2xs font-medium text-fg" style={{ gridColumn: '2 / -1' }}>
              {columnLabel} {'\u2192'}
            </div>
          ) : null}
          <div role="row" className="contents">
            <div role="columnheader" className={cn('text-left text-2xs', axisNames ? 'pr-2 font-medium text-fg' : 'px-1')}>
              {axisNames ? (
                <>
                  {rowLabel} <span aria-hidden="true">{'\u2193'}</span>
                </>
              ) : (
                <span className="sr-only">{rowLabel}</span>
              )}
            </div>
            {columns.map((column) => (
              <div key={column} role="columnheader" className="px-1 pb-0.5 text-center text-2xs text-muted">
                {column}
              </div>
            ))}
          </div>
          {rows.map((rowName, rowIndex) => (
            <div role="row" key={rowName} className="contents">
              <div role="rowheader" className="tnum flex items-center pr-2 text-xs text-muted">
                {rowName}
              </div>
              {columns.map((columnName, columnIndex) => {
                const value = cell(rowIndex, columnIndex)
                const fill = value === null ? null : scale.color(value)
                const isHighlighted = highlight?.row === rowIndex && highlight.column === columnIndex
                const label = `${rowLabel} ${rowName}, ${axisNames ? columnLabel : columnLabel.toLowerCase()} ${columnName}: ${value === null ? 'no data' : format(value)}`
                return (
                  <div
                    key={columnName}
                    role="gridcell"
                    tabIndex={0}
                    aria-label={label}
                    aria-selected={isHighlighted || undefined}
                    data-row={rowIndex}
                    data-column={columnIndex}
                    onMouseEnter={() => setActive({ row: rowIndex, column: columnIndex })}
                    onFocus={() => setActive({ row: rowIndex, column: columnIndex })}
                    onBlur={() => setActive(null)}
                    onClick={onCellClick ? () => onCellClick({ row: rowIndex, column: columnIndex, value }) : undefined}
                    onKeyDown={(event) => {
                      if (onCellClick && (event.key === 'Enter' || event.key === ' ')) {
                        event.preventDefault()
                        onCellClick({ row: rowIndex, column: columnIndex, value })
                      }
                    }}
                    className={cn(
                      'tnum flex h-7 items-center justify-center rounded-[3px] text-2xs focus-visible:outline-2 focus-visible:outline-offset-1',
                      fill === null && 'border border-dashed border-line-strong',
                      isHighlighted && 'ring-2 ring-fg ring-offset-1 ring-offset-surface',
                      onCellClick && 'cursor-pointer',
                    )}
                    style={fill ? { background: fill, color: inkOn(fill) } : undefined}
                  >
                    {withValues && value !== null ? <span aria-hidden="true">{format(value)}</span> : null}
                  </div>
                )
              })}
            </div>
          ))}
        </div>
      </div>
      <p role="status" className="mt-1.5 min-h-4 text-xs text-muted" data-testid="heatmap-tooltip">
        {active ? (
          <>
            <span className="font-medium text-fg">
              {axisNames ? `${rowLabel} ${rows[active.row]} · ${columnLabel} ${columns[active.column]}` : `${rows[active.row]} · ${columns[active.column]}`}
            </span>{' '}
            {valueLabel.toLowerCase()} <span className="tnum font-medium text-fg">{activeValue === null ? 'no data' : format(activeValue)}</span>
          </>
        ) : (
          'Point at or focus a cell to read its exact value.'
        )}
      </p>
    </ChartFrame>
  )
}
