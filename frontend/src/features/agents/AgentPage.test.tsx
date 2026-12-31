import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api'
import { eventStream } from '@/lib/stream/eventStream'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { apiError, makeAccount, makeWorld, mockApi } from '../trade/testing'
import { EditAgentPage } from './AgentEditPage'
import { AgentPage } from './AgentPage'
import { AgentsPage } from './AgentsPage'
import { agentKeys, registerAgentStreamRules, type Agent } from './api'
import { defaultAgentForm, toAgentConfig } from './form'

afterEach(() => {
  eventStream.stop()
  vi.unstubAllGlobals()
})

class SilentSource {
  readyState = 1
  onopen = null
  onerror = null
  addEventListener(): void {}
  close(): void {}
}

const agent = (id: number, name: string, extra: Partial<Agent> = {}) =>
  ({ id, account_id: 3, name, instructions: 'Buy strength', provider_id: null, model: '', status: 'active', error: '', consecutive_failures: 0, next_run_at: null, last_run_at: null, created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z', config: toAgentConfig({ ...defaultAgentForm(3), name, symbols: ['AAPL'] }), ...extra }) as unknown as Agent

const run = { id: 9, agent_id: 5, trigger: 'manual', status: 'done', started_at: '2026-03-02T09:00:00Z', finished_at: '2026-03-02T09:01:00Z', world_ts: '2026-03-02T09:00:00Z', summary: 'Bought AAPL for the first agent', error: '', steps: 3, order_ids: [] }

it('does not show the runs of one agent under the name of another', async () => {
  let answer = () => {}
  const loaded = new Promise<void>((resolve) => (answer = resolve))
  mockApi(async (call) => {
    if (call.path === '/agents/5') return { body: agent(5, 'Momentum') }
    if (call.path === '/agents/6') return { body: agent(6, 'Reversion') }
    if (call.path === '/agents/5/runs') return { body: { items: [run], next_cursor: null } }
    if (call.path === '/agents/6/runs') {
      await loaded
      return { body: { items: [], next_cursor: null } }
    }
    if (call.path === '/accounts' || call.path === '/llm/providers') return { body: [] }
    return { body: { items: [], next_cursor: null } }
  })
  const queryClient = createTestQueryClient()
  queryClient.setQueryData(agentKeys.detail(6), agent(6, 'Reversion'))
  const { router } = renderRoutes([{ path: '/ai/agents/:agentId', element: <AgentPage /> }], { path: '/ai/agents/5', queryClient })
  await screen.findByText(run.summary)
  await act(() => router.navigate('/ai/agents/6'))
  expect(await screen.findByRole('heading', { level: 1, name: /Reversion/ })).toBeInTheDocument()
  expect(screen.queryByText(run.summary)).not.toBeInTheDocument()
  await act(async () => answer())
  expect(await within(screen.getByRole('tabpanel')).findByText('No runs yet')).toBeInTheDocument()
})

it('keeps the edits of an agent while it runs on its schedule and while the server is away', async () => {
  let reply = () => ({ body: agent(5, 'Momentum') }) as ReturnType<typeof apiError>
  mockApi((call) => {
    if (call.path === '/agents/5') return reply()
    if (call.path === '/accounts' || call.path === '/worlds' || call.path === '/llm/providers') return { body: [] }
    return undefined
  })
  const queryClient = createTestQueryClient()
  renderRoutes([{ path: '/ai/agents/:agentId/edit', element: <EditAgentPage /> }], { path: '/ai/agents/5/edit', queryClient })
  const instructions = () => screen.getByLabelText(/^Instructions/)
  await userEvent.setup().type(await screen.findByLabelText(/^Instructions/), ' only')
  const refetch = () =>
    act(async () => {
      await queryClient.refetchQueries({ queryKey: agentKeys.detail(5), exact: true })
      // Observers are told in a task of their own.
      await new Promise((resolve) => setTimeout(resolve, 0))
    })

  // A finished run changes the agent's bookkeeping, not its configuration.
  reply = () => ({ body: agent(5, 'Momentum', { last_run_at: '2026-03-02T09:00:00Z', updated_at: '2026-03-02T09:01:00Z' } as Partial<Agent>) })
  await refetch()
  expect(instructions()).toHaveValue('Buy strength only')
  reply = () => apiError(503, 'unavailable', 'The server is restarting.')
  await refetch()
  expect(queryClient.getQueryState(agentKeys.detail(5))?.status).toBe('error')
  expect(instructions()).toHaveValue('Buy strength only')
})

it('keeps what is typed when the agent is changed elsewhere, says so, and loads the new values when it is told to', async () => {
  let stored = agent(5, 'Momentum')
  const calls = mockApi((call) => {
    if (call.method === 'PATCH') return { body: (stored = { ...stored, ...(call.body as object) }) }
    if (call.path === '/agents/5') return { body: stored }
    if (call.path === '/accounts' || call.path === '/worlds' || call.path === '/llm/providers') return { body: [] }
    return undefined
  })
  const queryClient = createTestQueryClient()
  renderRoutes([{ path: '/ai/agents/:agentId/edit', element: <EditAgentPage /> }, { path: '/ai/agents/:agentId', element: <p>The agent</p> }], { path: '/ai/agents/5/edit', queryClient })
  await userEvent.type(await screen.findByLabelText(/^Instructions/), ' only')
  stored = agent(5, 'Renamed')
  await act(() => queryClient.refetchQueries({ queryKey: agentKeys.detail(5), exact: true }))
  expect(await screen.findByText('This agent was changed elsewhere')).toBeInTheDocument()
  expect(screen.getByLabelText(/^Instructions/)).toHaveValue('Buy strength only')
  expect(screen.getByLabelText(/^Name/)).toHaveValue('Momentum')

  await userEvent.click(screen.getByRole('button', { name: 'Load the new values' }))
  expect(screen.getByLabelText(/^Name/)).toHaveValue('Renamed')
  expect(screen.getByLabelText(/^Instructions/)).toHaveValue('Buy strength')
  expect(screen.queryByText('This agent was changed elsewhere')).not.toBeInTheDocument()
  await waitFor(() => expect(screen.getByLabelText(/^Name/)).toHaveFocus())

  // The own change is no change elsewhere.
  await userEvent.type(screen.getByLabelText(/^Instructions/), ', sell weakness')
  const told: unknown[] = []
  const observer = new MutationObserver(() => told.push(screen.queryByText('This agent was changed elsewhere')))
  observer.observe(document.body, { childList: true, subtree: true })
  await userEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  expect(await screen.findByText('The agent')).toBeInTheDocument()
  observer.disconnect()
  expect(told.filter(Boolean)).toHaveLength(0)
  expect(calls.find((call) => call.method === 'PATCH')?.body).toMatchObject({ name: 'Renamed', instructions: 'Buy strength, sell weakness' })
})

it('follows what is done to the agent elsewhere, and says when it was deleted with its account', async () => {
  let stored: Agent | null = agent(5, 'Momentum')
  mockApi((call) => {
    if (call.path === '/agents/5') return stored ? { body: stored } : apiError(404, 'agent_not_found', 'Agent not found.')
    if (call.path === '/accounts' || call.path === '/llm/providers') return { body: [] }
    return { body: { items: [], next_cursor: null } }
  })
  vi.stubGlobal('EventSource', SilentSource)
  const queryClient = createTestQueryClient()
  registerAgentStreamRules()
  eventStream.start(queryClient)
  renderRoutes([{ path: '/ai/agents/:agentId', element: <AgentPage /> }], { path: '/ai/agents/5', queryClient })
  await screen.findByRole('button', { name: 'Pause' })
  stored = { ...stored, status: 'paused' }
  eventStream.dispatch('account', { account_id: 3, listed: true })
  expect(await screen.findByRole('button', { name: 'Start' })).toBeInTheDocument()
  stored = null
  eventStream.dispatch('account', { account_id: 3, listed: true })
  expect(await screen.findByText('This agent does not exist')).toBeInTheDocument()
})

it('keeps what is typed when the agent is deleted elsewhere, and saves it as a new agent', async () => {
  let there = true
  let accounts = [makeAccount({ id: 3, name: 'Crash test', world_id: 2 }), makeAccount({ id: 4, name: 'Practice', world_id: 1 })]
  const calls = mockApi((call) => {
    if (call.path === '/agents' && call.method === 'POST') return { status: 201, body: { ...agent(6, 'Momentum'), ...(call.body as object), id: 6 } }
    if (call.path === '/agents/5') return there ? { body: agent(5, 'Momentum') } : apiError(404, 'agent_not_found', 'Agent not found.')
    if (call.path === '/accounts') return { body: accounts }
    if (call.path === '/worlds') return { body: [makeWorld({ id: 1, kind: 'live', name: 'Live' })] }
    if (call.path === '/llm/providers') return { body: [] }
    return undefined
  })
  renderRoutes([{ path: '/ai/agents/:agentId/edit', element: <EditAgentPage /> }, { path: '/ai/agents/:agentId', element: <p>The agent</p> }], { path: '/ai/agents/5/edit' })
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText(/^Instructions/), ' only')
  expect(screen.getByLabelText(/^Paper account/)).toBeDisabled()

  // Its world was deleted, and with it the account and the agent. The page finds out when it wants to save.
  there = false
  accounts = accounts.slice(1)
  await user.click(screen.getByRole('button', { name: 'Save changes' }))
  expect(await screen.findByText('This agent was deleted')).toBeInTheDocument()
  expect(screen.queryByText('Agent not found.')).not.toBeInTheDocument()
  expect(screen.getByLabelText(/^Instructions/)).toHaveValue('Buy strength only')

  await waitFor(() => expect(screen.getByLabelText(/^Paper account/)).toHaveValue(''))
  await user.click(screen.getByRole('button', { name: 'Create agent' }))
  expect(await screen.findByText('Choose the paper account the agent trades.')).toBeInTheDocument()
  await user.selectOptions(screen.getByLabelText(/^Paper account/), 'Practice (Live)')
  await user.click(screen.getByRole('button', { name: 'Create agent' }))
  expect(await screen.findByText('The agent')).toBeInTheDocument()
  expect(calls.filter((call) => call.method === 'POST').map((call) => call.body)).toMatchObject([{ name: 'Momentum', account_id: 4, instructions: 'Buy strength only' }])
})

it('does not offer the form of an agent that was deleted before', async () => {
  mockApi((call) => (call.path === '/agents/5' ? apiError(404, 'agent_not_found', 'Agent not found.') : undefined))
  const queryClient = createTestQueryClient()
  // This page may know the agent from an earlier visit.
  queryClient.setQueryData(agentKeys.detail(5), agent(5, 'Momentum'))
  await queryClient.fetchQuery({ queryKey: agentKeys.detail(5), queryFn: () => Promise.reject(new ApiError({ status: 404, code: 'agent_not_found', message: 'Agent not found.' })), staleTime: 0 }).catch(() => {})
  renderRoutes([{ path: '/ai/agents/:agentId/edit', element: <EditAgentPage /> }], { path: '/ai/agents/5/edit', queryClient })
  expect(await screen.findByText('This agent does not exist')).toBeInTheDocument()
})

const demo = { id: 1, name: 'Demo', demo: true, system: true, enabled: true, is_default: false, default_model: 'demo', models: [] }
const work = { id: 3, name: 'Work endpoint', demo: false, system: false, enabled: true, is_default: false, default_model: 'large', models: [] }

/** Agent 5 on a server that does what it is told. */
function serve({ stored = agent(5, 'Momentum'), providers = [demo], notes = [] as number[] } = {}) {
  let current = stored
  const left = [...notes]
  const calls = mockApi((call) => {
    if (call.path === '/llm/providers') return { body: providers }
    if (call.path === '/agents') return { body: { items: [current], next_cursor: null } }
    if (call.path === '/agents/5') return { body: current }
    if (call.path === '/agents/5/run') return { body: run, status: 202 }
    const action = /^\/agents\/5\/(start|pause|stop)$/.exec(call.path)?.[1]
    if (action) {
      current = { ...current, status: ({ start: 'active', pause: 'paused', stop: 'stopped' } as const)[action as 'start'] }
      return { body: current }
    }
    const note = /^\/agents\/5\/memories\/(\d+)$/.exec(call.path)
    if (note) {
      left.splice(left.indexOf(Number(note[1])), 1)
      return { body: null }
    }
    if (call.path === '/agents/5/memories') {
      const before = Number(call.query.get('cursor') ?? Infinity)
      const items = left.filter((id) => id < before).slice(0, 2)
      const last = items.at(-1)
      return { body: { items: items.map((id) => ({ id, agent_id: 5, run_id: 1, kind: 'note', content: `Note ${id}`, world_ts: '2026-03-02T09:00:00Z', created_at: '2026-03-02T09:00:00Z' })), next_cursor: last !== undefined && left.some((id) => id < last) ? String(last) : null } }
    }
    return { body: { items: [], next_cursor: null } }
  })
  return { posts: () => calls.filter((call) => call.method === 'POST').map((call) => [call.path, call.body]) }
}

const open = () => renderRoutes([{ path: '/ai/agents/:agentId', element: <AgentPage /> }, { path: '/ai/agents/:agentId/runs/:runId', element: <p>The run</p> }], { path: '/ai/agents/5' })
/** The button, as soon as it takes a click: not in the first moment, nor right after it got another meaning. */
async function ready(name: string) {
  await waitFor(() => expect(screen.getByRole('button', { name })).not.toHaveAttribute('aria-disabled'))
  return screen.getByRole('button', { name })
}

it('says who gets the instructions when the chosen provider is disabled, and runs with no other one', async () => {
  const { posts } = serve({ stored: agent(5, 'Momentum', { provider_id: 3, model: 'large' }), providers: [demo, { ...work, enabled: false }] })
  open()
  expect(await screen.findByText(/“Work endpoint” is disabled: the demo model answers instead\./)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Choose another one' })).toHaveAttribute('href', '/ai/agents/5/edit')
  expect(within(screen.getByText('Model').closest('div') as HTMLElement).getByText('Demo model (not an LLM)')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Run now' }))
  expect(await screen.findByText('The run')).toBeInTheDocument()
  expect(posts()).toEqual([['/agents/5/run', { expected_provider_id: 1 }]])
})

it('names the chosen provider and model', async () => {
  serve({ stored: agent(5, 'Momentum', { provider_id: 3, model: 'small' }), providers: [demo, work] })
  open()
  expect(await screen.findByText('Work endpoint, small')).toBeInTheDocument()
  expect(screen.queryByText(/answers instead/)).not.toBeInTheDocument()
})

it('cannot run when nobody would answer, and says so', async () => {
  serve({ providers: [work] })
  open()
  expect(await screen.findByText(/No model provider answers by default\./)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Run now' })).toBeDisabled()
})

it('names the provider of every agent in the list, and a run from there goes to no other one', async () => {
  const { posts } = serve({ stored: agent(5, 'Momentum', { provider_id: 3 }), providers: [demo, work] })
  renderRoutes([{ path: '/', element: <AgentsPage /> }, { path: '/ai/agents/:agentId/runs/:runId', element: <p>The run</p> }])
  const row = (await screen.findByRole('link', { name: 'Momentum' })).closest('tr') as HTMLElement
  expect(await within(row).findByText('Work endpoint')).toBeInTheDocument()
  await userEvent.click(within(row).getByRole('button', { name: /actions/i }))
  await userEvent.click(await screen.findByRole('menuitem', { name: 'Run now' }))
  expect(await screen.findByText('The run')).toBeInTheDocument()
  expect(posts()).toEqual([['/agents/5/run', { expected_provider_id: 3 }]])
})

it('does not pause an agent with the second click of the double click that started it', async () => {
  const { posts } = serve({ stored: agent(5, 'Momentum', { status: 'paused' }) })
  open()
  await screen.findByRole('button', { name: 'Start' })
  await userEvent.click(await ready('Start'))
  // Pause stands where Start was.
  await userEvent.click(await screen.findByRole('button', { name: 'Pause' }))
  expect(posts().map(([path]) => path)).toEqual(['/agents/5/start'])
  await userEvent.click(await ready('Pause'))
  await waitFor(() => expect(posts().map(([path]) => path)).toEqual(['/agents/5/start', '/agents/5/pause']))
})

it.each([
  { button: 'Stop', says: [/A run in flight is canceled, and so are the agent’s open orders, protective stops included\./, /Positions stay\./] },
  { button: 'Delete', says: [/Its open orders are canceled, protective stops included\./, /Positions stay/] },
])('says before "$button" what happens to the run, the orders and the positions', async ({ button, says }) => {
  serve()
  open()
  await userEvent.click(await screen.findByRole('button', { name: button }))
  const question = await screen.findByRole('alertdialog')
  for (const sentence of says) expect(question).toHaveTextContent(sentence)
})

it('goes back a page of the journal when the last note of a later one is deleted', async () => {
  serve({ notes: [3, 2, 1] })
  open()
  await userEvent.click(await screen.findByRole('tab', { name: 'Journal' }))
  await screen.findByText('Note 3')
  await userEvent.click(screen.getByRole('button', { name: 'Next' }))
  await screen.findByText('Note 1')
  await userEvent.click(screen.getByRole('button', { name: 'Delete this note' }))
  await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete note' }))
  expect(await screen.findByText('Note 3')).toBeInTheDocument()
  expect(screen.queryByText('The journal is empty')).not.toBeInTheDocument()
})
