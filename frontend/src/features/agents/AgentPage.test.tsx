import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { createTestQueryClient, renderRoutes } from '@/test/render'

import { apiError, mockApi } from '../trade/testing'
import { EditAgentPage } from './AgentEditPage'
import { AgentPage } from './AgentPage'
import { agentKeys, type Agent } from './api'
import { defaultAgentForm, toAgentConfig } from './form'

afterEach(() => vi.unstubAllGlobals())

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
