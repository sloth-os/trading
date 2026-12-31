/** Executions, the cash ledger and round-trip trades of an account. */
import { Link } from 'react-router'

import { dec, formatDuration, formatMoney, formatPrice, formatQty } from '@/lib/format'
import { Badge, Change, DataTable, EmptyState, Time, useCursorPagination, type Column } from '@/ui'

import { useFills, useLedger, useRoundTrips } from './api'
import { Pnl } from './OrdersTable'
import { humanizeCode, type Fill, type LedgerEntry, type RoundTrip } from './types'

export interface ActivityTableProps {
  /** Null while the accounts are on their way. */
  accountId: number | null
  currency?: string
  /** Times are simulated (replay world). */
  worldTime?: boolean
  /** Dashboard variant: the latest rows only, fewer columns. */
  compact?: boolean
}

function SymbolLink({ symbol }: { symbol: string }) {
  return (
    <Link to={`/markets/${encodeURIComponent(symbol)}`} className="font-medium text-accent-text hover:underline">
      {symbol}
    </Link>
  )
}

/** What a trade cost, in a second line where the card has no room for the column; the breakpoint is that of hideBelow 'lg'. */
function Costs({ name, value, currency }: { name: string; value: string; currency: string }) {
  if (dec.isZero(value)) return null
  return (
    <span className="block text-2xs whitespace-nowrap text-subtle @min-[56rem]:hidden">
      {name} {formatMoney(value, { currency })}
    </span>
  )
}

export function FillsTable({ accountId, currency = 'USD', worldTime = false, compact = false }: ActivityTableProps) {
  const pager = useCursorPagination(`fills ${accountId}`, compact ? 8 : 25)
  const fills = useFills(accountId, { cursor: pager.cursor, limit: pager.limit })
  const columns: Column<Fill>[] = [
    { id: 'ts', header: 'Time', nowrap: true, times: true, cell: (row) => <Time value={row.ts} world={worldTime} /> },
    { id: 'symbol', header: 'Symbol', nowrap: true, cell: (row) => <SymbolLink symbol={row.symbol} />, narrow: (row) => `${row.side === 'buy' ? 'Buy' : 'Sell'} ${formatQty(row.qty)}` },
    { id: 'side', header: 'Side', hideBelow: 'md', cell: (row) => (row.side === 'buy' ? 'Buy' : 'Sell') },
    { id: 'qty', header: 'Quantity', align: 'right', hideBelow: 'md', cell: (row) => formatQty(row.qty) },
    {
      id: 'price',
      header: 'Price',
      align: 'right',
      cell: (row) => (
        <>
          <span>{formatPrice(row.price, { currency })}</span>
          {compact ? null : <Costs name="fee" value={row.commission} currency={currency} />}
        </>
      ),
    },
    { id: 'notional', header: 'Value', align: 'right', hideBelow: 'lg', cell: (row) => formatMoney(row.notional, { currency }) },
    { id: 'commission', header: 'Commission', align: 'right', hideBelow: 'lg', cell: (row) => formatMoney(row.commission, { currency }) },
    { id: 'pnl', header: 'Realized P&L', headerLabel: 'Realized profit and loss', align: 'right', hideBelow: 'md', cell: (row) => <Pnl value={row.realized_pnl} currency={currency} /> },
    { id: 'order', header: 'Order', align: 'right', hideBelow: 'lg', cell: (row) => `#${row.order_id}` },
  ]
  return (
    <DataTable
      caption={compact ? 'Recent fills' : 'Fills'}
      phoneBelow={compact ? undefined : 42}
      columns={compact ? columns.filter((column) => !['notional', 'commission', 'pnl', 'order'].includes(column.id)) : columns}
      rows={fills.data?.items}
      rowKey={(row) => row.id}
      loading={fills.isPending}
      refreshing={fills.isFetching && !fills.isPending}
      error={fills.error ?? undefined}
      onRetry={() => void fills.refetch()}
      dense={compact}
      pagination={compact ? undefined : pager.bind(fills.data, fills.isFetching)}
      empty={<EmptyState compact title="No fills yet" description="Executions appear here when an order fills." />}
    />
  )
}

const LEDGER_LABELS: Record<string, string> = {
  deposit: 'Deposit',
  withdrawal: 'Withdrawal',
  withdraw: 'Withdrawal',
  trade: 'Trade',
  commission: 'Commission',
  dividend: 'Dividend',
  interest: 'Margin interest',
  borrow_fee: 'Borrow fee',
  adjustment: 'Adjustment',
  reset: 'Reset',
}

