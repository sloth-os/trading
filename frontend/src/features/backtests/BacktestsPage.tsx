/** The list of the user's backtests with their status and headline figures. */
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { formatDate, formatNumber } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Button, Card, Change, DataTable, EmptyState, NotGiven, PageHeader, PlusIcon, Select, Time, useConfirm, useCursorPagination, useToast, type Column } from '@/ui'

import { usePageWithRows } from '../copilot/usePageWithRows'
import { useBacktestMutations, useBacktests } from './api'
import { tooShortFor } from './metrics'
import { RunsNav } from './RunsNav'
import { RunStatusBadge } from './RunStatus'
import { isActive, type Backtest, type Metrics, type RunStatus } from './types'

type Filter = 'all' | RunStatus

export function periodOf(config: Record<string, unknown>): string {
  const start = typeof config.start === 'string' ? formatDate(config.start) : '?'
  const end = typeof config.end === 'string' ? formatDate(config.end) : 'latest'
  return `${start} to ${end}`
}

const sharpeCell = (metrics: Metrics) => (typeof metrics.sharpe === 'number' ? formatNumber(metrics.sharpe, { decimals: 2 }) : <NotGiven reason={tooShortFor('sharpe', metrics)} />)

export function BacktestsPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const [filter, setFilter] = useState<Filter>('all')
  const pager = useCursorPagination(25)
  const backtests = useBacktests({ status: filter === 'all' ? undefined : filter, cursor: pager.cursor, limit: pager.limit })
  usePageWithRows(pager, backtests)
  const { cancel, remove } = useBacktestMutations()

  const columns: Column<Backtest>[] = [
    {
      id: 'name',
      header: 'Name',
      cell: (row) => (
        <div className="min-w-0">
          <Link to={`/backtests/${row.id}`} className="font-medium text-accent-text hover:underline">
            {row.name || `Backtest ${row.id}`}
          </Link>
          <p className="text-xs text-muted">
            {row.strategy_version ? `Version ${row.strategy_version} · ` : ''}
            {periodOf(row.config)}
          </p>
        </div>
      ),
    },
    { id: 'status', header: 'Status', cell: (row) => <RunStatusBadge status={row.status} progress={row.progress} /> },
    { id: 'return', header: 'Total return', align: 'right', cell: (row) => <Change value={(row.metrics as Metrics).total_return} kind="percent" /> },
    { id: 'sharpe', header: 'Sharpe', align: 'right', hideBelow: 'md', cell: (row) => sharpeCell(row.metrics as Metrics) },
    { id: 'drawdown', header: 'Max drawdown', align: 'right', hideBelow: 'md', cell: (row) => <Change value={(row.metrics as Metrics).max_drawdown} kind="percent" /> },
    { id: 'trades', header: 'Trades', align: 'right', hideBelow: 'lg', cell: (row) => formatNumber((row.metrics as Metrics).trades, { decimals: 0 }) },
    { id: 'created', header: 'Started', hideBelow: 'lg', nowrap: true, cell: (row) => <Time value={row.created_at} format="relative" /> },
  ]

  return (
    <>
      <PageHeader
        title="Backtests"
        description="Evidence for a strategy: how its rules would have traded over history, with costs, against a benchmark."
        actions={
          <Button asChild variant="primary" leftIcon={<PlusIcon size={14} />}>
            <Link to="/backtests/new">New backtest</Link>
          </Button>
        }
      />
      <RunsNav />
      <div className="mb-3 w-44">
        <Select
          aria-label="Filter by status"
          value={filter}
          onValueChange={(next) => {
            setFilter(next)
            pager.reset()
          }}
          options={[
            { value: 'all', label: 'All statuses' },
            { value: 'running', label: 'Running' },
            { value: 'queued', label: 'Queued' },
            { value: 'done', label: 'Done' },
            { value: 'failed', label: 'Failed' },
            { value: 'canceled', label: 'Canceled' },
          ]}
        />
      </div>
      <Card flush>
        <DataTable
          caption="Backtests"
          columns={columns}
          rows={backtests.data?.items}
          rowKey={(row) => row.id}
          loading={backtests.isPending}
          refreshing={backtests.isFetching && !backtests.isPending}
          error={backtests.error}
          onRetry={() => void backtests.refetch()}
          pagination={pager.bind(backtests.data, backtests.isFetching)}
          empty={
            filter !== 'all' ? (
              <EmptyState compact title="No backtest has this status" />
            ) : (
              <EmptyState
                title="No backtests yet"
                description="Pick a strategy and a period to see how its rules would have traded."
                action={
                  <Button asChild variant="primary">
                    <Link to="/backtests/new">Run a backtest</Link>
                  </Button>
                }
              />
            )
          }
          rowActions={(row) => [
            { label: 'Open', onSelect: () => void navigate(`/backtests/${row.id}`) },
            { label: 'Run again', onSelect: () => void navigate(`/backtests/new?from=${row.id}`) },
            ...(isActive(row.status) ? [{ label: 'Cancel', onSelect: () => announce(cancel.mutateAsync(row.id), { onSuccess: () => toast.info('Cancel requested'), onError: (error) => toast.error('Could not cancel the backtest', error) }) }] : []),
            {
              label: 'Delete',
              tone: 'danger' as const,
              onSelect: async () => {
                const ok = await confirm({ title: `Delete ${row.name || `backtest ${row.id}`}?`, description: 'The result and its charts are removed. The strategy is not affected.', confirmLabel: 'Delete backtest', tone: 'danger' })
                if (ok) announce(remove.mutateAsync(row.id), { onSuccess: () => toast.success('Backtest deleted'), onError: (error) => toast.error('Could not delete the backtest', error) })
              },
            },
          ]}
        />
      </Card>
    </>
  )
}
