/**
 * A trade proposal: the orders a model wants to place, shown in full before anything happens. Approving
 * submits them through the normal order path (validation and risk limits run again); rejecting discards
 * them. Rationale text comes from a model and is shown as plain text.
 */
import { Link } from 'react-router'

import { formatMoney, formatPercent, formatPrice, formatQty } from '@/lib/format'
import { Badge, Button, Callout, Time, useToast, type Tone } from '@/ui'

import { useAccounts, useWorlds } from '../simulator/api'
import { useProposalDecision, type Proposal, type ProposalStatus } from './api'

const STATUS: Record<ProposalStatus, { label: string; tone: Tone }> = {
  pending: { label: 'Waiting for your decision', tone: 'warning' },
  approved: { label: 'Approved', tone: 'info' },
  executed: { label: 'Approved and submitted', tone: 'success' },
  failed: { label: 'Approved, but not submitted', tone: 'danger' },
  rejected: { label: 'Rejected', tone: 'neutral' },
  expired: { label: 'Expired', tone: 'neutral' },
}

const ORDER_TYPES: Record<string, string> = { market: 'Market', limit: 'Limit', stop: 'Stop', stop_limit: 'Stop limit', trailing_stop: 'Trailing stop' }
const TIFS: Record<string, string> = { day: 'Day', gtc: 'Good till canceled', ioc: 'Immediate or cancel', fok: 'Fill or kill', opg: 'At the open', cls: 'At the close' }

export interface ProposalEntry {
  action: string
  symbol: string
  side: string
  type: string
  qty: string | null
  notional: string | null
  limitPrice: string | null
  stopPrice: string | null
  trailPercent: string | null
  tif: string
  reduceOnly: boolean
  orderId: number | null
}

function str(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : typeof value === 'number' ? String(value) : null
}

export function proposalEntries(proposal: Pick<Proposal, 'orders'>): ProposalEntry[] {
  return proposal.orders.map((raw) => {
    const entry = raw as Record<string, unknown>
    return {
      action: str(entry.action) ?? 'submit',
      symbol: str(entry.symbol) ?? '',
      side: str(entry.side) ?? '',
      type: str(entry.type) ?? 'market',
      qty: str(entry.qty),
      notional: str(entry.notional),
      limitPrice: str(entry.limit_price),
      stopPrice: str(entry.stop_price),
      trailPercent: str(entry.trail_percent),
      tif: str(entry.tif) ?? 'day',
      reduceOnly: entry.reduce_only === true,
      orderId: typeof entry.order_id === 'number' ? entry.order_id : null,
    }
  })
}

/** "Buy 10 AAPL", "Sell $500.00 of SPY", "Cancel order #12 (AAPL)". Exact decimal strings, no arithmetic. */
export function entryHeadline(entry: ProposalEntry): string {
  if (entry.action === 'cancel') return `Cancel order #${entry.orderId ?? '?'}${entry.symbol ? ` (${entry.symbol})` : ''}`
  const side = entry.side === 'sell' ? 'Sell' : 'Buy'
  if (entry.qty !== null) return `${side} ${formatQty(entry.qty)} ${entry.symbol}`
  if (entry.notional !== null) return `${side} ${formatMoney(entry.notional)} of ${entry.symbol}`
  return `${side} ${entry.symbol}`
}

export function entryTerms(entry: ProposalEntry): string[] {
  if (entry.action === 'cancel') return []
  const terms = [`${ORDER_TYPES[entry.type] ?? entry.type} order`]
  if (entry.limitPrice !== null) terms.push(`limit ${formatPrice(entry.limitPrice, { exact: true })}`)
  if (entry.stopPrice !== null) terms.push(`stop ${formatPrice(entry.stopPrice, { exact: true })}`)
  if (entry.trailPercent !== null) terms.push(`trail ${formatPercent(entry.trailPercent)}`)
  terms.push(TIFS[entry.tif] ?? entry.tif)
  if (entry.reduceOnly) terms.push('reduces a position only')
  return terms
}

interface Outcome {
  index: number
  status: string
  orderId: number | null
  error: string
}

function outcomesOf(proposal: Proposal): Outcome[] {
  const entries = (proposal.result as { entries?: unknown }).entries
  if (!Array.isArray(entries)) return []
  return entries.map((raw, position) => {
    const entry = raw as Record<string, unknown>
    return { index: typeof entry.index === 'number' ? entry.index : position, status: str(entry.status) ?? '', orderId: typeof entry.order_id === 'number' ? entry.order_id : null, error: str(entry.error) ?? '' }
  })
}

function sourceLabel(proposal: Proposal): { text: string; to: string | null } {
  const thread = /^thread:(\d+)$/.exec(proposal.source_id)
  if (thread) return { text: 'Copilot conversation', to: `/ai/copilot/${thread[1]}` }
  const run = /^agent:(\d+):run:(\d+)$/.exec(proposal.source_id)
  if (run) return { text: `Agent run #${run[2]}`, to: `/ai/agents/${run[1]}/runs/${run[2]}` }
  return { text: proposal.source_type === 'agent' ? 'Trading agent' : 'Copilot', to: null }
}

