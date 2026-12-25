/** One assistant turn: Markdown text, tool calls with their arguments and results, and trade proposals. */
import { Badge, Callout, Spinner } from '@/ui'
import { Markdown } from '@/ui/Markdown'

import type { Proposal } from './api'
import { ProposalCard } from './ProposalCard'
import { stopNotice, type ToolStatus, type TurnItem } from './stream'

const TOOL_TITLES: Record<string, string> = {
  search_symbols: 'Search symbols',
  screen_symbols: 'Screen symbols',
  get_quotes: 'Get quotes',
  get_price_history: 'Get price history',
  get_indicators: 'Compute indicators',
  get_news: 'Read headlines',
  get_fundamentals: 'Read fundamentals',
  list_accounts: 'List accounts',
  get_account: 'Read the account',
  get_orders: 'Read orders',
  get_trade_history: 'Read recent fills',
  get_performance: 'Read performance',
  get_dsl_reference: 'Read the strategy language reference',
  validate_strategy: 'Validate a strategy',
  run_backtest: 'Run a quick backtest',
  list_strategies: 'List strategies',
  get_strategy: 'Read a strategy',
  save_strategy: 'Save a strategy',
  preview_order: 'Preview an order',
  place_order: 'Request an order',
  close_position: 'Request closing a position',
  cancel_order: 'Request canceling an order',
  write_journal: 'Write a journal note',
  finish_run: 'Report the run',
}

export function toolTitle(name: string): string {
  return TOOL_TITLES[name] ?? name.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase())
}

const STATUS_BADGE: Record<ToolStatus, { label: string; tone: 'success' | 'danger' | 'neutral' }> = {
  running: { label: 'Running', tone: 'neutral' },
  ok: { label: 'Done', tone: 'success' },
  error: { label: 'Failed', tone: 'danger' },
  canceled: { label: 'Not finished', tone: 'neutral' },
}

function pretty(value: unknown): string {
  if (typeof value === 'string') {
    try {
      return JSON.stringify(JSON.parse(value), null, 2)
    } catch {
      return value
    }
  }
  return JSON.stringify(value ?? {}, null, 2)
}

/** Arguments on one line, without the ones the model left empty. */
export function argumentsLine(args: unknown): string {
  if (typeof args !== 'object' || args === null) return ''
  const line = Object.entries(args as Record<string, unknown>)
    .filter(([, value]) => value !== null && value !== undefined && value !== '')
    .map(([key, value]) => `${key}: ${typeof value === 'string' ? value : JSON.stringify(value)}`)
    .join(', ')
  return line.length > 140 ? `${line.slice(0, 140)}…` : line
}

export function ToolCallView({ item }: { item: Extract<TurnItem, { kind: 'tool' }> }) {
  const badge = STATUS_BADGE[item.status]
  const line = argumentsLine(item.arguments)
  return (
    <details className="group rounded-md border border-line bg-surface-2 text-sm" data-tool={item.name}>
      <summary className="flex cursor-pointer list-none flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2 [&::-webkit-details-marker]:hidden">
        <span className="text-xs text-muted" aria-hidden="true">
          <span className="group-open:hidden">▸</span>
          <span className="hidden group-open:inline">▾</span>
        </span>
        <span className="font-medium">{toolTitle(item.name)}</span>
        <code className="font-mono text-xs text-muted">{item.name}</code>
        {item.status === 'running' ? (
          <span className="ml-auto flex items-center gap-1.5 text-xs text-muted" role="status">
            <Spinner size={12} /> Running
          </span>
        ) : (
          <Badge tone={badge.tone} icon={item.status !== 'canceled'} className="ml-auto">
            {badge.label}
          </Badge>
        )}
        {line ? <span className="basis-full truncate font-mono text-xs text-muted">{line}</span> : null}
        {item.summary ? <span className={item.status === 'error' ? 'basis-full text-xs break-words text-danger' : 'basis-full text-xs break-words text-muted'}>{item.summary}</span> : null}
      </summary>
      <div className="flex flex-col gap-2 border-t border-line px-3 py-2">
        <div>
          <p className="mb-1 text-xs font-medium text-muted">Arguments</p>
          <pre className="max-h-48 overflow-auto rounded bg-surface-3 p-2 font-mono text-xs whitespace-pre-wrap">{pretty(item.arguments)}</pre>
        </div>
        {item.result !== undefined ? (
          <div>
            <p className="mb-1 text-xs font-medium text-muted">Result (platform data returned to the model)</p>
            <pre className="max-h-64 overflow-auto rounded bg-surface-3 p-2 font-mono text-xs whitespace-pre-wrap">{pretty(item.result)}</pre>
          </div>
        ) : null}
      </div>
    </details>
  )
}

export interface TurnViewProps {
  items: readonly TurnItem[]
  /** Proposals by id as the server has them now (their status changes after the turn). */
  proposals?: ReadonlyMap<number, Proposal>
  stopReason?: string | null
  error?: string | null
  /** Text is still arriving. */
  streaming?: boolean
}

export function TurnView({ items, proposals, stopReason = null, error = null, streaming = false }: TurnViewProps) {
  const notice = stopNotice(stopReason, items)
  return (
    <div className="flex min-w-0 flex-col gap-2">
      {items.map((item, index) => {
        if (item.kind === 'text') {
          // oxlint-disable-next-line react/no-array-index-key -- items are append-only within a turn
          return <Markdown key={index} className="min-w-0 text-sm break-words">{item.text}</Markdown>
        }
        if (item.kind === 'tool') return <ToolCallView key={item.callId || index} item={item} />
        const proposal = proposals?.get(item.proposalId) ?? item.proposal
        return proposal ? (
          <ProposalCard key={`proposal-${item.proposalId}`} proposal={proposal} />
        ) : (
          <p key={`proposal-${item.proposalId}`} className="text-xs text-muted">
            Trade proposal #{item.proposalId} was created in this turn.
          </p>
        )
      })}
      {streaming ? <span className="inline-block h-4 w-1.5 animate-pulse rounded-sm bg-accent motion-reduce:animate-none" aria-hidden="true" /> : null}
      {notice ? <p className="rounded-md border border-line bg-surface-2 px-3 py-1.5 text-xs text-muted">{notice}</p> : null}
      {error ? <Callout tone="danger">{error}</Callout> : null}
    </div>
  )
}
