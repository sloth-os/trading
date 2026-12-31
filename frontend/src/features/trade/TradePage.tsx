/** Trade: the order ticket beside the account's positions, orders, fills, cash ledger and round trips. */
import { useRef } from 'react'
import { useSearchParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { usePageTitle } from '@/lib/hooks'
import { Card, PageHeader, Tabs } from '@/ui'

import { WorldClockControls } from '../simulator/WorldClockControls'
import { AccountSummary } from './AccountSummary'
import { FillsTable, LedgerTable, RoundTripsTable } from './ActivityTables'
import { useAccountDetail, usePositions } from './api'
import { NoAccount } from './NoAccount'
import { OrdersTable } from './OrdersTable'
import { OrderTicket, type OrderTicketHandle } from './OrderTicket'
import { PositionsTable } from './PositionsTable'

export function TradePage() {
  const selection = useSelection()
  const { accountId, worldId, account, world, isReplay } = selection
  const [params, setParams] = useSearchParams()
  const symbol = (params.get('symbol') ?? '').toUpperCase()
  const tab = params.get('tab') ?? 'positions'
  const positions = usePositions(accountId)
  const still = Boolean(useAccountDetail(accountId).data?.standstill)
  const currency = account?.currency ?? 'USD'

  useProvidePageContext({ page: 'Trade', symbol: symbol || undefined, accountId: accountId ?? undefined, worldId: worldId ?? undefined })
  usePageTitle('detail', symbol)

  const setParam = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }

  // The address alone is not enough: it may name the symbol already while the ticket holds another one that was typed.
  const ticket = useRef<OrderTicketHandle>(null)
  const trade = (next: string) => {
    setParam('symbol', next)
    ticket.current?.trade(next)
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
        <NoAccount world={world} title="No account yet" description="A paper account holds the simulated cash you trade with. Create one to place orders." />
      ) : (
        <div className="flex flex-col gap-4">
          <AccountSummary accountId={accountId} />
          <div className="grid items-start gap-4 page-xl:grid-cols-[20rem_minmax(0,1fr)] page-2xl:grid-cols-[22rem_minmax(0,1fr)]">
            {/* It stays when the user chooses another account, but not when the account it was written for is gone. */}
            <OrderTicket key={`ticket ${selection.replaced}`} ref={ticket} accountId={accountId} worldId={worldId} currency={currency} competitionId={account?.competition_id ?? null} symbol={symbol} onSymbolChange={(next) => setParam('symbol', next)} positions={positions.data} still={still} />
            {/* Keyed by account: pages, filters and an open order belong to the account they were chosen in. */}
            <Card key={accountId} flush className="min-w-0">
              <Tabs
                aria-label="Account activity"
                value={tab}
                onValueChange={(next) => setParam('tab', next === 'positions' ? '' : next)}
                className="gap-0! [&>[role=tablist]]:px-2"
                tabs={[
                  { value: 'positions', label: 'Positions', content: <PositionsTable accountId={accountId} currency={currency} readOnly={still} onTrade={trade} /> },
                  { value: 'orders', label: 'Orders', content: <OrdersTable accountId={accountId} currency={currency} worldTime={isReplay} readOnly={still} /> },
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
