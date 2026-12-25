/** Create an agent, or edit one. */
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { isApiError } from '@/lib/api'
import { cn } from '@/lib/cn'
import { Button, Callout, Card, EmptyState, ErrorState, PageHeader, SkeletonText, useToast } from '@/ui'

import { useKeptFocus } from '../auth/focus'
import { AiPage } from '../copilot/AiNav'
import { AgentForm } from './AgentForm'
import { useAgent, useAgentMutations, type Agent } from './api'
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
  const parsed = Number(params.agentId)
  const agentId = Number.isInteger(parsed) && parsed > 0 ? parsed : null
  const agent = useAgent(agentId)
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
  return <EditForm key={agent.data.id} agent={agent.data} />
}

/** Holds on to the configuration it was opened with: one that was changed elsewhere must not replace what is being typed. */
function EditForm({ agent }: { agent: Agent }) {
  const navigate = useNavigate()
  const toast = useToast()
  const { update } = useAgentMutations()
  const stored = formFromAgent(agent)
  const [initial, setInitial] = useState(stored)
  const area = useKeptFocus<HTMLDivElement>()
  const start = JSON.stringify(initial)
  // The answer to the own save changes the configuration as well.
  const changedElsewhere = !update.isPending && !update.isSuccess && JSON.stringify(stored) !== start
  return (
    <AiPage>
      <PageHeader eyebrow={<Link to={`/ai/agents/${agent.id}`} className="text-accent-text hover:underline">{agent.name}</Link>} title="Edit agent" description="Changes apply from the next run." />
      {/* The notice stays in sight in the long form, because it matters before the changes are saved; a field that gets the focus is not left behind it. */}
      <div ref={area} className={cn('flex flex-col gap-4', changedElsewhere && '**:scroll-mt-44')}>
        {changedElsewhere ? (
          <Callout tone="warning" title="This agent was changed elsewhere" className="sticky top-2 z-10 shadow-md">
            <p>This form still has the values from before. Saving it overwrites the change; the new values replace what you have typed here.</p>
            <Button size="sm" className="mt-2" onClick={() => setInitial(stored)}>
              Load the new values
            </Button>
          </Callout>
        ) : null}
        <AgentForm
          key={start}
          initial={initial}
          editing
          submitLabel="Save changes"
          submitting={update.isPending}
          onCancel={() => void navigate(`/ai/agents/${agent.id}`)}
          onSubmit={async (input) => {
            await update.mutateAsync({ id: agent.id, input })
            toast.success('Agent saved')
            void navigate(`/ai/agents/${agent.id}`)
          }}
        />
      </div>
    </AiPage>
  )
}
