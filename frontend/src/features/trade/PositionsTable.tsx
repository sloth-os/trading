/** Open positions of an account, with a close button per position. */
import { useMemo } from 'react'
import { Link } from 'react-router'

import { dec, formatMoney, formatPrice, formatQty } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Badge, Button, Change, DataTable, EmptyState, useConfirm, useToast, type Column } from '@/ui'

import { noticeFailure } from '../simulator/forms'
import { useClosePosition, usePositions } from './api'
import type { Position } from './types'

export interface PositionsTableProps {
  /** Null while the accounts are on their way. */
  accountId: number | null
  currency?: string
  /** Fewer columns, no sorting controls (dashboard). */
  compact?: boolean
  /** Without the actions of an account that trades. */
  readOnly?: boolean
  /** Called when the user wants to trade a symbol (fills the ticket). */
  onTrade?: (symbol: string) => void
}

/** The price is without a dividend that quotes still contain. */
function ExDividend({ position, currency }: { position: Position; currency: string }) {
  if (position.dividend_ahead === null) return null
  const amount = formatMoney(dec.abs(position.dividend_ahead), { currency })
  const booked = dec.sign(position.dividend_ahead) < 0 ? `The dividend of ${amount} for the shares sold short is already charged` : `The dividend of ${amount} is already in the cash balance`
  const reason = `${booked}, so this price is without it. Quotes contain it until the share trades without it.`
  return (
    <span className="block text-2xs whitespace-nowrap text-subtle" title={reason}>
      <span aria-hidden>ex dividend</span>
      <span className="sr-only">{reason}</span>
    </span>
  )
}

export function PositionsTable({ accountId, currency = 'USD', compact = false, readOnly = false, onTrade }: PositionsTableProps) {
  const positions = usePositions(accountId)
  const close = useClosePosition(accountId)
  const confirm = useConfirm()
  const toast = useToast()

  const closePosition = async (position: Position) => {
    const ok = await confirm({
      title: `Close the ${position.symbol} position?`,
      // No quantity: the order is for all that is held when it is given, which may have changed while the question stood here.
      description: `A market order for the whole position is submitted. All other open orders for ${position.symbol} are canceled, protective stops included.`,
      confirmLabel: 'Close position',
      tone: 'danger',
    })
    if (!ok) return
    announce(close.mutateAsync(position.symbol), {
      onSuccess: (order) => toast.success('Closing order submitted', `Order #${order.id} for ${order.symbol}.`),
      onError: noticeFailure(toast, `Could not close ${position.symbol}`, `The order that closes ${position.symbol} may have been placed. Look at the positions and the order list before you try again.`),
    })
  }

  const columns = useMemo<Column<Position>[]>(() => {
    const all: Column<Position>[] = [
      {
        id: 'symbol',
        header: 'Symbol',
        nowrap: true,
        sortValue: (row) => row.symbol,
        cell: (row) => (
          <span className="flex flex-wrap items-center gap-x-2">
            <Link to={`/markets/${encodeURIComponent(row.symbol)}`} className="font-medium text-accent-text hover:underline">
              {row.symbol}
            </Link>
            {dec.sign(row.qty) < 0 ? <Badge tone="warning">Short</Badge> : null}
          </span>
        ),
        narrow: (row) => (
          <>
            {formatQty(row.qty)}
            {row.mark === null ? <span title="No price available: valued at cost"> at cost</span> : ` at ${formatPrice(row.mark, { currency })}`}
            {compact ? null : <span className="block">avg. {formatPrice(row.avg_cost, { currency })}</span>}
            <ExDividend position={row} currency={currency} />
          </>
        ),
      },
      { id: 'qty', header: 'Quantity', align: 'right', hideBelow: 'md', sortValue: (row) => dec.toNumber(row.qty), cell: (row) => formatQty(row.qty) },
      { id: 'avg_cost', header: 'Avg. cost', headerLabel: 'Average cost', align: 'right', hideBelow: 'lg', cell: (row) => formatPrice(row.avg_cost, { currency }) },
      {
        id: 'mark',
        header: 'Price',
        align: 'right',
        hideBelow: 'md',
        cell: (row) => (
          <>
            {row.mark === null ? <span title="No price available: valued at cost">—</span> : formatPrice(row.mark, { currency })}
            {/* In a card too narrow for the column of its own; the breakpoint is that of hideBelow 'lg'. */}
            {compact ? null : <span className="block text-2xs whitespace-nowrap text-subtle @min-[56rem]:hidden">avg. {formatPrice(row.avg_cost, { currency })}</span>}
            <ExDividend position={row} currency={currency} />
          </>
        ),
      },
      {
        id: 'value',
        header: 'Value',
        headerLabel: 'Market value',
        align: 'right',
        nowrap: true,
        sortValue: (row) => dec.toNumber(row.market_value),
        cell: (row) => formatMoney(row.market_value, { currency }),
        narrow: (row) => (
          <span title="Unrealized profit and loss">
            <span className="sr-only">Unrealized profit and loss: </span>
            <Change value={row.unrealized_pnl} kind="money" currency={currency} />
          </span>
        ),
      },
      { id: 'unrealized', header: 'Unrealized P&L', headerLabel: 'Unrealized profit and loss', align: 'right', hideBelow: 'md', sortValue: (row) => dec.toNumber(row.unrealized_pnl), cell: (row) => <Change value={row.unrealized_pnl} kind="money" currency={currency} /> },
      { id: 'realized', header: 'Realized P&L', headerLabel: 'Realized profit and loss', align: 'right', hideBelow: 'lg', cell: (row) => <Change value={row.realized_pnl} kind="money" currency={currency} /> },
      {
        id: 'actions',
        header: <span className="sr-only">Actions</span>,
        headerLabel: 'Actions',
        align: 'right',
        nowrap: true,
        cell: (row) => (
          // The buttons bring white space of their own.
          <span className="-mr-1 -ml-2 inline-flex gap-1 @min-[24rem]:-mr-2">
            {onTrade ? (
              <Button size="sm" variant="ghost" onClick={() => onTrade(row.symbol)} aria-label={`Trade ${row.symbol}`}>
                Trade
              </Button>
            ) : null}
            <Button size="sm" variant="danger-ghost" onClick={() => void closePosition(row)} aria-label={`Close ${row.symbol} position`} loading={close.isPending && close.variables === row.symbol} disabled={close.isPending}>
              Close
            </Button>
          </span>
        ),
      },
    ]
    const shown = readOnly ? all.filter((column) => column.id !== 'actions') : all
    return compact ? shown.filter((column) => !['avg_cost', 'realized'].includes(column.id)).map((column) => ({ ...column, sortValue: undefined })) : shown
    // closePosition changes every render; the columns only depend on what it closes over through `close`.
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [currency, compact, readOnly, onTrade, close.isPending, close.variables])

  return (
    <DataTable
      caption="Positions"
      phoneBelow={compact ? 40 : 42}
      columns={columns}
      rows={positions.data}
      rowKey={(row) => row.symbol}
      loading={positions.isPending}
      refreshing={positions.isFetching && !positions.isPending}
      error={positions.error ?? undefined}
      onRetry={() => void positions.refetch()}
      dense={compact}
      defaultSort={compact ? undefined : { columnId: 'value', direction: 'desc' }}
      empty={<EmptyState compact title="No open positions" description={readOnly ? undefined : 'Positions appear here when an order fills.'} />}
    />
  )
}
