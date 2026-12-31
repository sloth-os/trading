/** Orders of an account: list with status, detail drawer with the status timeline, cancel and replace. */
import { useMemo, useState, type FormEvent } from 'react'
import { Link } from 'react-router'

import { isGone } from '@/lib/api'
import { dec, formatMoney, formatPercent, formatPrice, formatQty } from '@/lib/format'
import { useKept } from '@/lib/kept'
import { announce, useWhenGone } from '@/lib/mutations'
import { Badge, Button, Callout, Change, DataTable, Dialog, Drawer, EmptyState, ErrorState, Field, KeyValueList, NumberInput, RefreshFailed, SegmentedControl, SkeletonText, Time, keepPlace, useConfirm, useCursorPagination, useToast, type Column, type Tone } from '@/ui'

import { Failure, noticeFailure } from '../simulator/forms'
import { useAccountDetail, useCancelAllOrders, useCancelOrder, useOrderDetail, useOrders, useReplaceOrder } from './api'
import { EVENT_REASONS, needsLimit, needsStop, percentToFraction, REJECT_HINTS } from './ticket'
import { humanizeCode, isWorking, ORDER_TYPE_LABELS, STATUS_LABELS, TIF_LABELS, type Order, type OrderEvent, type OrderLeg, type OrderReplace, type OrderStatus } from './types'

const STATUS_TONES: Record<OrderStatus, Tone> = {
  held: 'neutral',
  new: 'info',
  partially_filled: 'warning',
  filled: 'success',
  canceled: 'neutral',
  expired: 'neutral',
  rejected: 'danger',
}

export function OrderStatusBadge({ status }: { status: OrderStatus }) {
  return <Badge tone={STATUS_TONES[status]}>{STATUS_LABELS[status]}</Badge>
}

/** The prices of an order in words: `Limit $187.50`, `Stop $109.56`, `Trail 5.00%`. */
export function describeOrderPrice(order: Pick<Order, 'type' | 'limit_price' | 'stop_price' | 'trail_amount' | 'trail_percent'>, currency: string): string {
  const parts: string[] = []
  if (order.stop_price !== null) parts.push(`Stop ${formatPrice(order.stop_price, { currency, exact: true })}`)
  if (order.limit_price !== null) parts.push(`Limit ${formatPrice(order.limit_price, { currency, exact: true })}`)
  if (order.trail_percent !== null) parts.push(`Trail ${formatPercent(order.trail_percent)}`)
  if (order.trail_amount !== null) parts.push(`Trail ${formatMoney(order.trail_amount, { currency })}`)
  if (parts.length === 0) return order.type === 'market' ? 'Market' : 'Set when the entry fills'
  return parts.join(', ')
}

function sizeOf(order: Pick<Order, 'qty' | 'notional'>, currency: string): string {
  return order.qty !== null ? formatQty(order.qty) : formatMoney(order.notional, { currency })
}

/* ---- Replace ---- */

