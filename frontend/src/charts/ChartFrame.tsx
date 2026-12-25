/**
 * The shared frame of every chart: title, legend, controls, the plot, a table view of the same data and the
 * loading / empty / error states. Text is always in text colours; identity comes from the mark beside it.
 */
import { useId, useState, type ReactNode } from 'react'

import { cn } from '@/lib/cn'
import { Button, ChartIcon, EmptyState, ErrorState, Spinner, TableIcon } from '@/ui'

export interface LegendItem {
  id: string
  label: ReactNode
  color: string
  /** `line` for line series, `thin` for hairlines, `rect` for bars and areas, `candle` for the price series. */
  mark?: 'line' | 'thin' | 'rect' | 'candle'
  /** Second colour for the candle mark (falling). */
  color2?: string
}

export interface ChartTable {
  caption: string
  columns: readonly string[]
  /** Already formatted cells; the first cell of each row is its header. */
  rows: readonly (readonly string[])[]
  /** Shown above the table, for example when only the latest rows are listed. */
  note?: string
}

export interface ChartFrameProps {
  title: ReactNode
  description?: ReactNode
  legend?: readonly LegendItem[]
  /** Controls beside the table toggle (a range selector). */
  toolbar?: ReactNode
  table: ChartTable
  /** Show the table first (also forced when the plot cannot be drawn). */
  forceTable?: boolean
  forceTableReason?: string
  loading?: boolean
  /** A refetch is running: keep the frame and dim the plot. */
  refreshing?: boolean
  error?: unknown
  onRetry?: () => void
  /** True when there is nothing to plot. */
  empty?: boolean
  emptyState?: ReactNode
  /** Minimum height of the plot area in pixels (the frame never clips the axis). */
  height: number
  /** Show the lightweight-charts attribution under the plot. */
  attribution?: boolean
  footer?: ReactNode
  /** The plot itself is accessible (focusable cells with labels): do not hide it from assistive technology. */
  plotAccessible?: boolean
  className?: string
  children: ReactNode
}

export const MAX_TABLE_ROWS = 500

/** Limit a long series to its latest rows for the table view. */
export function limitRows<T>(rows: readonly T[], max: number = MAX_TABLE_ROWS): { rows: readonly T[]; note?: string } {
  if (rows.length <= max) return { rows }
  return { rows: rows.slice(rows.length - max), note: `Showing the latest ${max} of ${rows.length} rows.` }
}

export function Legend({ items, className }: { items: readonly LegendItem[]; className?: string }) {
  return (
    <ul aria-label="Legend" className={cn('flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted', className)}>
      {items.map((item) => (
        <li key={item.id} className="flex min-w-0 items-center gap-1.5">
          {item.mark === 'candle' ? (
            <span aria-hidden="true" className="flex shrink-0 gap-0.5">
              <span className="h-2.5 w-1.5 rounded-[1px]" style={{ background: item.color }} />
              <span className="h-2.5 w-1.5 rounded-[1px]" style={{ background: item.color2 ?? item.color }} />
            </span>
          ) : item.mark === 'rect' ? (
            <span aria-hidden="true" className="h-2.5 w-2.5 shrink-0 rounded-[2px]" style={{ background: item.color }} />
          ) : (
            <span aria-hidden="true" className={cn('w-4 shrink-0 rounded-full', item.mark === 'thin' ? 'h-px' : 'h-0.5')} style={{ background: item.color }} />
          )}
          <span className="min-w-0 wrap-anywhere">{item.label}</span>
        </li>
      ))}
    </ul>
  )
}

