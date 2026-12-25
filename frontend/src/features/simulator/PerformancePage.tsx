/** Performance report of an account against the world's benchmark; the page shows that of the selected one. */
import { useMemo } from 'react'
import { Link } from 'react-router'

import { useSelection } from '@/app/selection'
import { TimeSeriesChart, type SeriesPoint, type TimeSeries } from '@/charts'
import { fewTradesReason, formatMoney, formatNumber, formatPercent, MISSING_RATIO_REASON, shortHistoryReason } from '@/lib/format'
import { Button, Callout, Card, Change, EmptyState, ErrorState, KeyValueList, NotGiven, RefreshFailed, StatTile } from '@/ui'

import { useAccountDetail, usePerformance } from '../trade/api'
import { StandstillNotice } from '../trade/StandstillNotice'
import type { Performance } from '../trade/types'
import { HabitsCard } from './HabitsCard'
import { SessionDate, sessionDay } from './SessionDate'

/** Curves are growth factors (1.0 at the start): both lines are indexed to 100 on one shared axis. */
export function performanceSeries(report: Performance, accountName: string): TimeSeries[] {
  const times = report.timestamps.map(sessionDay)
  const toPoints = (curve: readonly number[]): SeriesPoint[] => curve.map((value, index) => ({ time: times[index] ?? '', value: value * 100 })).filter((point) => point.time !== '' && Number.isFinite(point.value))
  const series: TimeSeries[] = [{ id: 'account', name: accountName, data: toPoints(report.curve) }]
  if (report.benchmark && report.benchmark.curve.length > 0) series.push({ id: 'benchmark', name: `Benchmark (${report.benchmark.symbol})`, data: toPoints(report.benchmark.curve) })
  return series
}

/** Decline from the running peak, as a fraction (0 at a new high, negative below it). */
export function drawdownSeries(report: Performance): SeriesPoint[] {
  let peak = -Infinity
  return report.curve.map((value, index) => {
    peak = Math.max(peak, value)
    return { time: sessionDay(report.timestamps[index]), value: peak > 0 ? value / peak - 1 : 0 }
  })
}

const ratio = (value: number | null | undefined) => (value === null || value === undefined ? '—' : formatNumber(value, { decimals: 2 }))

export interface PerformanceReportProps {
  accountId: number | null
  name: string | undefined
  worldName: string | undefined
  /** Times are simulated (replay world). */
  worldTime: boolean
}

