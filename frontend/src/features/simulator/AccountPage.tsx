/** One account to look through: figures, positions, orders, fills, cash and performance, also after it was closed. */
import type { ReactNode } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { isApiError } from '@/lib/api'
import { usePageTitle } from '@/lib/hooks'
import { Badge, Button, Callout, Card, EmptyState, ErrorState, Skeleton, Tabs } from '@/ui'

import { AccountSummary } from '../trade/AccountSummary'
import { FillsTable, LedgerTable, RoundTripsTable } from '../trade/ActivityTables'
import { useAccountDetail } from '../trade/api'
import { OrdersTable } from '../trade/OrdersTable'
import { PositionsTable } from '../trade/PositionsTable'
import type { AccountDetail } from '../trade/types'
import { useWorlds } from './api'
import { PerformanceReport } from './PerformancePage'
import { TradeButton } from './TradeButton'

function Activity({ account, worldName }: { account: AccountDetail; worldName: string | undefined }) {
  const [params, setParams] = useSearchParams()
  const { id, currency } = account
  const worldTime = account.world_kind !== 'live'
  const card = (content: ReactNode) => (
    <Card flush className="min-w-0">
      {content}
    </Card>
  )
  const tabs = [
    { value: 'positions', label: 'Positions', content: card(<PositionsTable accountId={id} currency={currency} readOnly />) },
    { value: 'orders', label: 'Orders', content: card(<OrdersTable accountId={id} currency={currency} worldTime={worldTime} readOnly />) },
    { value: 'fills', label: 'Fills', content: card(<FillsTable accountId={id} currency={currency} worldTime={worldTime} />) },
    { value: 'ledger', label: 'Cash ledger', content: card(<LedgerTable accountId={id} currency={currency} worldTime={worldTime} />) },
    { value: 'trades', label: 'Round trips', content: card(<RoundTripsTable accountId={id} currency={currency} worldTime={worldTime} />) },
    { value: 'performance', label: 'Performance', content: <PerformanceReport accountId={id} name={account.name} worldName={worldName} worldTime={worldTime} /> },
  ]
  const wanted = params.get('tab')
  return (
    <Tabs
      aria-label="Account history"
      value={tabs.some((tab) => tab.value === wanted) ? (wanted as string) : 'positions'}
      onValueChange={(next) => setParams(next === 'positions' ? {} : { tab: next }, { replace: true })}
      tabs={tabs}
    />
  )
}

export function AccountPage() {
  const params = useParams()
  const id = Number(params.accountId)
  const accountId = Number.isInteger(id) && id > 0 ? id : null
  const query = useAccountDetail(accountId)
  const worlds = useWorlds()
  const account = query.data
  useProvidePageContext({ page: 'Account', accountId: account?.id, worldId: account?.world_id })
  usePageTitle('detail', account?.name)

  if (accountId === null || (isApiError(query.error) && query.error.status === 404)) {
    return <EmptyState title="This account does not exist" description="It may have been deleted, with its world or its competition." action={<Button asChild><Link to="/simulator/accounts">Back to the accounts</Link></Button>} />
  }
  if (query.isPending) return <Skeleton className="h-64 w-full" />
  if (!account) return <ErrorState title="Could not load the account" error={query.error} onRetry={() => void query.refetch()} />

  const closed = account.status === 'closed'
  const worldName = worlds.data?.find((world) => world.id === account.world_id)?.name
  return (
    <div key={account.id} className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0">
          <Link to="/simulator/accounts" className="rounded-sm text-xs text-muted hover:underline">
            Accounts
          </Link>
          <h2 className="text-lg font-semibold break-words">{account.name}</h2>
          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-sm text-muted">
            {closed ? <Badge>Closed</Badge> : null}
            <span className="min-w-0 wrap-anywhere">
              {account.kind === 'margin' ? 'Margin account' : 'Cash account'} in {worldName ?? 'its world'}
            </span>
            {account.competition_id !== null ? (
              <Link to={`/simulator/competitions/${account.competition_id}`} className="rounded-sm font-medium text-accent-text underline">
                Competition
              </Link>
            ) : null}
          </div>
        </div>
        {closed ? null : <TradeButton worldId={account.world_id} accountId={account.id} />}
      </div>
      {closed ? <Callout tone="info">This account is closed. It takes no more orders; its history can be read here.</Callout> : null}
      <AccountSummary accountId={account.id} />
      <Activity account={account} worldName={worldName} />
    </div>
  )
}
