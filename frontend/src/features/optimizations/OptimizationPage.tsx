/** One optimization, addressable by URL: progress, then candidates in and out of sample, the surface and warnings. */
import { useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { HeatmapGrid } from '@/charts'
import { isApiError } from '@/lib/api'
import { formatNumber, formatPercent, formatPeriod, MISSING_RATIO_REASON } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Badge, Button, Callout, Card, Change, DataTable, Dialog, DropdownMenu, EmptyState, ErrorState, Field, Input, KeyValueList, MoreIcon, NotGiven, PageHeader, RefreshFailed, Skeleton, useConfirm, useToast, type Column, type MenuItem, type SortState } from '@/ui'

import { periodOf } from '../backtests/BacktestsPage'
import { RunProgress, RunStatusBadge } from '../backtests/RunStatus'
import { againstLuck, TriesCard } from '../backtests/TriesCard'
import { isActive } from '../backtests/types'
import { useJobMessage, useOptimization, useOptimizationMutations } from './api'
import { CandidatesTable } from './CandidatesTable'
import { paramsLabel } from './search'
import { isPercentObjective, objectiveLabel, type OptimizationDetail, type OptimizationSummary, type Trial } from './types'
import { WalkForwardResult } from './WalkForwardResult'

interface ApplyTarget {
  rank: number
  trial: Trial
}

const TRIALS_PER_PAGE = 25

