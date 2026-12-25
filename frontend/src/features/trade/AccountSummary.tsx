/** Headline figures of an account as stat tiles. */
import { cn } from '@/lib/cn'
import { dec, formatMoney } from '@/lib/format'
import { Callout, Change, ErrorState, RefreshFailed, StatTile } from '@/ui'

import { useAccountDetail } from './api'
import { StandstillNotice } from './StandstillNotice'

export interface AccountSummaryProps {
  /** Null while the accounts are on their way. */
  accountId: number | null
  /** Change of equity since the previous close (from the equity curve); replaces the since-inception figure. */
  dayChange?: { amount: number; ratio: number | null } | null
  /** The tiles sit beside another column: two per row until the screen is very wide. */
  narrow?: boolean
  className?: string
}

export function AccountSummary({ accountId, dayChange, narrow = false, className }: AccountSummaryProps) {
  const detail = useAccountDetail(accountId)
  const account = detail.data
  const loading = detail.isPending
  const currency = account?.currency ?? 'USD'
  const closed = account?.status === 'closed'
  if (detail.error && !account) return <ErrorState error={detail.error} title="Could not load the account" onRetry={() => void detail.refetch()} compact className={className} />
  return (
    <div className={className}>
      <StandstillNotice standstill={closed ? null : account?.standstill} competitionId={account?.competition_id} worldKind={account?.world_kind} className="mb-3" />
      <div className={cn('grid grid-cols-2 gap-3', narrow ? 'page-2xl:grid-cols-4' : 'page-lg:grid-cols-4')}>
        <StatTile
          label="Equity"
          loading={loading}
          value={formatMoney(account?.equity, { currency })}
          delta={
            !account ? undefined : dayChange ? (
              <>
                <Change value={dayChange.amount} kind="money" currency={currency} />
                {dayChange.ratio !== null ? (
                  <span>
                    (<Change value={dayChange.ratio} kind="percent" noArrow />)
                  </span>
                ) : null}
              </>
            ) : (
              <Change value={account.net_pnl} kind="money" currency={currency} />
            )
          }
          deltaLabel={dayChange ? 'since the previous close' : 'since inception'}
        />
        <StatTile label="Cash" loading={loading} value={formatMoney(account?.cash, { currency })} hint={account && !dec.isZero(account.reserved) ? `${formatMoney(account.reserved, { currency })} reserved for orders` : undefined} />
        {closed ? (
          <StatTile label="Return" value={<Change value={account.total_return} kind="percent" />} hint="On the money paid in" />
        ) : (
          <StatTile label="Buying power" loading={loading} value={formatMoney(account?.buying_power, { currency })} hint={account ? (account.kind === 'margin' ? 'Margin account' : 'Cash account') : undefined} />
        )}
        <StatTile
          label="Unrealized P&L"
          loading={loading}
          value={account ? <Change value={account.unrealized_pnl} kind="money" currency={currency} /> : '—'}
          hint={account ? `Realized ${formatMoney(account.realized_pnl, { currency, sign: 'always' })}` : undefined}
        />
      </div>
      <RefreshFailed queries={[detail]} className="mt-3" />
      {account?.margin_call && !closed ? (
        <Callout tone="danger" title="Margin call" className="mt-3">
          Equity is below the maintenance requirement of {formatMoney(account.maintenance_requirement, { currency })}. Only orders that reduce risk are accepted, and positions are liquidated if the deficit
          persists.{account.is_public ? ' To deposit cash, take the account off the leaderboard first.' : null}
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
