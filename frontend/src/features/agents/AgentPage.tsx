/** One agent: status and lifecycle controls, its configuration, runs and journal. */
import { Link, useNavigate, useParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { isApiError } from '@/lib/api'
import { counted, formatPercent } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, DataTable, EmptyState, ErrorState, KeyValueList, PageHeader, Pagination, PauseIcon, PlayIcon, RefreshFailed, SkeletonText, Tabs, Time, TrashIcon, useConfirm, useCursorPagination, useToast, type Column } from '@/ui'

import { AiPage } from '../copilot/AiNav'
import { useProposals } from '../copilot/api'
import { useSteady } from '../copilot/steady'
import { usePageWithRows } from '../copilot/usePageWithRows'
import { answeringProvider } from '../providers/answering'
import { AnswerNotice } from '../providers/AnswerNotice'
import { answerInWords } from '../providers/ProviderPicker'
import { useProviders } from '../providers/api'
import { useAccounts } from '../simulator/api'
import { WorldName } from '../simulator/WorldName'
import { StandstillNotice } from '../trade/StandstillNotice'
import { useAgent, useAgentMemories, useAgentMutations, useAgentRuns, type Agent, type AgentMemory, type AgentRun } from './api'
import { describeSchedule, ORDER_TYPES, startConfirmation } from './form'
import { AgentStatusBadge, AUTONOMY, RunStatusBadge, TRIGGERS } from './Status'
import { TrainingBadge, trainingText } from './training'
import { TrialsTable } from './trials/Trials'

const pct = (value: number | undefined) => (typeof value === 'number' ? formatPercent(value, { decimals: 1 }) : 'Default')

function RunsTab({ agent, replay }: { agent: Agent; replay: boolean }) {
  const navigate = useNavigate()
  const pager = useCursorPagination(20)
  const runs = useAgentRuns(agent.id, { cursor: pager.cursor, limit: pager.limit })
  const columns: Column<AgentRun>[] = [
    {
      id: 'started',
      header: 'Started',
      nowrap: true,
      times: true,
      cell: (row) => (
        <Link to={`/ai/agents/${agent.id}/runs/${row.id}`} className="font-medium text-accent-text hover:underline">
          <Time value={row.started_at} />
        </Link>
      ),
    },
    { id: 'status', header: 'Status', cell: (row) => <RunStatusBadge status={row.status} /> },
    { id: 'trigger', header: 'Trigger', hideBelow: 'md', cell: (row) => TRIGGERS[row.trigger] ?? row.trigger },
    { id: 'world', header: replay ? 'Simulated time' : 'Market time', hideBelow: 'lg', nowrap: true, times: true, cell: (row) => <Time value={row.world_ts} world={replay} /> },
    { id: 'summary', header: 'Summary', cell: (row) => <p className="line-clamp-2 max-w-xl text-sm break-words">{row.summary || row.error || <span className="text-muted">No summary</span>}</p> },
    { id: 'steps', header: 'Steps', align: 'right', hideBelow: 'md', cell: (row) => row.steps },
    { id: 'orders', header: 'Orders', align: 'right', cell: (row) => row.order_ids.length },
  ]
  return (
    <DataTable
      caption="Runs of the agent"
      columns={columns}
      rows={runs.data?.items}
      rowKey={(row) => row.id}
      loading={runs.isPending}
      refreshing={runs.isFetching && !runs.isPending}
      error={runs.error}
      onRetry={() => void runs.refetch()}
      empty={<EmptyState compact title="No runs yet" description="Use “Run now” to see what the agent does with its instructions." />}
      onRowClick={(row) => void navigate(`/ai/agents/${agent.id}/runs/${row.id}`)}
      rowLabel={(row) => `Open run ${row.id}`}
      pagination={pager.bind(runs.data, runs.isFetching)}
    />
  )
}

