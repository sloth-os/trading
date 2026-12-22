/** Trade: the order ticket beside the account's positions, orders, fills, cash ledger and round trips. */
import { Link, useSearchParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { Button, Card, EmptyState, PageHeader, Tabs, WalletIcon } from '@/ui'

import { WorldClockControls } from '../simulator/WorldClockControls'
import { AccountSummary } from './AccountSummary'
import { FillsTable, LedgerTable, RoundTripsTable } from './ActivityTables'
import { usePositions } from './api'
import { OrdersTable } from './OrdersTable'
import { OrderTicket } from './OrderTicket'
import { PositionsTable } from './PositionsTable'

export function TradePage() {
  const selection = useSelection()
  const { accountId, worldId, account, world, isReplay } = selection
  const [params, setParams] = useSearchParams()
  const symbol = (params.get('symbol') ?? '').toUpperCase()
  const tab = params.get('tab') ?? 'positions'
  const positions = usePositions(accountId)
  const currency = account?.currency ?? 'USD'

  useProvidePageContext({ page: 'Trade', symbol: symbol || undefined, accountId: accountId ?? undefined, worldId: worldId ?? undefined })

  const setParam = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }

  const noAccount = !selection.loading && accountId === null

  return (
    <>
      <PageHeader
        title="Trade"
        description={account ? `Orders go to the paper account “${account.name}” in ${world?.name ?? 'its world'}. Simulated money only.` : 'Place simulated orders and follow them until they fill.'}
      />
      {isReplay ? <WorldClockControls worldId={worldId} compact className="mb-4" /> : null}
      {noAccount ? (
        <Card>
          <EmptyState
            icon={<WalletIcon size={28} />}
            title={world ? `No account in ${world.name} yet` : 'No account yet'}
            description="A paper account holds the simulated cash you trade with. Create one to place orders."
            action={
              <Button asChild variant="primary">
                <Link to="/simulator/accounts">Create an account</Link>
              </Button>
            }
          />
        </Card>
      ) : (
        <div className="flex flex-col gap-4">
          <AccountSummary accountId={accountId} />
          <div className="grid items-start gap-4 xl:grid-cols-[20rem_minmax(0,1fr)] 2xl:grid-cols-[22rem_minmax(0,1fr)]">
            <OrderTicket accountId={accountId} worldId={worldId} currency={currency} symbol={symbol} onSymbolChange={(next) => setParam('symbol', next)} positions={positions.data} />
            {/* Keyed by account: pages, filters and an open order belong to the account they were chosen in. */}
            <Card key={accountId} flush className="min-w-0">
              <Tabs
                aria-label="Account activity"
                value={tab}
                onValueChange={(next) => setParam('tab', next === 'positions' ? '' : next)}
                className="gap-0! [&>[role=tablist]]:px-2"
                tabs={[
                  { value: 'positions', label: 'Positions', content: <PositionsTable accountId={accountId} currency={currency} onTrade={(next) => setParam('symbol', next)} /> },
                  { value: 'orders', label: 'Orders', content: <OrdersTable accountId={accountId} currency={currency} worldTime={isReplay} /> },
                  { value: 'fills', label: 'Fills', content: <FillsTable accountId={accountId} currency={currency} worldTime={isReplay} /> },
                  { value: 'ledger', label: 'Cash ledger', content: <LedgerTable accountId={accountId} currency={currency} worldTime={isReplay} /> },
                  { value: 'trades', label: 'Round trips', content: <RoundTripsTable accountId={accountId} currency={currency} worldTime={isReplay} /> },
                ]}
              />
            </Card>
          </div>
        </div>
      )}
    </>
  )
}