export function ChartDataTable({ table, id }: { table: ChartTable; id?: string }) {
  return (
    <div id={id} className="max-h-96 overflow-auto rounded-md border border-line">
      {table.note ? <p className="border-b border-line px-3 py-1.5 text-xs text-muted">{table.note}</p> : null}
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{table.caption}</caption>
        <thead className="sticky top-0 bg-surface-2 text-xs text-muted">
          <tr>
            {table.columns.map((column, index) => (
              <th key={index} scope="col" className={cn('h-8 px-3 font-medium whitespace-nowrap', index === 0 ? 'text-left' : 'text-right')}>
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row, rowIndex) => (
            <tr key={rowIndex} className="border-t border-line">
              {row.map((cell, cellIndex) =>
                cellIndex === 0 ? (
                  <th key={cellIndex} scope="row" className="px-3 py-1.5 text-left font-normal whitespace-nowrap text-fg">
                    {cell}
                  </th>
                ) : (
                  <td key={cellIndex} className="tnum px-3 py-1.5 text-right whitespace-nowrap text-fg">
                    {cell}
                  </td>
                ),
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** Required by the Apache-2.0 notice of TradingView Lightweight Charts wherever its charts are shown. */
export function LightweightChartsAttribution({ className }: { className?: string }) {
  return (
    <p className={cn('text-2xs text-subtle', className)}>
      Charts by{' '}
      <a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer" className="underline underline-offset-2 hover:text-fg">
        TradingView Lightweight Charts™
      </a>
      , © TradingView, Inc.
    </p>
  )
}

export function ChartFrame({
  title,
  description,
  legend,
  toolbar,
  table,
  forceTable = false,
  forceTableReason,
  loading = false,
  refreshing = false,
  error,
  onRetry,
  empty = false,
  emptyState,
  height,
  attribution = false,
  footer,
  plotAccessible = false,
  className,
  children,
}: ChartFrameProps) {
  const [wantTable, setWantTable] = useState(false)
  const tableId = useId()
  const titleId = useId()
  const showTable = wantTable || forceTable
  const blocked = Boolean(error) || empty || (loading && table.rows.length === 0)

  return (
    <figure aria-labelledby={titleId} className={cn('m-0 flex min-w-0 flex-col gap-2', className)}>
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <figcaption id={titleId} className="min-w-0">
          <div className="text-sm font-semibold text-fg">{title}</div>
          {description ? <div className="mt-0.5 text-xs text-muted">{description}</div> : null}
        </figcaption>
        <div className="flex flex-wrap items-center gap-2">
          {toolbar}
          {!blocked ? (
            <Button
              size="sm"
              variant="ghost"
              aria-pressed={showTable}
              aria-controls={showTable ? tableId : undefined}
              disabled={forceTable}
              onClick={() => setWantTable((current) => !current)}
              leftIcon={showTable ? <ChartIcon size={14} /> : <TableIcon size={14} />}
            >
              {showTable ? 'Show chart' : 'Show data table'}
            </Button>
          ) : null}
        </div>
      </div>
      {legend && legend.length > 0 && !blocked ? <Legend items={legend} /> : null}

      {error ? (
        <div style={{ minHeight: height }} className="flex items-center justify-center rounded-md border border-line">
          <ErrorState error={error} onRetry={onRetry} title="Could not load the chart" compact />
        </div>
      ) : loading && table.rows.length === 0 ? (
        <div style={{ minHeight: height }} className="flex items-center justify-center rounded-md border border-line text-muted">
          <Spinner label="Loading chart" size={20} />
        </div>
      ) : empty ? (
        <div style={{ minHeight: height }} className="flex items-center justify-center rounded-md border border-line">
          {emptyState ?? <EmptyState title="No data to show yet" compact />}
        </div>
      ) : (
        <>
          {forceTable && forceTableReason ? <p className="text-xs text-muted">{forceTableReason}</p> : null}
          <div hidden={showTable} aria-hidden={plotAccessible ? undefined : true} className={cn('@container relative min-w-0', refreshing && 'opacity-60 transition-opacity')}>
            {children}
          </div>
          {showTable ? <ChartDataTable table={table} id={tableId} /> : null}
          {attribution && !showTable ? <LightweightChartsAttribution /> : null}
        </>
      )}
      {footer}
    </figure>
  )
}