function ReplaceDialog({ accountId, order, currency, onClose }: { accountId: number; order: Order | OrderLeg; currency: string; onClose: () => void }) {
  const replace = useReplaceOrder(accountId)
  const toast = useToast()
  const whenGone = useWhenGone()
  const [qty, setQty] = useState(order.qty ?? '')
  const [limitPrice, setLimitPrice] = useState(order.limit_price ?? '')
  const [stopPrice, setStopPrice] = useState(order.stop_price ?? '')
  const trailIsPercent = order.trail_percent !== null
  const [trail, setTrail] = useState(order.trail_percent !== null ? dec.toPlainString(dec.stripZeros(dec.mul(order.trail_percent, '100'))) : (order.trail_amount ?? ''))

  const body: OrderReplace = {}
  const changed = (next: string, previous: string | null) => next.trim() !== '' && (previous === null || dec.cmp(next, previous) !== 0)
  if (order.qty !== null && changed(qty, order.qty)) body.qty = qty
  if (needsLimit(order.type) && changed(limitPrice, order.limit_price)) body.limit_price = limitPrice
  if (needsStop(order.type) && changed(stopPrice, order.stop_price)) body.stop_price = stopPrice
  if (order.type === 'trailing_stop' && trail.trim() !== '') {
    if (trailIsPercent) {
      const fraction = percentToFraction(trail)
      if (order.trail_percent === null || dec.cmp(fraction, order.trail_percent) !== 0) body.trail_percent = fraction
    } else if (changed(trail, order.trail_amount)) body.trail_amount = trail
  }
  const hasChange = Object.keys(body).length > 0
  const invalid = [qty, limitPrice, stopPrice, trail].some((value) => value.trim() !== '' && dec.sign(value) <= 0)

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    if (!hasChange || invalid) return
    announce(replace.mutateAsync({ orderId: order.id, body }, { onSuccess: onClose }), { onSuccess: () => toast.success('Order replaced', `Order #${order.id} was updated.`), onError: whenGone(noticeFailure(toast, `Could not replace order #${order.id}`, `Order #${order.id} may have been changed. Look at the order list before you try again.`)) })
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Replace order #${order.id}`}
      description={`${order.side === 'buy' ? 'Buy' : 'Sell'} ${order.symbol}, ${ORDER_TYPE_LABELS[order.type].toLowerCase()}. The order keeps its number; a partially filled order can only reduce its remaining quantity.`}
      footer={
        <>
          <Button onClick={onClose}>Keep as is</Button>
          <Button variant="primary" type="submit" form="replace-order" loading={replace.isPending} disabled={!hasChange || invalid}>
            Replace order
          </Button>
        </>
      }
    >
      <form id="replace-order" onSubmit={onSubmit} className="flex flex-col gap-3" noValidate>
        {order.qty !== null ? (
          <Field label="Quantity" hint={dec.sign(order.filled_qty) > 0 ? `${formatQty(order.filled_qty)} already filled.` : undefined}>
            <NumberInput value={qty} onValueChange={setQty} maxDecimals={8} min="0" numeric />
          </Field>
        ) : null}
        {needsStop(order.type) ? (
          <Field label="Stop price">
            <NumberInput value={stopPrice} onValueChange={setStopPrice} maxDecimals={4} min="0" numeric suffix={currency} />
          </Field>
        ) : null}
        {needsLimit(order.type) ? (
          <Field label="Limit price">
            <NumberInput value={limitPrice} onValueChange={setLimitPrice} maxDecimals={4} min="0" numeric suffix={currency} />
          </Field>
        ) : null}
        {order.type === 'trailing_stop' ? (
          <Field label={trailIsPercent ? 'Trail percent' : 'Trail amount'}>
            <NumberInput value={trail} onValueChange={setTrail} maxDecimals={4} min="0" numeric suffix={trailIsPercent ? '%' : currency} />
          </Field>
        ) : null}
        {order.type === 'market' && order.qty === null ? <Callout tone="info">An order sized by amount cannot be changed. Cancel it and submit a new one.</Callout> : null}
        <Failure error={replace.error} title="The order was not replaced" unsure="The order may have been changed. Look at the order list before you try again." />
      </form>
    </Dialog>
  )
}

/* ---- Detail ---- */

const EVENT_LABELS: Record<string, string> = {
  accepted: 'Accepted',
  activated: 'Released (entry filled)',
  triggered: 'Stop triggered',
  fill: 'Fill',
  replaced: 'Replaced',
  canceled: 'Canceled',
  expired: 'Expired',
  rejected: 'Rejected',
}

const LEG_LABELS: Record<string, string> = { take_profit: 'Take-profit', stop_loss: 'Stop-loss', trailing_stop: 'Trailing stop-loss' }

