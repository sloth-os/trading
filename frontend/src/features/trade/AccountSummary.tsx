/** Headline figures of an account as stat tiles. */
import { dec, formatMoney } from '@/lib/format'
import { Callout, Change, ErrorState, StatTile } from '@/ui'

import { useAccountDetail } from './api'

export interface AccountSummaryProps {
  accountId: number | null
  className?: string
}

export function AccountSummary({ accountId, className }: AccountSummaryProps) {
  const detail = useAccountDetail(accountId)
  const account = detail.data
  const loading = detail.isPending && accountId !== null
  const currency = account?.currency ?? 'USD'
  if (detail.error) return <ErrorState error={detail.error} title="Could not load the account" onRetry={() => void detail.refetch()} compact className={className} />
  return (
    <div className={className}>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatTile
          label="Equity"
          loading={loading}
          value={formatMoney(account?.equity, { currency })}
          delta={account ? <Change value={account.net_pnl} kind="money" currency={currency} /> : undefined}
          deltaLabel="since inception"
        />
        <StatTile label="Cash" loading={loading} value={formatMoney(account?.cash, { currency })} hint={account && !dec.isZero(account.reserved) ? `${formatMoney(account.reserved, { currency })} reserved for orders` : undefined} />
        <StatTile label="Buying power" loading={loading} value={formatMoney(account?.buying_power, { currency })} hint={account ? (account.kind === 'margin' ? 'Margin account' : 'Cash account') : undefined} />
        <StatTile
          label="Unrealized P&L"
          loading={loading}
          value={account ? <Change value={account.unrealized_pnl} kind="money" currency={currency} /> : '—'}
          hint={account ? `Realized ${formatMoney(account.realized_pnl, { currency, sign: 'always' })}` : undefined}
        />
      </div>
      {account?.margin_call ? (
        <Callout tone="danger" title="Margin call" className="mt-3">
          Equity is below the maintenance requirement of {formatMoney(account.maintenance_requirement, { currency })}. Only orders that reduce risk are accepted, and positions are liquidated if the deficit
          persists.
        </Callout>
      ) : null}
      {account && account.stale_symbols.length > 0 ? (
        <Callout tone="warning" className="mt-3">
          No price is available for {account.stale_symbols.join(', ')}: {account.stale_symbols.length === 1 ? 'it is' : 'they are'} valued at cost.
        </Callout>
      ) : null}
    </div>
  )
}
