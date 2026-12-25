/** The user's trading agents. */
import { useMemo } from 'react'
import { Link, useNavigate } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { announce } from '@/lib/mutations'
import { Badge, Button, Card, DataTable, EmptyState, PageHeader, PlusIcon, Time, useConfirm, useToast, type Column } from '@/ui'

import { AiPage } from '../copilot/AiNav'
import { answeringProvider } from '../providers/answering'
import { answerInWords, missedChoice } from '../providers/ProviderPicker'
import { useProviders } from '../providers/api'
import { useAccounts } from '../simulator/api'
import { useAgentMutations, useAgents, type Agent } from './api'
import { describeSchedule, startConfirmation } from './form'
import { AgentStatusBadge, AUTONOMY } from './Status'

export function AgentsPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const agents = useAgents()
  const accounts = useAccounts(true)
  const { data: providers } = useProviders()
  const { lifecycle, runNow } = useAgentMutations()
  const accountOf = useMemo(() => new Map((accounts.data ?? []).map((account) => [account.id, account])), [accounts.data])
  useProvidePageContext({ page: 'Trading agents' })

  const act = (row: Agent, action: 'start' | 'pause') =>
    announce(lifecycle.mutateAsync({ id: row.id, action }), { onSuccess: () => toast.success(action === 'start' ? `${row.name} started` : `${row.name} paused`), onError: (error) => toast.error(`Could not ${action} the agent`, error) })

  const start = async (row: Agent) => {
    const question = startConfirmation(row)
    if (question && !(await confirm(question))) return
    act(row, 'start')
  }

  /** Who gets the instructions of an agent. Null as long as that is not known. */
  const answerFor = (row: Agent) => (providers ? answeringProvider(providers, { providerId: row.provider_id, model: row.model }) : null)
  const run = (row: Agent, providerId: number) =>
    announce(runNow.mutateAsync({ id: row.id, providerId }, { onSuccess: (started) => void navigate(`/ai/agents/${row.id}/runs/${started.id}`) }), { onError: (error) => toast.error('The agent could not run', error) })

  const columns: Column<Agent>[] = [
    {
      id: 'name',
      header: 'Agent',
      cell: (row) => {
        const answer = answerFor(row)
        const missed = answer && missedChoice(answer)
        return (
          <div className="min-w-0">
            <Link to={`/ai/agents/${row.id}`} className="font-medium text-accent-text hover:underline">
              {row.name}
            </Link>
            {answer ? <p className={missed ? 'max-w-md text-xs text-warning' : 'max-w-md text-xs text-muted'}>{missed ?? answerInWords(answer, row.model)}</p> : null}
            {row.error ? <p className="line-clamp-1 max-w-md text-xs text-danger">{row.error}</p> : null}
          </div>
        )
      },
    },
    { id: 'status', header: 'Status', cell: (row) => <AgentStatusBadge status={row.status} /> },
    { id: 'autonomy', header: 'Autonomy', cell: (row) => <Badge tone={row.config.autonomy === 'execute' ? 'warning' : 'neutral'}>{AUTONOMY[row.config.autonomy ?? 'propose']?.label ?? row.config.autonomy}</Badge> },
    { id: 'account', header: 'Account', hideBelow: 'md', cell: (row) => accountOf.get(row.account_id)?.name ?? `Account ${row.account_id}` },
    { id: 'schedule', header: 'Schedule', hideBelow: 'lg', cell: (row) => describeSchedule(row.config, accountOf.get(row.account_id)?.world_kind === 'replay') },
    { id: 'next', header: 'Next run', hideBelow: 'lg', nowrap: true, cell: (row) => (row.status === 'active' && row.next_run_at ? <Time value={row.next_run_at} format="relative" /> : <span className="text-muted">Not scheduled</span>) },
    { id: 'last', header: 'Last run', hideBelow: 'md', nowrap: true, cell: (row) => (row.last_run_at ? <Time value={row.last_run_at} format="relative" /> : <span className="text-muted">Never</span>) },
  ]

  return (
    <AiPage>
      <PageHeader
        title="Trading agents"
        description="An agent runs a model on a schedule against one paper account: it reads the market and the account with the platform’s tools, decides, and either proposes trades or places them inside hard risk limits. Every run keeps its transcript."
        actions={
          <>
            <Button asChild>
              <Link to="/ai/agents/trials">Trials</Link>
            </Button>
            <Button variant="primary" leftIcon={<PlusIcon size={14} />} asChild>
              <Link to="/ai/agents/new">New agent</Link>
            </Button>
          </>
        }
      />
      <Card flush>
        <DataTable
          caption="Trading agents"
          columns={columns}
          rows={agents.data?.items}
          rowKey={(row) => row.id}
          loading={agents.isPending}
          refreshing={agents.isFetching && !agents.isPending}
          error={agents.error}
          onRetry={() => void agents.refetch()}
          empty={
            <EmptyState
              title="No agents yet"
              description="Write instructions, choose a universe and a schedule, and keep the autonomy on “propose” until you trust what it does."
              action={
                <Button variant="primary" asChild>
                  <Link to="/ai/agents/new">New agent</Link>
                </Button>
              }
            />
          }
          rowLabel={(row) => row.name}
          rowActions={(row) => {
            const provider = answerFor(row)?.provider
            return [
              { label: 'Open', onSelect: () => void navigate(`/ai/agents/${row.id}`) },
              row.status === 'active' ? { label: 'Pause', onSelect: () => act(row, 'pause') } : { label: 'Start', onSelect: () => void start(row) },
              { label: 'Run now', disabled: !provider, onSelect: () => provider && run(row, provider.id) },
              { label: 'Edit', onSelect: () => void navigate(`/ai/agents/${row.id}/edit`) },
            ]
          }}
        />
      </Card>
    </AiPage>
  )
}
