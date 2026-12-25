/** One quiet line for a page that goes on showing its data after a refresh in the background failed. */
import type { UseQueryResult } from '@tanstack/react-query'
import type { ReactNode } from 'react'

import { cn } from '@/lib/cn'

import { Button } from './Button'
import { Time } from './Display'
import { RefreshIcon, WarningIcon } from './icons'
import { keepPlace } from './keepPlace'

export interface RefreshLineProps {
  children: ReactNode
  onRetry?: () => void
  retrying?: boolean
  className?: string
}

/** The line itself, for parts that get an error instead of a query (tables). */
export function RefreshLine({ children, onRetry, retrying = false, className }: RefreshLineProps) {
  return (
    <div role="status" className={cn('flex flex-wrap items-center gap-x-2 text-xs text-muted', className)}>
      <span className="inline-flex min-h-7 items-center gap-2">
        <WarningIcon size={14} className="shrink-0 text-warning" />
        <span>{children}</span>
      </span>
      {onRetry ? (
        <Button ref={keepPlace} size="sm" variant="ghost" leftIcon={<RefreshIcon size={14} />} loading={retrying} onClick={onRetry}>
          Try again
        </Button>
      ) : null}
    </div>
  )
}

export type RefreshableQuery = Pick<UseQueryResult, 'data' | 'error' | 'dataUpdatedAt' | 'isFetching' | 'refetch'>

export interface RefreshFailedProps {
  /** The queries behind what is shown. One that has no data yet shows its own error instead. */
  queries: readonly RefreshableQuery[]
  className?: string
}

export function RefreshFailed({ queries, className }: RefreshFailedProps) {
  const failed = queries.filter((query) => query.error && query.data !== undefined)
  if (failed.length === 0) return null
  const since = Math.min(...failed.map((query) => query.dataUpdatedAt))
  return (
    <RefreshLine onRetry={() => failed.forEach((query) => void query.refetch())} retrying={failed.some((query) => query.isFetching)} className={className}>
      Could not refresh. Shown as of <Time value={new Date(since).toISOString()} seconds />.
    </RefreshLine>
  )
}
