/** Dashboard: the selected account at a glance, with its equity curve, positions, orders, fills and watchlist. */
import { useMemo, useState } from 'react'
import { Link } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { TimeSeriesChart, type SeriesPoint } from '@/charts'
import { formatMoney } from '@/lib/format'
import { Button, Card, EmptyState, PageHeader, SegmentedControl, WalletIcon } from '@/ui'

import { MarketClockCard } from '../markets/MarketClockCard'
import { WatchlistPanel } from '../markets/WatchlistPanel'
import { WorldClockControls } from '../simulator/WorldClockControls'
import { AccountSummary } from '../trade/AccountSummary'
import { FillsTable } from '../trade/ActivityTables'
import { useAccountDetail, useEquityCurve } from '../trade/api'
import { OrdersTable } from '../trade/OrdersTable'
import { PositionsTable } from '../trade/PositionsTable'
import { humanizeCode, type EquityPoint, type EquityRange } from '../trade/types'

const RANGES: { value: EquityRange; label: string; title: string }[] = [
  { value: '1w', label: '1W', title: '1 week' },
  { value: '1m', label: '1M', title: '1 month' },
  { value: '3m', label: '3M', title: '3 months' },
  { value: 'ytd', label: 'YTD', title: 'Year to date' },
  { value: '1y', label: '1Y', title: '1 year' },
  { value: 'all', label: 'All', title: 'Since inception' },
]

/** Equity snapshots as chart points: calendar dates for end-of-day curves, instants when intraday points exist. */
export function equityPoints(points: readonly EquityPoint[]): SeriesPoint[] {
  const intraday = points.some((point) => point.kind === 'intraday')
  return points.map((point) => ({ time: intraday ? Math.floor(Date.parse(point.ts) / 1000) : point.ts.slice(0, 10), value: point.equity }))
}

/**
 * Change of equity from the previous end-of-day snapshot to the latest snapshot, without the cash paid in
 * or out on that day. Snapshot values are analytics (floats), not ledger amounts.
 */
export function dayChange(points: readonly EquityPoint[]): { amount: number; ratio: number | null } | null {
  const last = points[points.length - 1]
  if (!last) return null
  let previous: EquityPoint | null = null
  for (let index = points.length - 2; index >= 0; index -= 1) {
    const candidate = points[index] as EquityPoint
    if (candidate.kind === 'eod') {
      previous = candidate
      break
    }
  }
  if (!previous) return null
  const amount = last.equity - previous.equity - (last.kind === 'eod' ? last.net_flow : 0)
  return { amount, ratio: previous.equity > 0 ? amount / previous.equity : null }
}

export function DashboardPage() {
  const selection = useSelection()
  const { accountId, worldId, account, world, isReplay } = selection
  const [range, setRange] = useState<EquityRange>('3m')
  const detail = useAccountDetail(accountId)
  const curve = useEquityCurve(accountId, range)
  const recent = useEquityCurve(accountId, '1m')
  const currency = account?.currency ?? 'USD'
  const points = useMemo(() => equityPoints(curve.data?.points ?? []), [curve.data])
  const change = useMemo(() => dayChange(recent.data?.points ?? []), [recent.data])
  const automation = detail.data?.automation ?? null

  useProvidePageContext({ page: 'Dashboard', accountId: accountId ?? undefined, worldId: worldId ?? undefined })

  const noAccount = !selection.loading && accountId === null

  return (
    <>
      <PageHeader
        title="Dashboard"
        description={account ? `${account.name} in ${world?.name ?? 'its world'}. Simulated money.` : 'Your paper account at a glance.'}
        actions={
          account ? (
            <Button asChild variant="primary">
              <Link to="/trade">Trade</Link>
            </Button>
          ) : undefined
        }
      />
      {isReplay ? <WorldClockControls worldId={worldId} compact className="mb-4" /> : null}
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="flex min-w-0 flex-col gap-4">
          {noAccount ? (
            <Card>
              <EmptyState
                icon={<WalletIcon size={28} />}
                title={world ? `No account in ${world.name} yet` : 'Welcome to SlothQuant'}
                description="Create a paper account to start trading with simulated money. Its equity, positions and orders appear here."
                action={
                  <Button asChild variant="primary">
                    <Link to="/simulator/accounts">Create an account</Link>
                  </Button>
                }
              />
            </Card>
          ) : (
            <>
              <AccountSummary accountId={accountId} dayChange={change} narrow />
              <TimeSeriesChart
                title="Equity"
                description={`Account value in ${currency}${isReplay ? ', on the simulated clock' : ''}.`}
                series={[{ id: 'equity', name: 'Equity', data: points }]}
                formatValue={(value) => formatMoney(value, { currency })}
                height={260}
                loading={curve.isPending && accountId !== null}
                refreshing={curve.isFetching && !curve.isPending}
                error={curve.error ?? undefined}
                onRetry={() => void curve.refetch()}
                toolbar={<SegmentedControl aria-label="Equity range" size="sm" value={range} onValueChange={setRange} options={RANGES} />}
                emptyState={<EmptyState compact title="No equity history yet" description={isReplay ? 'Step the world: a snapshot is written at every close.' : 'The first snapshot is written at the next market close.'} />}
              />
              <Card flush title="Positions" actions={<Link to="/trade" className="text-xs font-medium text-accent-text hover:underline">Open trade</Link>}>
                <PositionsTable accountId={accountId} currency={currency} compact />
              </Card>
              <div className="grid items-start gap-4 lg:grid-cols-2">
                <Card flush title="Open orders" actions={<Link to="/trade?tab=orders" className="text-xs font-medium text-accent-text hover:underline">All orders</Link>}>
                  <OrdersTable accountId={accountId} currency={currency} worldTime={isReplay} compact />
                </Card>
                <Card flush title="Recent fills" actions={<Link to="/trade?tab=fills" className="text-xs font-medium text-accent-text hover:underline">All fills</Link>}>
                  <FillsTable accountId={accountId} currency={currency} worldTime={isReplay} compact />
                </Card>
              </div>
            </>
          )}
        </div>
        <div className="flex min-w-0 flex-col gap-4">
          <MarketClockCard worldId={worldId} />
          <WatchlistPanel worldId={worldId} compact />
          {accountId !== null ? (
            <Card title="Agents and bots">
              {automation ? (
                <p className="text-sm">
                  This account is traded by {humanizeCode(automation.kind).toLowerCase()} <span className="font-medium">{automation.ref_id}</span>. Its orders appear in the order list with their source.
                </p>
              ) : (
                <p className="text-sm text-muted">No agent or bot trades this account. Orders placed by automation will be listed here with their source.</p>
              )}
            </Card>
          ) : null}
        </div>
      </div>
    </>
  )
}
