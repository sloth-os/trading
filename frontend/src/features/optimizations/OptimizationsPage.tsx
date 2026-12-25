/** The list of the user's optimizations. */
import { Link, useNavigate } from 'react-router'

import { formatNumber } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Badge, Button, Card, DataTable, EmptyState, PageHeader, PlusIcon, Time, useConfirm, useCursorPagination, useToast, type Column } from '@/ui'

import { periodOf } from '../backtests/BacktestsPage'
import { RunsNav } from '../backtests/RunsNav'
import { RunStatusBadge } from '../backtests/RunStatus'
import { isActive } from '../backtests/types'
import { usePageWithRows } from '../copilot/usePageWithRows'
import { useOptimizationMutations, useOptimizations } from './api'
import { paramsLabel } from './search'
import { objectiveLabel, type Optimization, type OptimizationSummary } from './types'

export function OptimizationsPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const pager = useCursorPagination(25)
  const optimizations = useOptimizations({ cursor: pager.cursor, limit: pager.limit })
  usePageWithRows(pager, optimizations)
  const { cancel, remove } = useOptimizationMutations()

  const columns: Column<Optimization>[] = [
    {
      id: 'name',
      header: 'Name',
      cell: (row) => (
        <div className="min-w-0">
          <Link to={`/backtests/optimizations/${row.id}`} className="font-medium text-accent-text hover:underline">
            {row.name || `Optimization ${row.id}`}
          </Link>
          {row.config.walk_forward ? <Badge className="ml-2">Walk-forward</Badge> : null}
          <p className="text-xs text-muted">{periodOf((row.config.backtest ?? {}) as Record<string, unknown>)}</p>
        </div>
      ),
    },
    { id: 'status', header: 'Status', cell: (row) => <RunStatusBadge status={row.status} progress={row.progress} /> },
    { id: 'objective', header: 'Objective', hideBelow: 'md', cell: (row) => objectiveLabel(typeof row.config.objective === 'string' ? row.config.objective : undefined) },
    { id: 'grid', header: 'Grid', align: 'right', hideBelow: 'md', cell: (row) => formatNumber((row.summary as OptimizationSummary).grid_size, { decimals: 0 }) },
    {
      id: 'best',
      header: 'Best parameters',
      hideBelow: 'lg',
      cell: (row) => {
        const best = (row.summary as OptimizationSummary).best_params
        return best ? <span className="font-mono text-xs">{paramsLabel(best)}</span> : <span className="text-muted">—</span>
      },
    },
    { id: 'created', header: 'Started', hideBelow: 'lg', nowrap: true, cell: (row) => <Time value={row.created_at} format="relative" /> },
  ]

  return (
    <>
      <PageHeader
        title="Backtests"
        name="Optimizations"
        description="Parameter searches with an in-sample / out-of-sample split and overfitting checks."
        actions={
          <Button asChild variant="primary" leftIcon={<PlusIcon size={14} />}>
            <Link to="/backtests/optimizations/new">New optimization</Link>
          </Button>
        }
      />
      <RunsNav />
      <Card flush>
        <DataTable
          caption="Optimizations"
          columns={columns}
          rows={optimizations.data?.items}
          rowKey={(row) => row.id}
          loading={optimizations.isPending}
          refreshing={optimizations.isFetching && !optimizations.isPending}
          error={optimizations.error}
          onRetry={() => void optimizations.refetch()}
          pagination={pager.bind(optimizations.data, optimizations.isFetching)}
          empty={
            <EmptyState
              title="No optimizations yet"
              description="Search the parameter ranges a strategy declares and see which sets hold up on data the search never saw."
              action={
                <Button asChild variant="primary">
                  <Link to="/backtests/optimizations/new">Run an optimization</Link>
                </Button>
              }
            />
          }
          rowActions={(row) => [
            { label: 'Open', onSelect: () => void navigate(`/backtests/optimizations/${row.id}`) },
            ...(isActive(row.status) ? [{ label: 'Cancel', onSelect: () => announce(cancel.mutateAsync(row.id), { onSuccess: () => toast.info('Cancel requested'), onError: (error) => toast.error('Could not cancel the optimization', error) }) }] : []),
            {
              label: 'Delete',
              tone: 'danger' as const,
              onSelect: async () => {
                const ok = await confirm({ title: `Delete ${row.name || `optimization ${row.id}`}?`, description: 'The trial table and the report are removed. The strategy is not affected.', confirmLabel: 'Delete optimization', tone: 'danger' })
                if (ok) announce(remove.mutateAsync(row.id), { onSuccess: () => toast.success('Optimization deleted'), onError: (error) => toast.error('Could not delete the optimization', error) })
              },
            },
          ]}
        />
      </Card>
    </>
  )
}
