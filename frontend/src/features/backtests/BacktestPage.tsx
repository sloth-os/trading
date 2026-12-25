/** One backtest, addressable by URL: progress while the job runs, then the result. */
import { Link, useNavigate, useParams } from 'react-router'

import { useMeta } from '@/app/meta'
import { useProvidePageContext } from '@/app/pageContext'
import { isApiError } from '@/lib/api'
import { formatMoney, formatPercent } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Badge, Button, Card, DropdownMenu, EmptyState, ErrorState, KeyValueList, MoreIcon, PageHeader, RefreshFailed, Skeleton, Time, useConfirm, useToast, type MenuItem } from '@/ui'

import { useArtifacts, useBacktest, useBacktestMutations } from './api'
import { periodOf } from './BacktestsPage'
import { hasMetrics } from './metrics'
import { ContributionSection, DrawdownSection, EquitySection, MetricTiles, MonthlySection, TradesSection, WarningsSection } from './ResultSections'
import { RunProgress, RunStatusBadge } from './RunStatus'
import { TriesCard } from './TriesCard'
import { isActive, type Backtest, type BacktestDetail, type BacktestOrder, type BacktestTrade, type EquityColumns, type Metrics, type MonthlyRow, type SymbolResult, type SymbolSeries } from './types'

const text = (value: unknown, fallback = '—'): string => (typeof value === 'string' && value !== '' ? value : typeof value === 'number' ? String(value) : fallback)

function ConditionsCard({ backtest }: { backtest: Backtest }) {
  const config = backtest.config
  const chosen = Array.isArray(config.symbols) ? (config.symbols as string[]) : []
  const universe = (backtest.spec as { universe?: unknown }).universe
  const symbols = chosen.length > 0 ? chosen : Array.isArray(universe) ? (universe as string[]) : []
  const params = Object.entries((config.params ?? {}) as Record<string, number>)
  const settings = (config.settings ?? {}) as Record<string, unknown>
  return (
    <Card title="Test conditions">
      <KeyValueList
        layout="grid"
        items={[
          { label: 'Period', value: periodOf(config) },
          { label: 'Starting capital', value: formatMoney(text(config.initial_capital, '')) },
          { label: 'Account kind', value: config.account_kind === 'margin' ? 'Margin' : 'Cash' },
          { label: 'Benchmark', value: <span className="font-mono">{text(config.benchmark, 'None')}</span> },
          { label: 'Risk-free rate', value: formatPercent(typeof config.risk_free_rate === 'number' ? config.risk_free_rate : 0) },
          { label: 'Costs and rules', value: Object.keys(settings).length > 0 ? 'Customized' : 'Simulator defaults' },
          { label: 'Symbols', value: <span className="font-mono text-xs break-words">{symbols.join(', ') || '—'}</span>, hint: chosen.length === 0 && symbols.length > 0 ? 'The strategy’s universe' : undefined },
          { label: 'Parameter overrides', value: params.length > 0 ? <span className="font-mono text-xs">{params.map(([name, value]) => `${name} = ${value}`).join(', ')}</span> : 'None' },
          { label: 'Finished', value: backtest.finished_at ? <Time value={backtest.finished_at} /> : '—' },
        ]}
      />
    </Card>
  )
}

function Result({ backtest }: { backtest: BacktestDetail }) {
  const summary = useArtifacts(backtest.id, ['equity', 'monthly_returns', 'per_symbol', 'warnings'])
  const detail = useArtifacts(backtest.id, ['trades', 'series'])
  const log = useArtifacts(backtest.id, ['orders'], detail.data?.trades?.length === 0)
  const meta = useMeta()
  const metrics = backtest.metrics as Metrics
  const config = backtest.config
  const benchmark = typeof config.benchmark === 'string' ? config.benchmark : null
  const retrySummary = () => void summary.refetch()
  return (
    <div className="flex flex-col gap-4">
      {hasMetrics(metrics) ? <MetricTiles metrics={metrics} /> : null}
      <TriesCard tries={backtest.tries} kind="backtest" />
      {summary.data || summary.error ? <WarningsSection warnings={summary.data?.warnings} /> : null}
      <EquitySection equity={summary.data?.equity as EquityColumns | null | undefined} benchmark={benchmark} loading={summary.isPending} error={summary.error} onRetry={retrySummary} />
      <DrawdownSection equity={summary.data?.equity as EquityColumns | null | undefined} loading={summary.isPending} error={summary.error} onRetry={retrySummary} />
      <MonthlySection rows={summary.data?.monthly_returns as MonthlyRow[] | null | undefined} loading={summary.isPending} error={summary.error} onRetry={retrySummary} />
      <TradesSection
        trades={detail.data?.trades as BacktestTrade[] | null | undefined}
        orders={log.data?.orders as BacktestOrder[] | null | undefined}
        series={detail.data?.series as Record<string, SymbolSeries> | null | undefined}
        start={typeof config.start === 'string' ? config.start : null}
        end={typeof config.end === 'string' ? config.end : null}
        syntheticPrices={config.data_mode === 'synthetic' && meta.data?.data_mode !== 'synthetic'}
        loading={detail.isPending || log.isLoading}
        error={detail.error}
        onRetry={() => void detail.refetch()}
      />
      <ContributionSection rows={summary.data?.per_symbol as SymbolResult[] | null | undefined} loading={summary.isPending} error={summary.error} onRetry={retrySummary} />
      <ConditionsCard backtest={backtest} />
    </div>
  )
}

