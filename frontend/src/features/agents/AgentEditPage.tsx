/** Create an agent, or edit one. */
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { isGone } from '@/lib/api'
import { cn } from '@/lib/cn'
import { Button, Callout, Card, EmptyState, ErrorState, PageHeader, SkeletonText, useToast } from '@/ui'

import { useKeptFocus } from '../auth/focus'
import { AiPage } from '../copilot/AiNav'
import { AgentForm } from './AgentForm'
import { useAgent, useAgentMutations, type Agent } from './api'
import { defaultAgentForm, formFromAgent } from './form'

const STARTS_PAUSED = 'It is paused: run it once, or start its schedule.'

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
          toast.success(`${agent.name} created`, STARTS_PAUSED)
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
  const gone = isGone(agent.error)
  // An open form stays when its agent is deleted elsewhere: it holds what has been typed.
  const [opened, setOpened] = useState<number | null>(null)
  if (agent.data && !gone && opened !== agentId) setOpened(agentId)
  useProvidePageContext({ page: 'Edit agent' })

  if (agentId === null || (gone && opened !== agentId)) {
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
  return <EditForm key={agent.data.id} agent={agent.data} gone={gone} />
}

/** Holds on to the configuration it was opened with: one that was changed elsewhere must not replace what is being typed. */
function EditForm({ agent, gone }: { agent: Agent; gone: boolean }) {
  const navigate = useNavigate()
  const toast = useToast()
  const { create, update } = useAgentMutations()
  const stored = formFromAgent(agent)
  const [initial, setInitial] = useState(stored)
  const area = useKeptFocus<HTMLDivElement>()
  const start = JSON.stringify(initial)
  // The answer to the own save changes the configuration as well.
  const changedElsewhere = !update.isPending && !update.isSuccess && JSON.stringify(stored) !== start
  return (
    <AiPage>
      <PageHeader
        eyebrow={<Link to={gone ? '/ai/agents' : `/ai/agents/${agent.id}`} className="text-accent-text hover:underline">{gone ? 'Trading agents' : agent.name}</Link>}
        title="Edit agent"
        description={gone ? undefined : 'Changes apply from the next run.'}
      />
      {/* The notice stays in sight in the long form, because it matters before the changes are saved; a field that gets the focus is not left behind it. */}
      <div ref={area} className={cn('flex flex-col gap-4', (gone || changedElsewhere) && '**:scroll-mt-44')}>
        {gone ? (
          <Callout tone="warning" title="This agent was deleted" className="sticky top-2 z-10 shadow-md">
            This form still has everything you typed. Saving it creates a new agent, without the runs and the journal of the old one.
          </Callout>
        ) : changedElsewhere ? (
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
          editing={!gone}
          submitLabel={gone ? 'Create agent' : 'Save changes'}
          submitting={create.isPending || update.isPending}
          onCancel={() => void navigate(gone ? '/ai/agents' : `/ai/agents/${agent.id}`)}
          onSubmit={async (input) => {
            const saved = await (gone ? create.mutateAsync(input) : update.mutateAsync({ id: agent.id, input }))
            if (gone) toast.success(`${saved.name} created`, STARTS_PAUSED)
            else toast.success('Agent saved')
            void navigate(`/ai/agents/${saved.id}`)
          }}
        />
      </div>
    </AiPage>
  )
}