export function ProposalCard({ proposal, showSource = false }: { proposal: Proposal; showSource?: boolean }) {
  const { approve, reject } = useProposalDecision()
  const toast = useToast()
  // Any account of the user, also a closed one or one outside the selected world.
  const accounts = useAccounts(true)
  const worlds = useWorlds()
  const entries = proposalEntries(proposal)
  const outcomes = outcomesOf(proposal)
  const status = STATUS[proposal.status] ?? { label: proposal.status, tone: 'neutral' as const }
  const account = accounts.data?.find((item) => item.id === proposal.account_id)
  const world = worlds.data?.find((item) => item.id === account?.world_id)
  const source = sourceLabel(proposal)
  const busy = approve.isPending || reject.isPending
  const submits = entries.filter((entry) => entry.action !== 'cancel').length
  const approveLabel = submits === 0 ? 'Approve' : submits === 1 ? 'Approve and submit order' : `Approve and submit ${submits} orders`

  // A decided proposal leaves the list of waiting ones, and this card with it, before callbacks of `mutate`
  // would run: the promise settles either way.
  const onApprove = async () => {
    try {
      const decided = await approve.mutateAsync(proposal.id)
      if (decided.status === 'executed') toast.success('Proposal approved', 'The orders were submitted to the simulator.')
      else toast.error('The proposal was approved, but not every order was accepted', undefined)
    } catch (error) {
      toast.error('The proposal could not be approved', error)
    }
  }
  const onReject = async () => {
    try {
      await reject.mutateAsync(proposal.id)
      toast.info('Proposal rejected', 'Nothing was traded.')
    } catch (error) {
      toast.error('The proposal could not be rejected', error)
    }
  }

  return (
    <article aria-label={`Trade proposal ${proposal.id}`} className="flex flex-col gap-3 rounded-md border border-line-strong bg-surface p-3 text-sm">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="font-semibold">Trade proposal #{proposal.id}</h4>
        <Badge tone={status.tone} icon={proposal.status !== 'pending'}>
          {status.label}
        </Badge>
      </header>
      <ul className="flex flex-col gap-2">
        {entries.map((entry, index) => {
          const outcome = outcomes.find((item) => item.index === index)
          return (
            // The entries of a proposal have no id; their order is fixed.
            // oxlint-disable-next-line react/no-array-index-key
            <li key={index} className="rounded-md bg-surface-2 px-3 py-2">
              <p className="font-medium">{entryHeadline(entry)}</p>
              {entryTerms(entry).length > 0 ? <p className="text-xs text-muted">{entryTerms(entry).join(' · ')}</p> : null}
              {outcome ? (
                <p className={outcome.status === 'failed' ? 'mt-1 text-xs text-danger' : 'mt-1 text-xs text-muted'}>
                  {outcome.status === 'failed' ? `Not accepted: ${outcome.error || 'the simulator rejected it'}` : outcome.status === 'cancelled' ? 'Order canceled' : `Submitted${outcome.orderId !== null ? ` as order #${outcome.orderId}` : ''}`}
                </p>
              ) : null}
            </li>
          )
        })}
      </ul>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        <dt className="text-muted">Account</dt>
        <dd>{account ? `${account.name}${world ? ` in ${world.name}` : ''}` : `Account ${proposal.account_id}`} (simulated money)</dd>
        {proposal.rationale ? (
          <>
            <dt className="text-muted">Model’s reason</dt>
            <dd className="break-words whitespace-pre-wrap">{proposal.rationale}</dd>
          </>
        ) : null}
        {showSource ? (
          <>
            <dt className="text-muted">From</dt>
            <dd>
              {source.to ? (
                <Link to={source.to} className="text-accent-text hover:underline">
                  {source.text}
                </Link>
              ) : (
                source.text
              )}
            </dd>
          </>
        ) : null}
        {proposal.status === 'pending' && proposal.expires_at ? (
          <>
            <dt className="text-muted">Expires</dt>
            <dd>
              <Time value={proposal.expires_at} format="relative" />
            </dd>
          </>
        ) : null}
        {proposal.decided_at ? (
          <>
            <dt className="text-muted">Decided</dt>
            <dd>
              <Time value={proposal.decided_at} />
            </dd>
          </>
        ) : null}
      </dl>
      {proposal.status === 'pending' ? (
        <>
          <p className="text-xs text-muted">Nothing has been traded. Approving submits the orders above to the simulator after the usual checks; prices may have moved since the proposal was written.</p>
          <div className="flex flex-wrap gap-2">
            <Button variant="primary" size="sm" onClick={() => void onApprove()} loading={approve.isPending} disabled={busy}>
              {approveLabel}
            </Button>
            <Button size="sm" onClick={() => void onReject()} loading={reject.isPending} disabled={busy}>
              Reject
            </Button>
          </div>
        </>
      ) : null}
      {proposal.status === 'executed' || proposal.status === 'failed' ? (
        <p className="text-xs">
          <Link to="/trade?tab=orders" className="text-accent-text hover:underline">
            View orders
          </Link>
        </p>
      ) : null}
      {approve.error ? <Callout tone="danger">{approve.error instanceof Error ? approve.error.message : 'The proposal could not be approved.'}</Callout> : null}
    </article>
  )
}
