import { screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { makeOrderDetail, mockApi } from '../trade/testing'
import { AgentRunPage } from './AgentRunPage'

afterEach(() => vi.unstubAllGlobals())

const run = {
  id: 9, agent_id: 5, account_id: 1, trigger: 'manual', world_ts: '2026-03-02T09:00:00Z', status: 'done', decision: {}, order_ids: [], steps: 1, error: '',
  started_at: '2026-03-02T09:00:00Z', finished_at: '2026-03-02T09:01:00Z', transcript: [],
}

it.each([
  { summary: 'Bought 5 AAA.', demo: true, labeled: true },
  { summary: 'Demo AI is what the user called me.', demo: false, labeled: false },
])('labels a run by the provider that answered, not by its wording: $summary', async ({ summary, demo, labeled }) => {
  mockApi((call) => {
    if (call.path === '/agents/5/runs/9') return { body: { ...run, summary, usage: { input_tokens: 10, output_tokens: 5, provider: { id: 1, name: 'Any name', protocol: demo ? 'demo' : 'openai', demo }, model: demo ? 'demo' : 'some-model' } } }
    if (call.path === '/accounts' || call.path === '/proposals') return { body: { items: [], next_cursor: null } }
    return undefined
  })
  renderRoutes([{ path: '/ai/agents/:agentId/runs/:runId', element: <AgentRunPage /> }], { path: '/ai/agents/5/runs/9' })
  expect(await screen.findByText(summary)).toBeInTheDocument()
  expect(screen.queryByText('Demo output') !== null).toBe(labeled)
  expect(screen.getByText(labeled ? 'Demo model (not an LLM)' : 'some-model')).toBeInTheDocument()
})

it('shows the state of an order in the words of the trade page', async () => {
  mockApi((call) => {
    if (call.path === '/agents/5/runs/9') return { body: { ...run, summary: 'Bought.', order_ids: [345, 346], usage: {} } }
    if (call.path === '/accounts/1/orders/345') return { body: makeOrderDetail({ id: 345, account_id: 1, status: 'new' }) }
    if (call.path === '/accounts/1/orders/346') return { body: makeOrderDetail({ id: 346, account_id: 1, status: 'partially_filled' }) }
    if (call.path === '/accounts' || call.path === '/proposals') return { body: { items: [], next_cursor: null } }
    return undefined
  })
  renderRoutes([{ path: '/ai/agents/:agentId/runs/:runId', element: <AgentRunPage /> }], { path: '/ai/agents/5/runs/9' })
  const orders = within(await screen.findByRole('list', { name: 'Orders placed by this run' }))
  expect(await orders.findByText('Working')).toBeInTheDocument()
  expect(await orders.findByText('Partially filled')).toBeInTheDocument()
  expect(orders.queryByText('new')).not.toBeInTheDocument()
})

const show = (changes: object) => {
  mockApi((call) => (call.path === '/agents/5/runs/9' ? { body: { ...run, summary: '', usage: {}, ...changes } } : call.path === '/accounts' || call.path === '/proposals' ? { body: { items: [], next_cursor: null } } : undefined))
  renderRoutes([{ path: '/ai/agents/:agentId/runs/:runId', element: <AgentRunPage /> }], { path: '/ai/agents/5/runs/9' })
}

it.each([
  ['finish_run', 'The agent reported and finished'],
  ['end', 'The model ended without a report'],
  ['refusal', 'The model declined'],
  ['max_tokens', 'An answer was cut off at the model’s length limit'],
  ['step_limit', 'The step budget was used up'],
  ['budget', 'The token budget was used up'],
  ['deadline', 'The time limit was reached'],
  ['cancelled', 'The run was canceled'],
  ['error', 'The request to the model provider failed'],
])('says in words why a run ended (%s)', async (reason, words) => {
  show({ decision: { stopped_by: reason } })
  expect(within((await screen.findByText('Ended because')).closest('div') as HTMLElement).getByText(words)).toBeInTheDocument()
})

it.each([
  { status: 'canceled', error: 'The run was canceled.', title: null },
  { status: 'skipped', error: 'The market is closed.', title: 'The run was skipped' },
  { status: 'failed', error: 'The model endpoint failed.', title: 'The run failed' },
])('does not call a run that was $status by another name', async ({ status, error, title }) => {
  show({ status, error })
  expect(await screen.findByText(error)).toBeInTheDocument()
  if (title) expect(screen.getByText(title)).toBeInTheDocument()
  if (status !== 'failed') expect(screen.queryByText('The run failed')).not.toBeInTheDocument()
  // The message is the reason; no second line may say that there is none.
  expect(screen.queryByText('Ended because')).not.toBeInTheDocument()
})
