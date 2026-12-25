import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { mockApi, type MockCall, type MockReply } from '../trade/testing'
import type { SharedUsage, SharedUsageRow } from './api'
import { SharedUsagePanel } from './SharedUsagePanel'

afterEach(() => vi.unstubAllGlobals())

function makeRow(overrides: Partial<SharedUsageRow> = {}): SharedUsageRow {
  return { user_id: 2, username: 'bob', display_name: 'Bob', status: 'active', requests: 12, failed_requests: 1, input_tokens: 40000, output_tokens: 2000, total_tokens: 42000, tokens_today: 5000, daily_limit: 20000, blocked: false, ...overrides }
}

function makeReport(items: SharedUsageRow[], overrides: Partial<SharedUsage> = {}): SharedUsage {
  return {
    items,
    next_cursor: null,
    days: 30,
    start: '2026-11-23T00:00:00Z',
    end: '2026-12-22T12:00:00Z',
    resets_at: '2026-12-23T00:00:00Z',
    users: items.length,
    totals: { requests: 90, failed_requests: 7, input_tokens: 80000, output_tokens: 4000, total_tokens: 84000 },
    ...overrides,
  }
}

function renderPanel(handler: (call: MockCall) => MockReply) {
  const calls = mockApi(handler)
  renderRoutes([{ path: '/', element: <SharedUsagePanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  return calls
}

describe('use of the shared providers', () => {
  it('shows the total and one row per user with today’s use of the allowance', async () => {
    renderPanel((call) => (call.path === '/admin/llm/usage' ? { body: makeReport([makeRow(), makeRow({ user_id: 3, username: 'eve', status: 'disabled', daily_limit: 0 }), makeRow({ user_id: 4, username: 'dan', daily_limit: 0, blocked: true })]) } : undefined))
    const bob = (await screen.findByText('bob')).closest('tr') as HTMLElement
    expect(within(bob).getByText('42,000')).toBeInTheDocument()
    const meter = within(bob).getByRole('meter', { name: /bob has used/ })
    expect(meter).toHaveAttribute('aria-valuenow', '5000')
    expect(meter).toHaveAttribute('aria-valuemax', '20000')
    const eve = screen.getByText('eve').closest('tr') as HTMLElement
    expect(within(eve).getByText('Disabled')).toBeInTheDocument()
    expect(within(eve).getByText('5K')).toBeInTheDocument()
    expect(within(eve).queryByRole('meter')).toBeNull()
    // An allowance of 0 is no limit when it is the server's and no use at all when it is the user's own.
    expect(within(eve).getByText('No limit')).toBeInTheDocument()
    expect(within(screen.getByText('dan').closest('tr') as HTMLElement).getByText('Switched off')).toBeInTheDocument()
    expect(screen.getByText('7 failed')).toBeInTheDocument()
  })

  it('asks for another period from its first page', async () => {
    const calls = renderPanel((call) => (call.path === '/admin/llm/usage' ? { body: makeReport([makeRow()], { next_cursor: 'next' }) } : undefined))
    await screen.findByText('bob')
    await userEvent.click(screen.getByRole('button', { name: /next/i }))
    await waitFor(() => expect(calls.at(-1)?.query.get('cursor')).toBe('next'))
    await userEvent.click(screen.getByRole('radio', { name: '7 days' }))
    await waitFor(() => expect(calls.at(-1)?.query.get('days')).toBe('7'))
    expect(calls.at(-1)?.query.has('cursor')).toBe(false)
  })

  it('says when nobody used a shared provider', async () => {
    renderPanel((call) => (call.path === '/admin/llm/usage' ? { body: makeReport([]) } : undefined))
    expect(await screen.findByText('Nobody used a shared provider in this period')).toBeInTheDocument()
  })
})