/** Keyed by backtest: what was chosen, or is under way, for one does not belong to the next. */
export function BacktestPage() {
  const { backtestId } = useParams()
  return <BacktestView key={backtestId} id={Number(backtestId)} />
}

function BacktestView({ id }: { id: number }) {
  const valid = Number.isInteger(id) && id > 0
  const backtest = useBacktest(valid ? id : null)
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const { cancel, remove } = useBacktestMutations()
  const data = backtest.data
  useProvidePageContext({ page: 'backtest', backtestId: valid ? id : undefined, strategyId: data?.strategy_id ?? undefined })

  if (!valid) return <ErrorState error={new Error('This address does not name a backtest.')} title="Backtest not found" />
  if (backtest.isPending) {
    return (
      <div role="status" aria-label="Loading backtest" className="flex flex-col gap-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-72 w-full" />
      </div>
    )
  }
  if (isApiError(backtest.error) && backtest.error.status === 404) {
    return <EmptyState title="This backtest does not exist" description="It may have been deleted." action={<Button asChild><Link to="/backtests">Back to the backtests</Link></Button>} />
  }
  if (!data) return <ErrorState error={backtest.error} title="Could not load the backtest" onRetry={() => void backtest.refetch()} />

  const active = isActive(data.status)
  const menu: MenuItem[] = [
    { label: 'Run again with changes', onSelect: () => void navigate(`/backtests/new?from=${data.id}`) },
    ...(data.strategy_id !== null
      ? ([
          { label: 'Optimize parameters', onSelect: () => void navigate(`/backtests/optimizations/new?strategy=${data.strategy_id}${data.strategy_version ? `&version=${data.strategy_version}` : ''}&from=${data.id}`) },
          { label: 'Deploy as a bot', onSelect: () => void navigate(`/bots?deploy=${data.strategy_id}${data.strategy_version ? `&version=${data.strategy_version}` : ''}`) },
        ] satisfies MenuItem[])
      : []),
    { type: 'separator' },
    {
      label: 'Delete backtest',
      tone: 'danger',
      onSelect: async () => {
        const ok = await confirm({ title: `Delete ${data.name || `backtest ${data.id}`}?`, description: 'The result and its charts are removed. The strategy is not affected.', confirmLabel: 'Delete backtest', tone: 'danger' })
        if (!ok) return
        announce(remove.mutateAsync(data.id, { onSuccess: () => void navigate('/backtests') }), {
          onSuccess: () => toast.success('Backtest deleted'),
          onError: (error) => toast.error('Could not delete the backtest', error),
        })
      },
    },
  ]

  return (
    <>
      <PageHeader
        eyebrow={<Link to="/backtests">Backtests</Link>}
        title={data.name || `Backtest ${data.id}`}
        name={`${data.name ? `${data.name} · ` : ''}Backtest ${data.id}`}
        description={
          <span className="flex flex-wrap items-center gap-2">
            <RunStatusBadge status={data.status} progress={data.progress} />
            {data.strategy_id !== null ? (
              <Link to={`/strategies/${data.strategy_id}${data.strategy_version ? `?version=${data.strategy_version}` : ''}`} className="text-accent-text hover:underline">
                Strategy{data.strategy_version ? ` version ${data.strategy_version}` : ''}
              </Link>
            ) : (
              <span>Strategy deleted</span>
            )}
            <span>{periodOf(data.config)}</span>
            {data.config.data_mode === 'synthetic' ? <Badge tone="info">Synthetic data</Badge> : null}
          </span>
        }
        actions={
          <>
            {active ? (
              <Button loading={cancel.isPending} onClick={() => announce(cancel.mutateAsync(data.id), { onSuccess: () => toast.info('Cancel requested'), onError: (error) => toast.error('Could not cancel the backtest', error) })}>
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
      <RefreshFailed queries={[backtest]} className="mb-4" />
      {data.status === 'done' ? (
        <Result backtest={data} />
      ) : (
        <div className="flex flex-col gap-4">
          <RunProgress status={data.status} progress={data.progress} noun="Backtest" error={data.error} />
          <ConditionsCard backtest={data} />
        </div>
      )}
    </>
  )
}