export function PerformanceReport({ accountId, name, worldName, worldTime }: PerformanceReportProps) {
  const report = usePerformance(accountId)
  const detail = useAccountDetail(accountId).data
  const data = report.data
  const currency = detail?.currency ?? 'USD'
  const closed = detail?.status === 'closed'
  const series = useMemo(() => (data ? performanceSeries(data, name ?? 'Account') : []), [data, name])
  const drawdown = useMemo(() => (data ? drawdownSeries(data) : []), [data])

  if (report.error && !data) return <ErrorState error={report.error} title="Could not load the performance report" onRetry={() => void report.refetch()} />

  const pending = report.isPending
  const metrics = data?.metrics
  const benchmark = data?.benchmark ?? null
  const shortReason = shortHistoryReason(metrics?.periods)
  const relation = (value: number | null) => (value === null ? <NotGiven reason={shortReason ?? MISSING_RATIO_REASON} /> : ratio(value))
  const fewTrades = fewTradesReason(data?.trades.closed, 'closed round trips')
  const short = data !== undefined && metrics !== undefined && metrics.periods < 2

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted">
        {name ? (
          <>
            <span className="font-medium text-fg">{name}</span> in {worldName ?? 'its world'}
            {data?.start_ts ? (
              <>
                , from <SessionDate value={data.start_ts} world={worldTime} /> to <SessionDate value={data.end_ts} world={worldTime} />
              </>
            ) : null}
            . Returns are time-weighted: deposits and withdrawals do not count as performance.
          </>
        ) : null}
      </p>
      <RefreshFailed queries={[report]} />
      {short ? (
        <Callout tone="info" title="Not enough history yet">
          The report needs at least two end-of-day snapshots.{' '}
          {closed ? 'The account was closed before there were two.' : worldTime ? 'Step the world forward to build a track record.' : 'Figures appear after the next market close.'}
        </Callout>
      ) : null}
      <div className="grid grid-cols-2 gap-3 page-lg:grid-cols-4">
        <StatTile
          label="Total return"
          loading={pending}
          value={metrics ? <Change value={metrics.total_return} kind="percent" /> : '—'}
          delta={benchmark ? <Change value={benchmark.excess_return} kind="percent" /> : undefined}
          deltaLabel={benchmark ? `vs ${benchmark.symbol}` : undefined}
        />
        <StatTile label="Annualized return" loading={pending} value={metrics && metrics.cagr !== null ? <Change value={metrics.cagr} kind="percent" /> : '—'} hint="Compound annual growth rate, once the history covers a year" />
        <StatTile label="Maximum drawdown" loading={pending} value={metrics ? <Change value={metrics.max_drawdown} kind="percent" /> : '—'} hint="Largest decline from a peak" />
        <StatTile label="Sharpe ratio" loading={pending} value={ratio(metrics?.sharpe)} hint={shortReason ? `Also Sortino and volatility. ${shortReason}` : metrics ? `Sortino ${ratio(metrics.sortino)} · volatility ${metrics.volatility === null ? '—' : formatPercent(metrics.volatility)}` : undefined} />
      </div>

      <TimeSeriesChart
        title="Growth of 100"
        description={benchmark ? `The account and its benchmark ${benchmark.symbol}, both indexed to 100 at the start, on one axis.` : 'The account indexed to 100 at the start.'}
        series={series}
        baseline={100}
        loading={pending}
        formatValue={(value) => formatNumber(value, { decimals: 2 })}
        emptyState={<EmptyState compact title="No equity history yet" description="The curve starts with the first end-of-day snapshot." />}
      />
      <TimeSeriesChart
        title="Drawdown"
        description="Decline of the account from its running peak."
        series={[{ id: 'drawdown', name: 'Drawdown', data: drawdown, style: 'area', tone: 'down' }]}
        baseline={0}
        height={200}
        loading={pending}
        formatValue={(value) => formatPercent(value)}
        emptyState={<EmptyState compact title="No drawdown to show yet" />}
      />

      <div className="grid items-start gap-4 md:grid-cols-2">
        <Card title="Account">
          <KeyValueList
            items={[
              { label: 'Start equity', value: <span className="tnum">{formatMoney(data?.start_equity, { currency })}</span> },
              { label: 'End equity', value: <span className="tnum">{formatMoney(data?.end_equity, { currency })}</span> },
              { label: 'Net deposits in the period', value: <span className="tnum">{formatMoney(data?.net_flow, { currency })}</span> },
              { label: 'Sessions', value: <span className="tnum">{metrics?.periods ?? '—'}</span> },
              { label: 'Best day', value: metrics && metrics.best_period !== null ? <Change value={metrics.best_period} kind="percent" /> : '—' },
              { label: 'Worst day', value: metrics && metrics.worst_period !== null ? <Change value={metrics.worst_period} kind="percent" /> : '—' },
            ]}
          />
        </Card>
        <Card title="Round trips">
          {data ? (
            <KeyValueList
              items={[
                { label: 'Closed', value: <span className="tnum">{data.trades.closed}</span> },
                { label: 'Open', value: <span className="tnum">{data.trades.open}</span> },
                { label: 'Winners / losers', value: <span className="tnum">{`${data.trades.wins} / ${data.trades.losses}`}</span> },
                { label: 'Win rate', value: <span className="tnum">{data.trades.win_rate === null ? <NotGiven reason={fewTrades} /> : formatPercent(data.trades.win_rate)}</span> },
                { label: 'Profit factor', value: <span className="tnum">{data.trades.profit_factor === null ? <NotGiven reason={fewTrades ?? 'Not defined: no closed round trip has ended with a loss.'} /> : ratio(data.trades.profit_factor)}</span> },
                { label: 'Average win', value: data.trades.average_win === null ? '—' : <Change value={data.trades.average_win} kind="money" currency={currency} /> },
                { label: 'Average loss', value: data.trades.average_loss === null ? '—' : <Change value={data.trades.average_loss} kind="money" currency={currency} /> },
                { label: 'Average holding', value: data.trades.average_holding_days === null ? '—' : `${formatNumber(data.trades.average_holding_days, { decimals: 1 })} days` },
              ]}
            />
          ) : null}
        </Card>
        <Card title="Benchmark">
          {benchmark ? (
            <KeyValueList
              items={[
                { label: 'Symbol', value: <Link to={`/markets/${encodeURIComponent(benchmark.symbol)}`} className="text-accent-text hover:underline">{benchmark.symbol}</Link> },
                { label: 'Benchmark return', value: <Change value={benchmark.metrics.total_return} kind="percent" /> },
                { label: 'Excess return', value: <Change value={benchmark.excess_return} kind="percent" /> },
                { label: 'Benchmark drawdown', value: <Change value={benchmark.metrics.max_drawdown} kind="percent" /> },
                { label: 'Beta', value: <span className="tnum">{relation(benchmark.beta)}</span> },
                { label: 'Correlation', value: <span className="tnum">{relation(benchmark.correlation)}</span> },
              ]}
            />
          ) : (
            <p className="text-sm text-muted">{pending ? 'Loading…' : 'No benchmark data is available for this period.'}</p>
          )}
        </Card>
        <HabitsCard accountId={accountId} currency={currency} worldTime={worldTime} />
      </div>
    </div>
  )
}

export function PerformancePage() {
  const { accountId, account, world, isReplay, loading, error, retry } = useSelection()
  const detail = useAccountDetail(accountId).data
  if (error) {
    return (
      <Card>
        <ErrorState error={error} title="Could not load your accounts" onRetry={retry} />
      </Card>
    )
  }
  if (accountId === null && !loading) {
    return (
      <Card>
        <EmptyState
          title="No account selected"
          description="The performance report describes one paper account. Create or select an account first."
          action={
            <Button asChild variant="primary">
              <Link to="/simulator/accounts">Go to accounts</Link>
            </Button>
          }
        />
      </Card>
    )
  }
  return (
    <div className="flex flex-col gap-4">
      <StandstillNotice standstill={detail?.standstill} competitionId={detail?.competition_id} worldKind={detail?.world_kind} />
      <PerformanceReport accountId={accountId} name={account?.name} worldName={world?.name} worldTime={isReplay} />
    </div>
  )
}
