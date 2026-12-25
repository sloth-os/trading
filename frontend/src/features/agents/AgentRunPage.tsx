/** One run of an agent: what it decided, the orders and proposals it produced, and the full transcript. */
import { useMemo } from 'react'
import { Link, useParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { isApiError } from '@/lib/api'
import { formatPercent, formatPrice, formatQty } from '@/lib/format'
import { Badge, Button, Callout, Card, EmptyState, ErrorState, KeyValueList, PageHeader, RefreshFailed, SkeletonText, Spinner, Time } from '@/ui'

import { AiPage } from '../copilot/AiNav'
import { useProposals, type ChatMessage } from '../copilot/api'
import { ProposalCard } from '../copilot/ProposalCard'
import { historyEntries } from '../copilot/stream'
import { TurnView } from '../copilot/TurnView'
import { answeredByDemo } from '../providers/usage'
import { useAccounts } from '../simulator/api'
import { WorldName } from '../simulator/WorldName'
import { useOrderDetail } from '../trade/api'
import { OrderStatusBadge } from '../trade/OrdersTable'
import { useAgent, useAgentRun, type AgentRunDetail, type RunStatus } from './api'
import { RunStatusBadge, TRIGGERS } from './Status'
import { TrainingBadge, trainingText } from './training'

interface Decision {
  summary: string
  marketView: string
  actions: string[]
  confidence: number | null
  reported: boolean
  proposalIds: number[]
  riskBlocks: { tool: string; limit: string; message: string }[]
  stoppedBy: string
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

export function parseDecision(raw: unknown): Decision {
  const data = (typeof raw === 'object' && raw !== null ? raw : {}) as Record<string, unknown>
  return {
    summary: text(data.summary),
    marketView: text(data.market_view),
    actions: Array.isArray(data.actions) ? data.actions.filter((item): item is string => typeof item === 'string') : [],
    confidence: typeof data.confidence === 'number' ? data.confidence : null,
    reported: data.reported === true,
    proposalIds: Array.isArray(data.proposal_ids) ? data.proposal_ids.filter((item): item is number => typeof item === 'number') : [],
    riskBlocks: Array.isArray(data.risk_blocks) ? data.risk_blocks.map((item) => item as Record<string, unknown>).map((item) => ({ tool: text(item.tool), limit: text(item.limit), message: text(item.message) })) : [],
    stoppedBy: text(data.stopped_by),
  }
}

/** `finish_run`, or one of the server's reasons to end a turn (`LoopStop`). */
const STOPPED_BY: Record<string, string> = {
  finish_run: 'The agent reported and finished',
  end: 'The model ended without a report',
  refusal: 'The model declined',
  max_tokens: 'An answer was cut off at the model’s length limit',
  step_limit: 'The step budget was used up',
  budget: 'The token budget was used up',
  deadline: 'The time limit was reached',
  cancelled: 'The run was canceled',
  suspended: 'The run waited for an answer that nobody could give',
  error: 'The request to the model provider failed',
}

/** How the stored message of a run that did not end well is shown. That of a canceled run says it all itself. */
const PROBLEM: Partial<Record<RunStatus, { tone: 'danger' | 'warning' | 'info'; title?: string }>> = {
  refused: { tone: 'warning', title: 'The model declined' },
  skipped: { tone: 'warning', title: 'The run was skipped' },
  canceled: { tone: 'info' },
}

/** The transcript rows in the copilot's message shape, so the same view renders both. */
export function transcriptMessages(transcript: readonly Record<string, unknown>[]): { system: string; brief: string; messages: ChatMessage[] } {
  const partsText = (row: Record<string, unknown>) =>
    (Array.isArray(row.parts) ? row.parts : [])
      .map((part) => text((part as Record<string, unknown>).text))
      .filter(Boolean)
      .join('\n\n')
  let system = ''
  let brief = ''
  const messages: ChatMessage[] = []
  transcript.forEach((row, index) => {
    const role = text(row.role)
    if (role === 'system') system = partsText(row)
    else if (role === 'user' && brief === '' && messages.length === 0) brief = partsText(row)
    else if (role === 'user' || role === 'assistant' || role === 'tool') messages.push({ id: index + 1, seq: index + 1, role, text: partsText(row), parts: (Array.isArray(row.parts) ? row.parts : []) as ChatMessage['parts'], stop_reason: '', usage: {}, error: '', created_at: '' })
  })
  return { system, brief, messages }
}

function OrderRow({ accountId, orderId }: { accountId: number; orderId: number }) {
  const order = useOrderDetail(accountId, orderId)
  if (order.isPending) return <li className="text-sm text-muted">Order #{orderId}…</li>
  if (!order.data) return <li className="text-sm text-muted">Order #{orderId} (details are not available)</li>
  const data = order.data
  return (
    <li className="flex flex-wrap items-baseline gap-x-3 gap-y-1 rounded-md border border-line px-3 py-2 text-sm">
      <span className="font-medium">
        {data.side === 'sell' ? 'Sell' : 'Buy'} {data.qty !== null ? formatQty(data.qty) : ''} {data.symbol}
      </span>
      <span className="text-muted">
        {data.type.replace(/_/g, ' ')}
        {data.limit_price ? `, limit ${formatPrice(data.limit_price, { exact: true })}` : ''}
        {data.stop_price ? `, stop ${formatPrice(data.stop_price, { exact: true })}` : ''}
      </span>
      <OrderStatusBadge status={data.status} />
      <span className="text-xs text-muted">Order #{data.id}</span>
    </li>
  )
}

function Transcript({ run }: { run: AgentRunDetail }) {
  const { system, brief, messages } = useMemo(() => transcriptMessages(run.transcript as Record<string, unknown>[]), [run.transcript])
  const entries = useMemo(() => historyEntries(messages), [messages])
  if (run.transcript.length === 0) return <p className="text-sm text-muted">{run.status === 'running' ? 'The transcript is stored when the run ends.' : 'This run has no transcript (it was skipped or failed before the model was asked).'}</p>
  return (
    <div className="flex flex-col gap-3">
      {system ? (
        <details className="rounded-md border border-line px-3 py-2">
          <summary className="cursor-pointer text-sm font-medium">System prompt (platform rules, your instructions, the risk limits in words)</summary>
          <pre className="mt-2 max-h-80 overflow-auto font-mono text-xs break-words whitespace-pre-wrap">{system}</pre>
        </details>
      ) : null}
      {brief ? (
        <details className="rounded-md border border-line px-3 py-2">
          <summary className="cursor-pointer text-sm font-medium">Situation the agent was given (account, universe prices, last run, journal)</summary>
          <pre className="mt-2 max-h-80 overflow-auto font-mono text-xs break-words whitespace-pre-wrap">{brief}</pre>
        </details>
      ) : null}
      {entries.map((entry) =>
        entry.role === 'assistant' ? (
          <TurnView key={`assistant-${entry.id}`} items={entry.items.filter((item) => item.kind !== 'proposal')} />
        ) : (
          <p key={`user-${entry.id}`} className="rounded-md bg-surface-2 px-3 py-2 text-sm break-words whitespace-pre-wrap">
            <span className="text-xs text-muted">Platform: </span>
            {entry.text}
          </p>
        ),
      )}
      <p className="text-xs text-muted">Tool results are stored cut to 4 KB.</p>
    </div>
  )
}

export function AgentRunPage() {
  const params = useParams()
  const agentNumber = Number(params.agentId)
  const runNumber = Number(params.runId)
  const agentId = Number.isInteger(agentNumber) && agentNumber > 0 ? agentNumber : null
  const runId = Number.isInteger(runNumber) && runNumber > 0 ? runNumber : null
  const agent = useAgent(agentId)
  const run = useAgentRun(agentId, runId)
  const accounts = useAccounts(true)
  const reference = `agent:${agentId}:run:${runId}`
  const proposals = useProposals({ status: 'all', source: reference, limit: 100 }, run.data !== undefined)
  useProvidePageContext({ page: 'Agent run', accountId: run.data?.account_id })

  if (agentId === null || runId === null || (isApiError(run.error) && run.error.status === 404)) {
    return (
      <AiPage>
        <EmptyState title="This run does not exist" action={<Button asChild><Link to="/ai/agents">Back to the agents</Link></Button>} />
      </AiPage>
    )
  }
  if (run.isPending) {
    return (
      <AiPage>
        <Card>
          <SkeletonText lines={6} />
        </Card>
      </AiPage>
    )
  }
  if (!run.data) {
    return (
      <AiPage>
        <ErrorState error={run.error} onRetry={() => void run.refetch()} />
      </AiPage>
    )
  }

  const data = run.data
  const decision = parseDecision(data.decision)
  const usage = data.usage as Record<string, unknown>
  const account = (accounts.data ?? []).find((item) => item.id === data.account_id)
  const replay = account?.world_kind === 'replay'
  // Those of the run that was open before are shown until these arrive.
  const runProposals = proposals.data?.items.filter((proposal) => proposal.source_id === reference) ?? []
  const acted = data.order_ids.length > 0 || decision.proposalIds.length > 0
  const tokens = (value: unknown) => (typeof value === 'number' ? value.toLocaleString('en-US') : '0')
  const demo = answeredByDemo(usage)
  const problem = PROBLEM[data.status] ?? { tone: 'danger' as const, title: 'The run failed' }

  return (
    <AiPage>
      <PageHeader
        eyebrow={
          <Link to={`/ai/agents/${data.agent_id}`} className="text-accent-text hover:underline">
            {agent.data?.name ?? 'Agent'}
          </Link>
        }
        name={`Run ${data.id}${agent.data ? ` of ${agent.data.name}` : ''}`}
        title={
          <span className="flex flex-wrap items-center gap-2">
            Run #{data.id} <RunStatusBadge status={data.status} />
          </span>
        }
        description={`${TRIGGERS[data.trigger] ?? data.trigger}. Everything below was produced by a model with the platform’s tools.`}
      />
      <RefreshFailed queries={[run]} />
      {data.status === 'running' ? (
        <Callout tone="info">
          <span className="flex items-center gap-2" role="status">
            <Spinner size={14} /> The agent is working{data.steps > 0 ? ` (step ${data.steps})` : ''}. This page updates by itself.
          </span>
        </Callout>
      ) : null}
      {data.error ? (
        <Callout tone={problem.tone} title={problem.title}>
          {data.error}
        </Callout>
      ) : null}
      <div className="grid gap-4 page-lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Card
          title={
            <span className="flex flex-wrap items-center gap-2">
              Decision <Badge tone="info">AI-generated</Badge>
              {demo ? <Badge tone="warning">Demo output</Badge> : null}
            </span>
          }
        >
          {data.summary || decision.marketView || decision.actions.length > 0 ? (
            <div className="flex flex-col gap-3 text-sm">
              {data.summary ? <p className="break-words whitespace-pre-wrap">{data.summary}</p> : null}
              {decision.marketView ? (
                <div>
                  <h4 className="font-semibold">Market view</h4>
                  <p className="break-words whitespace-pre-wrap">{decision.marketView}</p>
                </div>
              ) : null}
              <div>
                <h4 className="font-semibold">Actions</h4>
                {decision.actions.length > 0 ? (
                  <ul className="list-disc space-y-1 pl-5">
                    {decision.actions.map((action) => (
                      <li key={action} className="break-words">
                        {action}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-muted">
                    {acted ? 'The agent listed none. What it placed or proposed is shown under “Orders and proposals”.' : decision.reported ? 'The agent did nothing, which is a valid decision.' : 'The agent listed none. The transcript shows what it did.'}
                  </p>
                )}
              </div>
              {decision.riskBlocks.length > 0 ? (
                <div>
                  <h4 className="font-semibold">Blocked by risk limits</h4>
                  <ul className="list-disc space-y-1 pl-5">
                    {decision.riskBlocks.map((block) => (
                      <li key={`${block.tool}-${block.limit}-${block.message}`} className="break-words">
                        {block.message || block.limit} <span className="text-muted">({block.tool})</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          ) : (
            <p className="text-sm text-muted">{data.status === 'running' ? 'The decision is recorded when the run ends.' : 'This run recorded no decision.'}</p>
          )}
        </Card>
        <Card title="Run">
          <KeyValueList
            items={[
              { label: 'Started', value: <Time value={data.started_at} seconds /> },
              { label: 'Finished', value: data.finished_at ? <Time value={data.finished_at} seconds /> : 'Not yet' },
              ...(account ? [{ label: 'World', value: <WorldName worldId={account.world_id} /> }] : []),
              { label: replay ? 'Simulated time' : 'Market time', value: <Time value={data.world_ts} world={replay} /> },
              ...(text(usage.model) ? [{ label: 'Model', value: demo ? 'Demo model (not an LLM)' : text(usage.model) }] : []),
              ...(data.training ? [{ label: 'Training date', value: <TrainingBadge training={data.training} />, hint: trainingText(data.training) }] : []),
              { label: 'Steps', value: data.steps },
              // A run that is working has none yet, and the message above names it for one that never got to the model.
              ...(decision.stoppedBy ? [{ label: 'Ended because', value: STOPPED_BY[decision.stoppedBy] ?? decision.stoppedBy.replace(/_/g, ' ') }] : []),
              { label: 'Stated confidence', value: decision.confidence === null ? 'Not stated' : formatPercent(decision.confidence, { decimals: 0 }) },
              { label: 'Tokens', value: `${tokens(usage.input_tokens)} in, ${tokens(usage.output_tokens)} out${usage.estimated === true ? ' (estimated)' : ''}` },
            ]}
          />
        </Card>
      </div>
      <Card title="Orders and proposals" description="What this run put into the account, or asked you to approve.">
        {data.order_ids.length === 0 && runProposals.length === 0 && proposals.data && !proposals.isPlaceholderData ? (
          <p className="text-sm text-muted">{data.status === 'running' ? 'This run has placed no order and made no proposal so far.' : 'This run placed no order and made no proposal.'}</p>
        ) : (
          <div className="flex flex-col gap-3">
            {data.order_ids.length > 0 ? (
              <ul aria-label="Orders placed by this run" className="flex flex-col gap-2">
                {data.order_ids.map((orderId) => (
                  <OrderRow key={orderId} accountId={data.account_id} orderId={orderId} />
                ))}
              </ul>
            ) : null}
            {runProposals.length > 0 ? (
              <ul aria-label="Proposals of this run" className="grid gap-3 page-lg:grid-cols-2">
                {runProposals.map((proposal) => (
                  <li key={proposal.id}>
                    <ProposalCard proposal={proposal} />
                  </li>
                ))}
              </ul>
            ) : null}
            {proposals.data && !proposals.isPlaceholderData ? null : proposals.error ? <ErrorState compact error={proposals.error} title="The proposals of this run could not be loaded" onRetry={() => void proposals.refetch()} /> : <SkeletonText lines={2} />}
          </div>
        )}
      </Card>
      <Card title="Transcript" description="The conversation between the platform and the model in this run, with every tool call and its result.">
        <Transcript run={data} />
      </Card>
    </AiPage>
  )
}