function JournalTab({ agent, replay }: { agent: Agent; replay: boolean }) {
  const pager = useCursorPagination(20)
  const memories = useAgentMemories(agent.id, { cursor: pager.cursor, limit: pager.limit })
  usePageWithRows(pager, memories)
  const { deleteMemory } = useAgentMutations()
  const confirm = useConfirm()
  const toast = useToast()
  const onDelete = async (memory: AgentMemory) => {
    const ok = await confirm({ title: 'Delete this journal note?', description: 'The agent will no longer read it in later runs.', confirmLabel: 'Delete note', tone: 'danger' })
    if (!ok) return
    announce(deleteMemory.mutateAsync({ id: agent.id, memoryId: memory.id }), { onSuccess: () => toast.success('Note deleted'), onError: (error) => toast.error('Could not delete the note', error) })
  }
  if (memories.isPending) return <SkeletonText lines={4} className="p-4" />
  if (!memories.data) return <ErrorState error={memories.error} onRetry={() => void memories.refetch()} compact />
  const items = memories.data.items
  if (items.length === 0) return <EmptyState compact title="The journal is empty" description="Notes the agent writes for its future runs appear here. It reads the most recent ten at the start of every run." />
  return (
    <div className="flex flex-col gap-3 p-4">
      <p className="text-xs text-muted">Written by the model for its own later runs. You can delete a note you do not want it to rely on.</p>
      <ul aria-label="Journal notes" className="flex flex-col gap-2">
        {items.map((memory) => (
          <li key={memory.id} className="flex items-start gap-3 rounded-md border border-line p-3">
            <div className="min-w-0 flex-1">
              <p className="text-xs text-muted">
                <Time value={memory.world_ts} world={replay} /> · {memory.kind}
              </p>
              <p className="mt-1 text-sm break-words whitespace-pre-wrap">{memory.content}</p>
            </div>
            <Button size="sm" variant="danger-ghost" aria-label="Delete this note" onClick={() => void onDelete(memory)}>
              <TrashIcon size={14} />
            </Button>
          </li>
        ))}
      </ul>
      <Pagination {...pager.bind(memories.data, memories.isFetching)} />
    </div>
  )
}

/** Keyed by agent: the pages of its runs and journal belong to one agent. */
export function AgentPage() {
  const params = useParams()
  return <AgentView key={params.agentId} id={Number(params.agentId)} />
}

