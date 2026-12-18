/**
 * Ranked horizontal bars for comparing a handful of named values (contribution per symbol, usage per model).
 * It is a table: the label and the figure are text, the bar is a redundant visual in a middle column, so no
 * separate table view is needed. One hue for magnitudes; signed lists grow left and right from a zero line
 * and every figure carries its sign and an arrow.
 */
import type { ReactNode } from 'react'

import { cn } from '@/lib/cn'
import { ARROWS, formatNumber } from '@/lib/format/number'
import { EmptyState, ErrorState, Skeleton } from '@/ui'

import { useChartTheme } from './theme'

export interface BarListItem {
  id: string
  label: ReactNode
  value: number
  /** The figure as text; defaults to `formatValue(value)`. */
  display?: string
  /** Secondary text under the label. */
  hint?: ReactNode
}

export interface BarListProps {
  /** Names the table for assistive technology. */
  caption: string
  items: readonly BarListItem[]
  /** Column headers (visually hidden). */
  labelHeader?: string
  valueHeader?: string
  /** Values can be negative: bars grow from a centre zero line in the gain / loss hues. */
  signed?: boolean
  formatValue?: (value: number) => string
  /** Show at most this many rows; the rest are summed into "Other" (unsigned lists only). */
  maxItems?: number
  loading?: boolean
  error?: unknown
  onRetry?: () => void
  emptyState?: ReactNode
  className?: string
}

export function BarList({
  caption,
  items,
  labelHeader = 'Name',
  valueHeader = 'Value',
  signed = false,
  formatValue,
  maxItems,
  loading = false,
  error,
  onRetry,
  emptyState,
  className,
}: BarListProps) {
  const theme = useChartTheme()
  const format = formatValue ?? ((value: number) => formatNumber(value, { decimals: 2, sign: signed ? 'always' : 'auto' }))

  if (error) return <ErrorState error={error} onRetry={onRetry} compact className={className} />
  if (loading && items.length === 0) {
    return (
      <div className={cn('flex flex-col gap-2', className)} aria-busy="true" aria-label={`Loading ${caption}`}>
        {[0, 1, 2, 3].map((row) => (
          <Skeleton key={row} className="h-5" style={{ width: `${90 - row * 15}%` }} />
        ))}
      </div>
    )
  }
  if (items.length === 0) return <div className={className}>{emptyState ?? <EmptyState title="Nothing to compare yet" compact />}</div>

  let rows: BarListItem[] = [...items]
  if (!signed && maxItems && rows.length > maxItems) {
    const kept = rows.slice(0, maxItems - 1)
    const rest = rows.slice(maxItems - 1)
    rows = [...kept, { id: '__other', label: `Other (${rest.length})`, value: rest.reduce((sum, item) => sum + item.value, 0) }]
  }
  const scale = Math.max(...rows.map((item) => Math.abs(item.value)), 0) || 1

  return (
    <table className={cn('w-full border-collapse text-sm', className)}>
      <caption className="sr-only">{caption}</caption>
      <thead className="sr-only">
        <tr>
          <th scope="col">{labelHeader}</th>
          <th scope="col">Bar</th>
          <th scope="col">{valueHeader}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((item) => {
          const share = Math.min(1, Math.abs(item.value) / scale)
          const direction = item.value > 0 ? 'up' : item.value < 0 ? 'down' : 'flat'
          const color = item.id === '__other' ? theme.other : signed ? (direction === 'down' ? theme.down : theme.up) : (theme.categorical[0] as string)
          return (
            <tr key={item.id}>
              <th scope="row" className="max-w-40 py-1 pr-3 text-left align-middle font-normal text-fg">
                <div className="truncate">{item.label}</div>
                {item.hint ? <div className="truncate text-xs text-muted">{item.hint}</div> : null}
              </th>
              <td aria-hidden="true" className="w-full py-1 align-middle">
                {signed ? (
                  <div className="relative h-3">
                    <div className="absolute inset-y-[-3px] left-1/2 w-px bg-chart-axis" />
                    <div
                      className="absolute inset-y-0 rounded-[2px]"
                      style={{ background: color, width: `${share * 50}%`, ...(item.value < 0 ? { right: '50%' } : { left: '50%' }) }}
                    />
                  </div>
                ) : (
                  <div className="h-3 rounded-[2px] bg-surface-2">
                    <div className="h-3 rounded-[2px]" style={{ background: color, width: `${Math.max(share * 100, item.value ? 1 : 0)}%` }} />
                  </div>
                )}
              </td>
              <td className="tnum py-1 pl-3 text-right align-middle whitespace-nowrap text-fg">
                {signed && direction !== 'flat' ? (
                  <span aria-hidden="true" className={cn('mr-1 text-[0.7em]', direction === 'up' ? 'text-up' : 'text-down')}>
                    {ARROWS[direction]}
                  </span>
                ) : null}
                {item.display ?? format(item.value)}
              </td>
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}
