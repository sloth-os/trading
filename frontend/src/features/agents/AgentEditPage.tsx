/** Create an agent, or edit one. */
import { Link, useNavigate, useParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { isApiError } from '@/lib/api'
import { Button, Card, EmptyState, ErrorState, PageHeader, SkeletonText, useToast } from '@/ui'

import { AiPage } from '../copilot/AiNav'
import { AgentForm } from './AgentForm'
import { useAgent, useAgentMutations } from './api'
import { defaultAgentForm, formFromAgent } from './form'

export function NewAgentPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const selection = useSelection()
  const { create } = useAgentMutations()
  useProvidePageContext({ page: 'New agent' })
  // The form starts from the selected account once the selection is known.
  if (selection.loading) {
    return (
      <AiPage>
        <Card>
          <SkeletonText lines={5} />
        </Card>
      </AiPage>
    )
  }
  return (
    <AiPage>
      <PageHeader eyebrow={<Link to="/ai/agents" className="text-accent-text hover:underline">Trading agents</Link>} title="New agent" description="The agent is saved paused. Try it with “Run now” before you start its schedule." />
      <AgentForm
        initial={defaultAgentForm(selection.accountId)}
        submitLabel="Create agent"
        submitting={create.isPending}
        onCancel={() => void navigate('/ai/agents')}
        onSubmit={async (input) => {
          const agent = await create.mutateAsync(input)
          toast.success(`${agent.name} created`, 'It is paused: run it once, or start its schedule.')
          void navigate(`/ai/agents/${agent.id}`)
        }}
      />
    </AiPage>
  )
}

export function EditAgentPage() {
  const params = useParams()
  const navigate = useNavigate()
  const toast = useToast()
  const parsed = Number(params.agentId)
  const agentId = Number.isInteger(parsed) && parsed > 0 ? parsed : null
  const agent = useAgent(agentId)
  const { update } = useAgentMutations()
  useProvidePageContext({ page: 'Edit agent' })

  if (agentId === null || (isApiError(agent.error) && agent.error.status === 404)) {
    return (
      <AiPage>
        <EmptyState title="This agent does not exist" action={<Button asChild><Link to="/ai/agents">Back to the agents</Link></Button>} />
      </AiPage>
    )
  }
  if (agent.isPending) {
    return (
      <AiPage>
        <Card>
          <SkeletonText lines={5} />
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
  const initial = formFromAgent(data)
  return (
    <AiPage>
      <PageHeader eyebrow={<Link to={`/ai/agents/${data.id}`} className="text-accent-text hover:underline">{data.name}</Link>} title="Edit agent" description="Changes apply from the next run." />
      <AgentForm
        // Starts anew when the configuration was changed elsewhere, not when a run updated the agent's record.
        key={JSON.stringify(initial)}
        initial={initial}
        editing
        submitLabel="Save changes"
        submitting={update.isPending}
        onCancel={() => void navigate(`/ai/agents/${data.id}`)}
        onSubmit={async (input) => {
          await update.mutateAsync({ id: data.id, input })
          toast.success('Agent saved')
          void navigate(`/ai/agents/${data.id}`)
        }}
      />
    </AiPage>
  )
}
