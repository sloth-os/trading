import { screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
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