export function LedgerTable({ accountId, currency = 'USD', worldTime = false }: ActivityTableProps) {
  const pager = useCursorPagination(`ledger ${accountId}`, 25)
  const ledger = useLedger(accountId, { cursor: pager.cursor, limit: pager.limit })
  const columns: Column<LedgerEntry>[] = [
    { id: 'ts', header: 'Time', nowrap: true, times: true, cell: (row) => <Time value={row.ts} world={worldTime} /> },
    { id: 'kind', header: 'Entry', cell: (row) => LEDGER_LABELS[row.kind] ?? humanizeCode(row.kind) },
    { id: 'memo', header: 'Memo', hideBelow: 'md', cell: (row) => <span className="break-words text-muted">{row.memo || (row.ref_type ? `${humanizeCode(row.ref_type)} ${row.ref_id}` : '')}</span> },
    { id: 'amount', header: 'Amount', align: 'right', cell: (row) => <Change value={row.amount} kind="money" currency={currency} noArrow />, narrow: (row) => `Cash ${formatMoney(row.balance_after, { currency })}` },
    { id: 'balance', header: 'Cash after', align: 'right', hideBelow: 'md', cell: (row) => formatMoney(row.balance_after, { currency }) },
  ]
  return (
    <DataTable
      caption="Cash ledger"
      phoneBelow={42}
      columns={columns}
      rows={ledger.data?.items}
      rowKey={(row) => row.id}
      loading={ledger.isPending}
      refreshing={ledger.isFetching && !ledger.isPending}
      error={ledger.error ?? undefined}
      onRetry={() => void ledger.refetch()}
      pagination={pager.bind(ledger.data, ledger.isFetching)}
      empty={<EmptyState compact title="No cash movements yet" />}
    />
  )
}

export function RoundTripsTable({ accountId, currency = 'USD', worldTime = false }: ActivityTableProps) {
  const pager = useCursorPagination(`trips ${accountId}`, 25)
  const trades = useRoundTrips(accountId, { cursor: pager.cursor, limit: pager.limit })
  const columns: Column<RoundTrip>[] = [
    { id: 'symbol', header: 'Symbol', nowrap: true, cell: (row) => <SymbolLink symbol={row.symbol} />, narrow: (row) => `${row.direction === 'long' ? 'Long' : 'Short'} ${formatQty(row.qty)} at ${formatPrice(row.entry_price, { currency })}` },
    { id: 'direction', header: 'Direction', hideBelow: 'md', cell: (row) => (row.direction === 'long' ? 'Long' : 'Short') },
    { id: 'qty', header: 'Quantity', align: 'right', hideBelow: 'md', cell: (row) => formatQty(row.qty) },
    { id: 'entry', header: 'Entry', align: 'right', hideBelow: 'md', cell: (row) => formatPrice(row.entry_price, { currency }) },
    { id: 'exit', header: 'Exit', align: 'right', cell: (row) => (row.is_open ? <Badge tone="info">Open</Badge> : formatPrice(row.exit_price, { currency })) },
    { id: 'opened', header: 'Opened', nowrap: true, times: true, hideBelow: 'xl', cell: (row) => <Time value={row.entry_ts} world={worldTime} /> },
    { id: 'closed', header: 'Closed', nowrap: true, times: true, hideBelow: 'lg', cell: (row) => <Time value={row.exit_ts} world={worldTime} /> },
    { id: 'held', header: 'Held', align: 'right', hideBelow: 'md', cell: (row) => (row.holding_seconds === null ? '—' : formatDuration(row.holding_seconds * 1000)) },
    { id: 'fees', header: 'Fees', align: 'right', hideBelow: 'lg', cell: (row) => formatMoney(row.fees, { currency }) },
    {
      id: 'pnl',
      header: 'Net P&L',
      headerLabel: 'Net profit and loss',
      align: 'right',
      cell: (row) => (
        <>
          <Pnl value={row.net_pnl} currency={currency} />
          <Costs name="fees" value={row.fees} currency={currency} />
        </>
      ),
    },
  ]
  return (
    <DataTable
      caption="Round-trip trades"
      phoneBelow={42}
      columns={columns}
      rows={trades.data?.items}
      rowKey={(row, index) => `${row.symbol}-${row.entry_ts}-${index}`}
      loading={trades.isPending}
      refreshing={trades.isFetching && !trades.isPending}
      error={trades.error ?? undefined}
      onRetry={() => void trades.refetch()}
      pagination={pager.bind(trades.data, trades.isFetching)}
      empty={<EmptyState compact title="No round trips yet" description="A round trip is recorded when a position is opened and closed again." />}
    />
  )
}