function AgentView({ id }: { id: number }) {
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const agentId = Number.isInteger(id) && id > 0 ? id : null
  const agent = useAgent(agentId)
  const accounts = useAccounts(true)
  const providers = useProviders()
  const pending = useProposals({ status: 'pending', limit: 100 }, agentId !== null)
  const { lifecycle, runNow, remove } = useAgentMutations()
  // Start and Pause stand in the same place: the second click of a double click must not undo the first.
  const steady = useSteady(agent.data?.status, true)
  useProvidePageContext({ page: 'Trading agent', accountId: agent.data?.account_id })

  if (agentId === null || (isApiError(agent.error) && agent.error.status === 404)) {
    return (
      <AiPage>
        <EmptyState title="This agent does not exist" description="It may have been deleted." action={<Button asChild><Link to="/ai/agents">Back to the agents</Link></Button>} />
      </AiPage>
    )
  }
  if (agent.isPending) {
    return (
      <AiPage>
        <Card>
          <SkeletonText lines={6} />
        </Card>
      </AiPage>
    )
  }
  if (!agent.data) {
    return (
      <AiPage>
        <ErrorState error={agent.error} onRetry={() => void agent.refetch()} />
      </AiPage>
    )
  }

  const data = agent.data
  const account = (accounts.data ?? []).find((item) => item.id === data.account_id)
  const replay = account?.world_kind === 'replay'
  const { config } = data
  const risk: Partial<NonNullable<typeof config.risk>> = config.risk ?? {}
  const waiting = (pending.data?.items ?? []).filter((proposal) => proposal.source_id.startsWith(`agent:${data.id}:`)).length
  /** Who gets the instructions. Null as long as that is not known. */
  const answer = providers.data ? answeringProvider(providers.data, { providerId: data.provider_id, model: data.model }) : null
  const provider = answer?.provider
  const execute = config.autonomy === 'execute'

  const act = (action: 'start' | 'pause' | 'stop', done: string) =>
    announce(lifecycle.mutateAsync({ id: data.id, action }), { onSuccess: () => toast.success(done), onError: (error) => toast.error(`Could not ${action} the agent`, error) })
  const onStart = async () => {
    if (!steady) return
    const question = startConfirmation(data)
    if (question && !(await confirm(question))) return
    act('start', `${data.name} started`)
  }
  const onStop = async () => {
    const ok = await confirm({ title: `Stop “${data.name}”?`, description: 'The agent runs no more, and its account is free for another automation. A run in flight is canceled, and so are the agent’s open orders, protective stops included. Positions stay.', confirmLabel: 'Stop agent', tone: 'danger' })
    if (ok) act('stop', `${data.name} stopped`)
  }
  const onDelete = async () => {
    const ok = await confirm({ title: `Delete “${data.name}”?`, description: 'The agent, its runs, transcripts and journal are deleted. Its open orders are canceled, protective stops included. Positions stay, and so do its orders in the account’s history.', confirmLabel: 'Delete agent', tone: 'danger' })
    if (!ok) return
    announce(remove.mutateAsync(data.id, { onSuccess: () => void navigate('/ai/agents') }), { onSuccess: () => toast.success('Agent deleted'), onError: (error) => toast.error('Could not delete the agent', error) })
  }
  const onRunNow = (providerId: number) => announce(runNow.mutateAsync({ id: data.id, providerId }, { onSuccess: (run) => void navigate(`/ai/agents/${data.id}/runs/${run.id}`) }), { onError: (error) => toast.error('The agent could not run', error) })

  return (
    <AiPage>
      <PageHeader
        eyebrow={<Link to="/ai/agents" className="text-accent-text hover:underline">Trading agents</Link>}
        name={`${data.name} · Trading agent`}
        title={
          <span className="flex flex-wrap items-center gap-2">
            {data.name} <AgentStatusBadge status={data.status} />
            <Badge tone={execute ? 'warning' : 'neutral'}>Autonomy: {AUTONOMY[config.autonomy ?? 'propose']?.label.toLowerCase()}</Badge>
          </span>
        }
        description={`Trades ${account ? `“${account.name}”` : `account ${data.account_id}`} with simulated money. ${describeSchedule(config, replay)}.`}
        actions={
          <>
            {data.status === 'active' ? (
              <Button leftIcon={<PauseIcon size={14} />} onClick={() => steady && act('pause', `${data.name} paused`)} loading={lifecycle.isPending} aria-disabled={!steady || undefined}>
                Pause
              </Button>
            ) : (
              <Button variant="primary" leftIcon={<PlayIcon size={14} />} onClick={() => void onStart()} loading={lifecycle.isPending} aria-disabled={!steady || undefined}>
                Start
              </Button>
            )}
            <Button onClick={() => provider && onRunNow(provider.id)} loading={runNow.isPending} disabled={!provider}>
              Run now
            </Button>
            <Button asChild>
              <Link to={`/ai/agents/${data.id}/trials/new`}>Repeat and compare</Link>
            </Button>
            {data.status !== 'stopped' ? <Button onClick={() => void onStop()}>Stop</Button> : null}
            <Button asChild>
              <Link to={`/ai/agents/${data.id}/edit`}>Edit</Link>
            </Button>
            <Button variant="danger-ghost" onClick={() => void onDelete()}>
              Delete
            </Button>
          </>
        }
      />
      <RefreshFailed queries={[agent, accounts, providers]} />
      <AnswerNotice
        providers={providers}
        answer={answer}
        choose={(label) => (
          <Link to={`/ai/agents/${data.id}/edit`} className="text-accent-text hover:underline">
            {label}
          </Link>
        )}
      />
      <StandstillNotice standstill={account?.standstill} competitionId={account?.competition_id} worldKind={account?.world_kind} />
      {data.error ? (
        <Callout tone={data.status === 'error' ? 'danger' : 'warning'} title={data.status === 'error' ? 'The agent paused itself' : 'Last problem'}>
          {data.error}
          {data.consecutive_failures > 0 ? ` (${data.consecutive_failures} failed runs in a row; three pause the agent.)` : ''}
        </Callout>
      ) : null}
      {waiting > 0 ? (
        <Callout tone="warning" title={`${waiting} trade ${waiting === 1 ? 'proposal waits' : 'proposals wait'} for your decision`}>
          <Link to="/ai/proposals" className="text-accent-text hover:underline">
            Review the proposals
          </Link>
        </Callout>
      ) : null}
      {replay ? (
        <Callout tone="info" title="This agent runs in a replay world">
          {data.training ? `${trainingText(data.training)} ` : ''}This is one run: the same agent can end quite differently the next time. <Link to={`/ai/agents/${data.id}/trials/new`} className="text-accent-text hover:underline">Repeat it</Link> to see by how much, and compare it with holding the benchmark.
        </Callout>
      ) : null}
      <div className="grid gap-4 page-lg:grid-cols-2">
        <Card title="Status">
          <KeyValueList
            items={[
              { label: 'Next run', value: data.status === 'active' && data.next_run_at ? <Time value={data.next_run_at} /> : replay && data.status === 'active' ? 'When the replay advances' : 'Not scheduled' },
              { label: 'Last run', value: data.last_run_at ? <Time value={data.last_run_at} format="relative" /> : 'Never' },
              { label: 'Account', value: account ? <Link to={`/simulator/accounts/${account.id}`} className="text-accent-text hover:underline">{account.name}</Link> : `Account ${data.account_id}` },
              ...(account ? [{ label: 'World', value: <WorldName worldId={account.world_id} /> }] : []),
              { label: 'Model', value: answer ? answerInWords(answer, data.model) : providers.isError ? 'Not known' : 'Loading…' },
              ...(data.training ? [{ label: 'Training date', value: <TrainingBadge training={data.training} /> }] : []),
              { label: 'Universe', value: config.universe?.mode === 'any' ? 'Any symbol of its world' : (config.universe?.symbols ?? []).join(', ') || 'Empty' },
              { label: 'Budgets per run', value: `${counted(config.budgets?.max_steps ?? 12, 'step')}, ${(config.budgets?.max_tokens_per_run ?? 200000).toLocaleString('en-US')} tokens, ${counted(config.budgets?.max_seconds ?? 180, 'second')}` },
            ]}
          />
        </Card>
        <Card title="Risk limits" description="Enforced by the server before every order of this agent.">
          <KeyValueList
            items={[
              { label: 'Largest single order', value: `${pct(risk.max_order_pct)} of equity` },
              { label: 'Largest position', value: `${pct(risk.max_position_pct)} of equity` },
              { label: 'Gross leverage', value: `${risk.max_gross_leverage ?? 1}× equity` },
              { label: 'Orders', value: `${risk.max_orders_per_run ?? 5} per run, ${risk.max_orders_per_day ?? 20} per day` },
              { label: 'Daily loss limit', value: pct(risk.daily_loss_limit_pct) },
              { label: 'Drawdown stop', value: `${pct(risk.max_drawdown_pct)} from the peak` },
              { label: 'Short selling', value: risk.allow_short ? 'Allowed' : 'Not allowed' },
              { label: 'Order types', value: ORDER_TYPES.filter((type) => (risk.allowed_order_types ?? ORDER_TYPES.map((item) => item.value)).includes(type.value)).map((type) => type.label).join(', ') },
            ]}
          />
        </Card>
      </div>
      <Card flush>
        <Tabs
          aria-label="Agent details"
          className="[&>[role=tablist]]:px-4"
          tabs={[
            { value: 'runs', label: 'Runs', content: <RunsTab agent={data} replay={replay} /> },
            { value: 'trials', label: 'Trials', content: <TrialsTable agentId={data.id} /> },
            { value: 'journal', label: 'Journal', content: <JournalTab agent={data} replay={replay} /> },
            {
              value: 'instructions',
              label: 'Instructions',
              content: <div className="p-4">{data.instructions ? <p className="max-w-3xl text-sm break-words whitespace-pre-wrap">{data.instructions}</p> : <p className="text-sm text-muted">No instructions: the agent follows the platform’s default brief only.</p>}</div>,
            },
          ]}
        />
      </Card>
    </AiPage>
  )
}