/** `Limit price $187.50 → $185.00` for every part of the order that was changed. */
function changesText(data: OrderEvent['data'], currency: string): string {
  const price = (value: string) => formatPrice(value, { currency, exact: true })
  const parts: [key: string, label: string, format: (value: string) => string][] = [
    ['qty', 'Quantity', (value) => formatQty(value)],
    ['stop_price', 'Stop price', price],
    ['limit_price', 'Limit price', price],
    ['trail_amount', 'Trail', price],
    ['trail_percent', 'Trail', (value) => formatPercent(value)],
  ]
  return parts
    .flatMap(([key, label, format]) => {
      const { from, to } = (data[key] ?? {}) as { from?: string | null; to?: string }
      return typeof to === 'string' ? [`${label} ${typeof from === 'string' ? `${format(from)} → ` : ''}${format(to)}`] : []
    })
    .join(', ')
}

/** What the data of an event add to its name, in plain words. */
function eventText({ kind, data }: OrderEvent, currency: string): string {
  const text = (key: string) => (typeof data[key] === 'string' || typeof data[key] === 'number' ? String(data[key]) : '')
  const price = (key: string) => formatPrice(text(key), { currency })
  const reason = text('reason')
  switch (kind) {
    case 'fill': {
      const realized = text('realized_pnl')
      return `${formatQty(text('qty'))} at ${price('price')}${realized && !dec.isZero(realized) ? `, realized ${formatMoney(realized, { currency, sign: 'always' })}` : ''}`
    }
    case 'activated':
      return `Entry price ${price('entry')}`
    case 'replaced':
      return reason === 'split' ? `Stock split, ratio ${text('ratio')}` : changesText(data, currency)
    case 'rejected': {
      const figures = text('required') ? `needed ${formatMoney(text('required'), { currency })}, available ${formatMoney(text('available'), { currency })}` : text('detail')
      return figures ? `${humanizeCode(reason)}: ${figures}` : humanizeCode(reason)
    }
    default:
      if (text('leg')) return `${LEG_LABELS[text('leg')] ?? 'Exit'} of order #${text('parent')}`
      if (reason) return EVENT_REASONS[reason] ?? humanizeCode(reason)
      return text('ref_price') ? `Reference price ${price('ref_price')}` : ''
  }
}

