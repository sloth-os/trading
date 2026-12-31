/** Dashboard: the selected account at a glance, with its equity curve, positions, orders, fills and watchlist. */
import { useMemo } from 'react'
import { Link } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { TimeSeriesChart, type SeriesPoint } from '@/charts'
import { DEFAULT_EXCHANGE_ZONE, formatMoney, toIsoDate } from '@/lib/format'
import { useKept } from '@/lib/kept'
import { Button, Card, EmptyState, PageHeader, RefreshFailed, SegmentedControl } from '@/ui'

import { useAgent } from '../agents/api'
import { useDeployment } from '../bots/api'
import { MarketClockCard } from '../markets/MarketClockCard'
import { WatchlistPanel } from '../markets/WatchlistPanel'
import { WorldClockControls } from '../simulator/WorldClockControls'
import { AccountSummary } from '../trade/AccountSummary'
import { FillsTable } from '../trade/ActivityTables'
import { useAccountDetail, useEquityCurve } from '../trade/api'
import { NoAccount } from '../trade/NoAccount'
import { OrdersTable } from '../trade/OrdersTable'
import { PositionsTable } from '../trade/PositionsTable'
import type { AccountDetail, EquityPoint, EquityRange } from '../trade/types'
import { FirstSteps } from './FirstSteps'

const RANGES: { value: EquityRange; label: string; title: string }[] = [
  { value: '1w', label: '1W', title: '1 week' },
  { value: '1m', label: '1M', title: '1 month' },
  { value: '3m', label: '3M', title: '3 months' },
  { value: 'ytd', label: 'YTD', title: 'Year to date' },
  { value: '1y', label: '1Y', title: '1 year' },
  { value: 'all', label: 'All', title: 'Since inception' },
]

/** With fewer closes than this the week says more than the months: it has a point every five minutes as well. */
const FEW_CLOSES = 5

/** Equity snapshots as chart points: calendar dates for end-of-day curves, instants when intraday points exist. */
export function equityPoints(points: readonly EquityPoint[]): SeriesPoint[] {
  const intraday = points.some((point) => point.kind === 'intraday')
  return points.map((point) => ({ time: intraday ? Math.floor(Date.parse(point.ts) / 1000) : toIsoDate(point.ts, DEFAULT_EXCHANGE_ZONE), value: point.equity }))
}

/**
 * Change of the current equity since the previous close, without the cash paid in or out since then. After
 * the day's own close it is measured from the close before. `points` are all end-of-day snapshots: their
 * flows tell how much of the net deposits came after the last one. Analytics (floats), not ledger amounts.
 */
export function dayChange(account: Pick<AccountDetail, 'equity' | 'net_deposits' | 'starting_cash' | 'world_now_ts'> | undefined, points: readonly EquityPoint[]): { amount: number; ratio: number | null } | null {
  const last = points[points.length - 1]
  if (!account || !last) return null
  const closed = toIsoDate(last.ts, DEFAULT_EXCHANGE_ZONE) === toIsoDate(account.world_now_ts, DEFAULT_EXCHANGE_ZONE)
  const base = closed ? points[points.length - 2] : last
  if (!base) return null
  const booked = points.reduce((total, point) => total + point.net_flow, 0)
  const paidIn = Number(account.net_deposits) - Number(account.starting_cash) - booked + (closed ? last.net_flow : 0)
  const amount = Number(account.equity) - base.equity - paidIn
  return { amount, ratio: base.equity > 0 ? amount / base.equity : null }
}

/** Who trades an automated account, with the way to its page. */
function TradedBy({ automation }: { automation: NonNullable<AccountDetail['automation']> }) {
  const id = Number(automation.ref_id)
  const isBot = automation.kind === 'bot'
  const bot = useDeployment(isBot ? id : null)
  const agent = useAgent(isBot ? null : id)
  const kind = isBot ? 'bot' : 'agent'
  const name = (isBot ? bot.data : agent.data)?.name
  return (
    <p className="text-sm">
      This account is traded by the {name ? `${kind} ` : null}
      <Link to={isBot ? `/bots/${id}` : `/ai/agents/${id}`} className="font-medium break-words text-accent-text hover:underline">
        {name ?? `${kind} ${id}`}
      </Link>
      . The details of an order name its source.
    </p>
  )
}

export function DashboardPage() {
  const selection = useSelection()
  const { accountId, worldId, account, world, isReplay } = selection
  const [chosen, setChosen] = useKept<EquityRange | null>('equity: range', null)
  const detail = useAccountDetail(accountId)
  const closes = useEquityCurve(accountId, 'all')
  const young = !isReplay && closes.data !== undefined && closes.data.points.length < FEW_CLOSES
  const range = chosen ?? (young ? '1w' : '3m')
  const curve = useEquityCurve(chosen === null && closes.isPending ? null : accountId, range)
  const currency = account?.currency ?? 'USD'
  const points = useMemo(() => equityPoints(curve.data?.points ?? []), [curve.data])
  const change = useMemo(() => dayChange(detail.data, closes.data?.points ?? []), [detail.data, closes.data])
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
      <div className="grid items-start gap-4 page-xl:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="flex min-w-0 flex-col gap-4">
          <FirstSteps />
          {noAccount ? (
            <NoAccount world={world} title="Welcome to SlothQuant" description="Create a paper account to start trading with simulated money. Its equity, positions and orders appear here." />
          ) : (
            <>
              <AccountSummary accountId={accountId} dayChange={change} narrow />
              <TimeSeriesChart
                title="Equity"
                description={`Account value in ${currency}${isReplay ? ', on the simulated clock' : ''}.`}
                series={[{ id: 'equity', name: 'Equity', data: points }]}
                formatValue={(value) => formatMoney(value, { currency })}
                height={260}
                loading={curve.isPending}
                refreshing={curve.isFetching && !curve.isPending}
                error={curve.error ?? undefined}
                onRetry={() => void curve.refetch()}
                toolbar={<SegmentedControl aria-label="Equity range" size="sm" value={range} onValueChange={setChosen} options={RANGES} />}
                emptyState={<EmptyState compact title="No equity history yet" description={isReplay ? 'Step the world: a snapshot is written at every close.' : 'The first snapshot is written at the next market close.'} />}
              />
              <RefreshFailed queries={[curve]} />
              <Card flush title="Positions" actions={<Link to="/trade" className="text-xs font-medium text-accent-text hover:underline">Open trade</Link>}>
                <PositionsTable key={accountId} accountId={accountId} currency={currency} compact readOnly={Boolean(detail.data?.standstill)} />
              </Card>
              <Card flush title="Open orders" actions={<Link to="/trade?tab=orders" className="text-xs font-medium text-accent-text hover:underline">All orders</Link>}>
                <OrdersTable key={accountId} accountId={accountId} currency={currency} worldTime={isReplay} compact readOnly={Boolean(detail.data?.standstill)} />
              </Card>
              <Card flush title="Recent fills" actions={<Link to="/trade?tab=fills" className="text-xs font-medium text-accent-text hover:underline">All fills</Link>}>
                <FillsTable accountId={accountId} currency={currency} worldTime={isReplay} compact />
              </Card>
            </>
          )}
        </div>
        <div className="flex min-w-0 flex-col gap-4">
          <MarketClockCard worldId={worldId} />
          <WatchlistPanel worldId={worldId} compact />
          {accountId !== null ? (
            <Card title="Agents and bots">
              {automation ? <TradedBy automation={automation} /> : <p className="text-sm text-muted">No agent or bot trades this account. One that does is named here.</p>}
            </Card>
          ) : null}
        </div>
      </div>
    </>
  )
}