/** The objective has its own column, so the statistic it is computed from does not get a second one. */
export function TrialsTable({ trials, objective, onApply }: { trials: readonly Trial[]; objective: string | undefined; onApply: (target: ApplyTarget) => void }) {
  const [sort, setSort] = useState<SortState | null>(null)
  const [page, setPage] = useState(0)
  const ranked = useMemo(() => trials.map((trial, rank) => ({ trial, rank })), [trials])
  const percent = isPercentObjective(objective)
  const allColumns: Column<ApplyTarget>[] = [
    { id: 'rank', header: 'Rank', hideBelow: 'md', sortValue: (row) => row.rank, cell: (row) => <span className="tnum">{row.rank + 1}</span> },
    {
      id: 'params',
      header: 'Parameters',
      cell: (row) => (
        <span className="flex flex-wrap items-center gap-x-2">
          <span className="font-mono text-xs">{paramsLabel(row.trial.params)}</span>
          {row.trial.error ? (
            <Badge tone="danger" title={row.trial.error}>
              Failed
            </Badge>
          ) : !row.trial.eligible ? (
            <Badge>Too few trades</Badge>
          ) : null}
        </span>
      ),
    },
    {
      id: 'objective',
      header: objectiveLabel(objective),
      align: 'right',
      sortValue: (row) => row.trial.objective,
      cell: (row) => (row.trial.objective === null ? '—' : percent ? formatPercent(row.trial.objective, { sign: 'always' }) : formatNumber(row.trial.objective, { decimals: 2 })),
    },
    { id: 'return', header: 'Return', align: 'right', sortValue: (row) => row.trial.in_sample?.total_return, cell: (row) => <Change value={row.trial.in_sample?.total_return} kind="percent" /> },
    { id: 'sharpe', header: 'Sharpe', align: 'right', hideBelow: 'md', sortValue: (row) => row.trial.in_sample?.sharpe, cell: (row) => (typeof row.trial.in_sample?.sharpe === 'number' ? formatNumber(row.trial.in_sample.sharpe, { decimals: 2 }) : <NotGiven reason={row.trial.in_sample ? MISSING_RATIO_REASON : null} />) },
    { id: 'drawdown', header: 'Max drawdown', align: 'right', hideBelow: 'md', sortValue: (row) => row.trial.in_sample?.max_drawdown, cell: (row) => <Change value={row.trial.in_sample?.max_drawdown} kind="percent" noArrow /> },
    { id: 'trades', header: 'Trades', align: 'right', hideBelow: 'lg', sortValue: (row) => row.trial.in_sample?.trades, cell: (row) => formatNumber(row.trial.in_sample?.trades, { decimals: 0 }) },
  ]
  const repeated = objective === 'sharpe' ? 'sharpe' : objective === 'total_return' ? 'return' : null
  const columns = allColumns.filter((column) => column.id !== repeated)
  const sorted = useMemo(() => {
    const read = sort ? columns.find((column) => column.id === sort.columnId)?.sortValue : undefined
    if (!sort || !read) return ranked
    const direction = sort.direction === 'asc' ? 1 : -1
    return [...ranked].sort((a, b) => {
      const left = (read(a) as number | null | undefined) ?? -Infinity
      const right = (read(b) as number | null | undefined) ?? -Infinity
      return (left < right ? -1 : left > right ? 1 : 0) * direction || a.rank - b.rank
    })
    // The column list is rebuilt each render but its sort accessors never change.
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [ranked, sort])
  const pages = Math.max(1, Math.ceil(sorted.length / TRIALS_PER_PAGE))
  const current = Math.min(page, pages - 1)
  const visible = sorted.slice(current * TRIALS_PER_PAGE, (current + 1) * TRIALS_PER_PAGE)
  return (
    <DataTable
      caption="All trials, in-sample statistics"
      columns={columns}
      rows={visible}
      rowKey={(row) => row.rank}
      dense
      sort={sort}
      onSortChange={(next) => {
        setSort(next)
        setPage(0)
      }}
      empty={<EmptyState compact title="No trials" />}
      rowActions={(row) => [{ label: 'Apply to the strategy', onSelect: () => onApply(row), disabled: Boolean(row.trial.error) }]}
      pagination={sorted.length > TRIALS_PER_PAGE ? { hasPrevious: current > 0, hasNext: current < pages - 1, onPrevious: () => setPage(current - 1), onNext: () => setPage(current + 1), page: current + 1, count: visible.length } : undefined}
    />
  )
}

function SurfaceSection({ summary }: { summary: OptimizationSummary }) {
  const surface = summary.surface
  if (!surface || surface.xs.length === 0 || surface.ys.length === 0) return null
  const best = summary.best_params ?? {}
  const column = surface.xs.indexOf(best[surface.x] as number)
  const row = surface.ys.indexOf(best[surface.y] as number)
  const percent = isPercentObjective(summary.objective)
  return (
    <HeatmapGrid
      title="Objective surface"
      description={`${objectiveLabel(summary.objective)} in sample for each pair of ${surface.x} and ${surface.y}. A broad plateau around the best cell is more trustworthy than a lone peak. The best set is outlined.`}
      variant="sequential"
      rows={surface.ys.map(String)}
      columns={surface.xs.map(String)}
      values={surface.z}
      rowLabel={surface.y}
      columnLabel={surface.x}
      axisNames
      valueLabel={objectiveLabel(summary.objective)}
      formatValue={(value) => (percent ? formatPercent(value, { decimals: 1 }) : formatNumber(value, { decimals: 2 }))}
      highlight={row >= 0 && column >= 0 ? { row, column } : null}
    />
  )
}

function Result({ optimization, onApply }: { optimization: OptimizationDetail; onApply: (target: ApplyTarget) => void }) {
  const summary = optimization.summary as OptimizationSummary
  const trials = optimization.trials as unknown as Trial[]
  const top = summary.top ?? []
  const warnings = summary.warnings ?? []
  const best = summary.best_params ?? null
  const luck = againstLuck(optimization.tries)
  if (summary.walk_forward && optimization.walk_forward) {
    const benchmark = (optimization.config.backtest as { benchmark?: string | null } | undefined)?.benchmark ?? null
    return (
      <WalkForwardResult
        summary={{ ...summary, walk_forward: summary.walk_forward }}
        report={optimization.walk_forward}
        benchmark={benchmark}
        tries={optimization.tries}
        onApplyBest={best && trials[0] ? () => onApply({ rank: 0, trial: trials[0] as Trial }) : undefined}
      >
        <SurfaceSection summary={summary} />
        <Card title="All trials of the last window" description="Every parameter set tried on the last training part, best first." flush>
          <TrialsTable trials={trials} objective={summary.objective} onApply={onApply} />
        </Card>
      </WalkForwardResult>
    )
  }
  return (
    <div className="flex flex-col gap-4">
      <Card
        title="Search result"
        actions={
          best && trials[0] ? (
            <Button variant="primary" onClick={() => onApply({ rank: 0, trial: trials[0] as Trial })}>
              Apply the best parameters
            </Button>
          ) : null
        }
      >
        <KeyValueList
          layout="grid"
          items={[
            { label: 'Best parameters', value: best ? <span className="font-mono text-xs">{paramsLabel(best)}</span> : 'None qualified' },
            { label: 'Objective', value: objectiveLabel(summary.objective) },
            { label: 'Trials', value: `${formatNumber(trials.length, { decimals: 0 })} of ${formatNumber(summary.grid_size ?? trials.length, { decimals: 0 })} in the grid${summary.method === 'random' ? ' (random sample)' : ''}` },
            { label: 'In sample', value: summary.in_sample ? formatPeriod(summary.in_sample[0], summary.in_sample[1]) : '—' },
            { label: 'Out of sample', value: summary.out_of_sample ? formatPeriod(summary.out_of_sample[0], summary.out_of_sample[1]) : 'Nothing held out' },
            {
              label: 'Deflated Sharpe',
              hint: 'Probability the best result beats luck after correcting for all tries of the strategy so far.',
              value: typeof summary.deflated_sharpe === 'number' ? formatPercent(summary.deflated_sharpe, { decimals: 1 }) : '—',
            },
          ]}
        />
      </Card>
      <TriesCard tries={optimization.tries} kind="search" />
      {warnings.length > 0 ? (
        <Callout tone="warning" title={warnings.length === 1 ? 'Overfitting check: one warning' : `Overfitting check: ${warnings.length} warnings`}>
          <ul className="mt-1 list-disc space-y-1 pl-4" aria-label="Optimization warnings">
            {warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </Callout>
      ) : (
        <Callout tone={luck?.beats ? 'success' : 'info'} title="No overfitting warning">
          The usual checks found nothing: enough trades, a stable out-of-sample result and a best set inside the search range.
          {luck ? ` ${luck.text}` : null}
        </Callout>
      )}
      <Card title="Top candidates, in sample versus out of sample" description="Parameters are ranked on the in-sample part only. The out-of-sample columns are the honest test: a set that only shines in sample has probably been fitted to noise." flush>
        <CandidatesTable rows={top} objective={summary.objective} inSample={summary.in_sample} outOfSample={summary.out_of_sample} benchmark={summary.benchmark_returns} onApply={(rank, trial) => onApply({ rank, trial })} />
      </Card>
      <SurfaceSection summary={summary} />
      <Card title="All trials" description="Every parameter set that was tried, best first. Statistics are in sample." flush>
        <TrialsTable trials={trials} objective={summary.objective} onApply={onApply} />
      </Card>
    </div>
  )
}

/** Keyed by optimization: what was chosen, or is under way, for one does not belong to the next. */
export function OptimizationPage() {
  const { optimizationId } = useParams()
  return <OptimizationView key={optimizationId} id={Number(optimizationId)} />
}

function OptimizationView({ id }: { id: number }) {
  const valid = Number.isInteger(id) && id > 0
  const optimization = useOptimization(valid ? id : null)
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const { cancel, remove, apply } = useOptimizationMutations()
  const [target, setTarget] = useState<ApplyTarget | null>(null)
  const whenGone = useWhenGone(target !== null)
  const [note, setNote] = useState('')
  const data = optimization.data
  const jobMessage = useJobMessage(data && isActive(data.status) && data.config.walk_forward ? data.job_id : null)

  if (!valid) return <ErrorState error={new Error('This address does not name an optimization.')} title="Optimization not found" />
  if (optimization.isPending) {
    return (
      <div role="status" aria-label="Loading optimization" className="flex flex-col gap-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-72 w-full" />
      </div>
    )
  }
  if (isApiError(optimization.error) && optimization.error.status === 404) {
    return <EmptyState title="This optimization does not exist" description="It may have been deleted." action={<Button asChild><Link to="/backtests/optimizations">Back to the optimizations</Link></Button>} />
  }
  if (!data) return <ErrorState error={optimization.error} title="Could not load the optimization" onRetry={() => void optimization.refetch()} />

  const backtestConfig = (data.config.backtest ?? {}) as Record<string, unknown>
  const gridSize = (data.summary as OptimizationSummary).grid_size
  const menu: MenuItem[] = [
    {
      label: 'Delete optimization',
      tone: 'danger',
      onSelect: async () => {
        const ok = await confirm({ title: `Delete ${data.name || `optimization ${data.id}`}?`, description: 'The trial table and the report are removed. The strategy is not affected.', confirmLabel: 'Delete optimization', tone: 'danger' })
        if (!ok) return
        announce(remove.mutateAsync(data.id, { onSuccess: () => void navigate('/backtests/optimizations') }), {
          onSuccess: () => toast.success('Optimization deleted'),
          onError: (error) => toast.error('Could not delete the optimization', error),
        })
      },
    },
  ]
  const submitApply = () => {
    if (!target) return
    const change = { id: data.id, params: target.trial.params, note: (note.trim() || `Optimizer: ${paramsLabel(target.trial.params)}`).slice(0, 300) }
    const done = () => {
      setTarget(null)
      setNote('')
    }
    announce(apply.mutateAsync(change, { onSuccess: done }), {
      onSuccess: (strategy) => {
        toast.toast({ tone: 'success', title: `Saved as version ${strategy.version} of ${strategy.name}`, description: 'The optimizer never changes a strategy on its own: this version was created by you.', action: { label: 'Open strategy', onClick: () => void navigate(`/strategies/${strategy.id}`) } })
      },
      onError: whenGone((error) => toast.error('Could not save the parameters', error)),
    })
  }

  return (
    <>
      <PageHeader
        eyebrow={<Link to="/backtests/optimizations">Optimizations</Link>}
        title={data.name || `Optimization ${data.id}`}
        name={`${data.name ? `${data.name} · ` : ''}Optimization ${data.id}`}
        description={
          <span className="flex flex-wrap items-center gap-2">
            <RunStatusBadge status={data.status} progress={data.progress} />
            {data.strategy_id !== null ? (
              <Link to={`/strategies/${data.strategy_id}`} className="text-accent-text hover:underline">
                Strategy
              </Link>
            ) : (
              <span>Strategy deleted</span>
            )}
            <span>{periodOf(backtestConfig)}</span>
            {gridSize ? <span>{formatNumber(gridSize, { decimals: 0 })} parameter sets in the grid</span> : null}
          </span>
        }
        actions={
          <>
            {isActive(data.status) ? (
              <Button loading={cancel.isPending} onClick={() => announce(cancel.mutateAsync(data.id), { onSuccess: () => toast.info('Cancel requested', 'Trials that are already running finish first.'), onError: (error) => toast.error('Could not cancel the optimization', error) })}>
                Cancel run
              </Button>
            ) : null}
            <DropdownMenu
              align="end"
              items={menu}
              trigger={
                <Button aria-label="More actions" leftIcon={<MoreIcon size={16} />}>
                  More
                </Button>
              }
            />
          </>
        }
      />
      <RefreshFailed queries={[optimization]} className="mb-4" />
      {data.status === 'done' ? <Result optimization={data} onApply={setTarget} /> : <RunProgress status={data.status} progress={data.progress} noun="Optimization" error={data.error} hint={`${jobMessage.data ? `${jobMessage.data} ` : ''}Trials run in parallel on the server. You can leave this page: the report stays at this address.`} />}

      <Dialog
        open={target !== null}
        onOpenChange={(open) => {
          if (!open) setTarget(null)
        }}
        title="Apply this parameter set?"
        description={data.strategy_id !== null ? 'The values are written into the strategy as a new version. Earlier versions stay in its history, and running bots keep the version they were deployed with.' : 'The strategy of this optimization was deleted: a new strategy is created with these values.'}
        footer={
          <>
            <Button onClick={() => setTarget(null)}>Cancel</Button>
            <Button variant="primary" loading={apply.isPending} onClick={submitApply}>
              {data.strategy_id !== null ? 'Create new version' : 'Create strategy'}
            </Button>
          </>
        }
      >
        {target ? (
          <div className="flex flex-col gap-3">
            <p className="text-sm text-fg">
              Rank {target.rank + 1}: <span className="font-mono">{paramsLabel(target.trial.params)}</span>
            </p>
            <Field label="Version note" labelAside="optional" hint="Shown in the version history.">
              <Input value={note} maxLength={300} placeholder={`Optimizer: ${paramsLabel(target.trial.params)}`} onChange={(event) => setNote(event.target.value)} />
            </Field>
            {apply.error ? <ErrorState compact error={apply.error} title="Could not apply the parameters" /> : null}
          </div>
        ) : null}
      </Dialog>
    </>
  )
}