function OrderDetailDrawer({ accountId, orderId, currency, worldTime, readOnly, onClose, onReplace, onCancel }: { accountId: number; orderId: number; currency: string; worldTime: boolean; readOnly: boolean; onClose: () => void; onReplace: (order: Order | OrderLeg) => void; onCancel: (order: Order | OrderLeg) => void }) {
  const detail = useOrderDetail(accountId, orderId)
  const gone = isGone(detail.error)
  const order = gone ? undefined : detail.data
  return (
    <Drawer open onOpenChange={(open) => !open && onClose()} title={`Order #${orderId}`} description={order ? `${order.side === 'buy' ? 'Buy' : 'Sell'} ${order.symbol}, ${ORDER_TYPE_LABELS[order.type].toLowerCase()}` : undefined}>
      {detail.isPending ? <SkeletonText lines={8} /> : null}
      {gone ? <EmptyState compact title="This order does not exist any more" description="A reset of the account erases its orders." /> : null}
      {detail.error && !gone && !order ? <ErrorState error={detail.error} title="Could not load the order" onRetry={() => void detail.refetch()} compact /> : null}
      {order ? (
        <div className="flex flex-col gap-5">
          <RefreshFailed queries={[detail]} />
          <div className="flex flex-wrap items-center gap-2">
            <OrderStatusBadge status={order.status} />
            {isWorking(order) && !readOnly ? (
              <>
                <Button size="sm" onClick={() => onReplace(order)}>
                  Replace
                </Button>
                <Button size="sm" variant="danger-ghost" onClick={() => onCancel(order)}>
                  Cancel order
                </Button>
              </>
            ) : null}
          </div>
          {order.status === 'rejected' && order.reject_reason ? (
            <Callout tone="danger" title={`Rejected: ${humanizeCode(order.reject_reason).toLowerCase()}`}>
              {REJECT_HINTS[order.reject_reason] ?? 'The simulator refused this order.'}
            </Callout>
          ) : null}
          <KeyValueList
            items={[
              { label: 'Size', value: <span className="tnum">{sizeOf(order, currency)}</span> },
              { label: 'Filled', value: <span className="tnum">{formatQty(order.filled_qty)}</span> },
              { label: 'Average fill price', value: <span className="tnum">{formatPrice(order.avg_fill_price, { currency })}</span> },
              { label: 'Price', value: describeOrderPrice(order, currency) },
              { label: 'Reference price', value: <span className="tnum">{formatPrice(order.ref_price, { currency })}</span> },
              { label: 'Time in force', value: TIF_LABELS[order.tif] },
              { label: 'Submitted', value: <Time value={order.submitted_ts} world={worldTime} /> },
              ...(order.closed_ts ? [{ label: 'Closed', value: <Time value={order.closed_ts} world={worldTime} /> }] : []),
              { label: 'Source', value: humanizeCode(order.source) },
              ...(order.reduce_only ? [{ label: 'Reduce only', value: 'Yes' }] : []),
              ...(order.note ? [{ label: 'Note', value: <span className="break-words whitespace-pre-wrap">{order.note}</span> }] : []),
            ]}
          />

          <section aria-labelledby="order-timeline">
            <h3 id="order-timeline" className="mb-2 text-xs font-semibold text-muted">
              Status timeline
            </h3>
            {order.events.length === 0 ? (
              <p className="text-sm text-muted">No events were recorded.</p>
            ) : (
              <ol className="relative ml-1.5 flex flex-col gap-3 border-l border-line pl-4">
                {order.events.map((event) => (
                  <li key={event.id} className="relative text-sm">
                    <span aria-hidden="true" className="absolute top-1.5 -left-[1.3rem] size-2 rounded-full border border-line-strong bg-surface" />
                    <span className="font-medium">{EVENT_LABELS[event.kind] ?? humanizeCode(event.kind)}</span>
                    <span className="ml-2 text-xs text-muted">
                      <Time value={event.ts} world={worldTime} />
                    </span>
                    {eventText(event, currency) ? <p className="tnum text-xs text-muted">{eventText(event, currency)}</p> : null}
                  </li>
                ))}
              </ol>
            )}
          </section>

          {order.fills.length > 0 ? (
            <section aria-labelledby="order-fills">
              <h3 id="order-fills" className="mb-2 text-xs font-semibold text-muted">
                Fills
              </h3>
              <ul className="flex flex-col gap-1 text-sm">
                {order.fills.map((fill) => (
                  <li key={fill.id} className="tnum flex flex-wrap justify-between gap-x-3">
                    <span>
                      {formatQty(fill.qty)} at {formatPrice(fill.price, { currency })}
                    </span>
                    <span className="text-muted">
                      commission {formatMoney(fill.commission, { currency })} · <Time value={fill.ts} world={worldTime} />
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          {order.legs && order.legs.length > 0 ? (
            <section aria-labelledby="order-legs">
              <h3 id="order-legs" className="mb-2 text-xs font-semibold text-muted">
                Bracket exits
              </h3>
              <ul className="flex flex-col gap-2 text-sm">
                {order.legs.map((leg) => (
                  <li key={leg.id} className="flex flex-wrap items-center justify-between gap-2">
                    <span>
                      #{leg.id} {leg.type === 'limit' ? 'Take-profit' : 'Stop-loss'}: {describeOrderPrice(leg, currency)}
                    </span>
                    <span className="flex items-center gap-1">
                      <OrderStatusBadge status={leg.status} />
                      {leg.status === 'new' && !readOnly ? (
                        <Button size="sm" variant="ghost" onClick={() => onReplace(leg)} aria-label={`Replace order ${leg.id}`}>
                          Replace
                        </Button>
                      ) : null}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </div>
      ) : null}
    </Drawer>
  )
}

/* ---- List ---- */

export interface OrdersTableProps {
  /** Null while the accounts are on their way. */
  accountId: number | null
  currency?: string
  /** Times are simulated (replay world). */
  worldTime?: boolean
  /** Dashboard variant: open orders only, fewer columns, no filter. */
  compact?: boolean
  /** All orders with their history, without the actions of an account that trades. */
  readOnly?: boolean
}

type StatusFilter = 'open' | 'closed' | 'all'

export function OrdersTable({ accountId, currency = 'USD', worldTime = false, compact = false, readOnly = false }: OrdersTableProps) {
  const [status, setStatus] = useKept<StatusFilter>(`orders ${accountId}: status`, readOnly ? 'all' : 'open')
  const pager = useCursorPagination(`orders ${accountId}`, compact ? 10 : 25)
  const orders = useOrders(accountId, { status: compact ? 'open' : status, cursor: pager.cursor, limit: pager.limit })
  const cancel = useCancelOrder(accountId)
  const cancelAll = useCancelAllOrders(accountId)
  const confirm = useConfirm()
  const toast = useToast()
  const [detailId, setDetailId] = useState<number | null>(null)
  const [replacing, setReplacing] = useState<Order | OrderLeg | null>(null)

  const cancelOrder = async (order: Order | OrderLeg) => {
    const ok = await confirm({
      title: `Cancel order #${order.id}?`,
      description: `${order.side === 'buy' ? 'Buy' : 'Sell'} ${order.symbol}, ${ORDER_TYPE_LABELS[order.type].toLowerCase()}. Bracket exits attached to it are canceled too.`,
      confirmLabel: 'Cancel order',
      cancelLabel: 'Keep order',
      tone: 'danger',
    })
    if (!ok) return
    announce(cancel.mutateAsync(order.id), {
      onSuccess: () => toast.success('Order canceled', `Order #${order.id} for ${order.symbol}.`),
      onError: noticeFailure(toast, `Could not cancel order #${order.id}`, `Order #${order.id} may have been canceled. Look at the order list before you try again.`),
    })
  }

  const cancelEverything = async () => {
    const ok = await confirm({ title: 'Cancel all working orders?', description: 'Every working and held order of this account is canceled.', confirmLabel: 'Cancel all orders', cancelLabel: 'Keep orders', tone: 'danger' })
    if (!ok) return
    announce(cancelAll.mutateAsync(undefined), {
      onSuccess: (result) => toast.success('Orders canceled', `${result.canceled} ${result.canceled === 1 ? 'order was' : 'orders were'} canceled.`),
      onError: noticeFailure(toast, 'Could not cancel the orders', 'The orders may have been canceled. Look at the order list before you try again.'),
    })
  }

  const columns = useMemo<Column<Order>[]>(() => {
    const all: Column<Order>[] = [
      { id: 'submitted', header: 'Submitted', nowrap: true, times: true, hideBelow: 'md', cell: (row) => <Time value={row.submitted_ts} world={worldTime} /> },
      {
        id: 'symbol',
        header: 'Symbol',
        nowrap: true,
        cell: (row) => (
          <Link to={`/markets/${encodeURIComponent(row.symbol)}`} className="font-medium text-accent-text hover:underline" onClick={(event) => event.stopPropagation()}>
            {row.symbol}
          </Link>
        ),
        narrow: (row) => (
          <>
            {row.side === 'buy' ? 'Buy' : 'Sell'} {sizeOf(row, currency)}
          </>
        ),
      },
      { id: 'side', header: 'Side', hideBelow: 'md', cell: (row) => (row.side === 'buy' ? 'Buy' : 'Sell') },
      { id: 'type', header: 'Type', hideBelow: 'lg', cell: (row) => ORDER_TYPE_LABELS[row.type] + (row.parent_order_id !== null ? ' (bracket exit)' : '') },
      { id: 'size', header: 'Size', align: 'right', hideBelow: 'md', cell: (row) => sizeOf(row, currency) },
      { id: 'filled', header: 'Filled', align: 'right', hideBelow: 'lg', cell: (row) => formatQty(row.filled_qty) },
      { id: 'price', header: 'Price', align: 'right', cell: (row) => (row.avg_fill_price !== null ? formatPrice(row.avg_fill_price, { currency }) : describeOrderPrice(row, currency)) },
      { id: 'tif', header: 'Time in force', hideBelow: 'xl', cell: (row) => TIF_LABELS[row.tif] },
      {
        id: 'status',
        header: 'Status',
        cell: (row) => (
          <span className="inline-flex flex-wrap items-center gap-1">
            <OrderStatusBadge status={row.status} />
            {row.status === 'rejected' && row.reject_reason ? <span className="text-xs text-muted">{humanizeCode(row.reject_reason)}</span> : null}
          </span>
        ),
      },
    ]
    return compact ? all.filter((column) => !['submitted', 'filled', 'tif', 'type'].includes(column.id)) : all
  }, [currency, worldTime, compact])

  // Of the whole account: the page in view may show none of them.
  const working = useAccountDetail(accountId).data?.open_orders ?? (orders.data?.items ?? []).filter(isWorking).length

  return (
    <div className="flex flex-col">
      {compact ? null : (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2">
          <SegmentedControl
            aria-label="Order status"
            size="sm"
            value={status}
            onValueChange={(next) => {
              setStatus(next)
              pager.reset()
            }}
            options={[
              { value: 'open', label: 'Working' },
              { value: 'closed', label: 'Closed' },
              { value: 'all', label: 'All' },
            ]}
          />
          {readOnly || working === 0 ? null : (
            <Button ref={keepPlace} size="sm" variant="danger-ghost" onClick={() => void cancelEverything()} loading={cancelAll.isPending}>
              Cancel all
            </Button>
          )}
        </div>
      )}
      <DataTable
        caption={compact ? 'Open orders' : 'Orders'}
        phoneBelow={compact ? undefined : 42}
        columns={columns}
        rows={orders.data?.items}
        rowKey={(row) => row.id}
        loading={orders.isPending}
        refreshing={orders.isFetching && !orders.isPending}
        error={orders.error ?? undefined}
        onRetry={() => void orders.refetch()}
        dense={compact}
        onRowClick={(row) => setDetailId(row.id)}
        rowLabel={(row) => `order ${row.id}, ${row.side} ${row.symbol}`}
        rowActions={(row) => [
          { label: 'Details and timeline', onSelect: () => setDetailId(row.id) },
          ...(isWorking(row) && !readOnly ? [{ label: 'Replace', onSelect: () => setReplacing(row), disabled: row.status === 'held' }, { label: 'Cancel order', tone: 'danger' as const, onSelect: () => void cancelOrder(row) }] : []),
        ]}
        pagination={compact ? undefined : pager.bind(orders.data, orders.isFetching)}
        empty={
          <EmptyState
            compact
            title={compact || status === 'open' ? 'No working orders' : 'No orders yet'}
            description={readOnly ? undefined : compact || status === 'open' ? 'Orders that wait for a fill appear here.' : 'Orders you place with the ticket appear here, including rejected ones.'}
          />
        }
      />
      {accountId !== null && detailId !== null ? (
        <OrderDetailDrawer
          accountId={accountId}
          orderId={detailId}
          currency={currency}
          worldTime={worldTime}
          readOnly={readOnly}
          onClose={() => setDetailId(null)}
          onReplace={(order) => setReplacing(order)}
          onCancel={(order) => void cancelOrder(order)}
        />
      ) : null}
      {accountId !== null && replacing ? <ReplaceDialog accountId={accountId} order={replacing} currency={currency} onClose={() => setReplacing(null)} /> : null}
    </div>
  )
}

/** Signed realized profit of a fill or trade; zero is shown plainly. */
export function Pnl({ value, currency }: { value: string; currency: string }) {
  return dec.isZero(value) ? <span className="tnum text-muted">{formatMoney(value, { currency })}</span> : <Change value={value} kind="money" currency={currency} />
}
